"""一次性注册：创建以最高权限运行的计划任务，之后调用不再弹 UAC。

这一步本身需要管理员权限（会弹最后一次 UAC）。
用法：
    python work/setup_task.py
"""
import ctypes
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TASK_NAME = 'OkScriptNikkiElevated'
WORKER = ROOT / 'work' / 'elevated_worker.py'
CMD = ROOT / 'work' / 'run_worker.cmd'


def find_python():
    """定位解释器，不写死路径。

    顺序：venv 在父目录（与 README 的布局一致）→ venv 在项目内 → 当前解释器。
    """
    candidates = [
        ROOT.parent / '.venv-runtime' / 'Scripts' / 'python.exe',
        ROOT / '.venv-runtime' / 'Scripts' / 'python.exe',
        Path(sys.executable),
    ]
    for path in candidates:
        try:
            r = subprocess.run([str(path), '--version'],
                               capture_output=True, timeout=20)
            if r.returncode == 0:
                return path
        except Exception:
            continue
    raise RuntimeError('找不到可用的 python.exe（试过: '
                       + ', '.join(str(c) for c in candidates) + ')')


def write_cmd(python):
    """生成 run_worker.cmd。

    必须 ASCII 无 BOM —— UTF-8 BOM 会让 cmd.exe 报
    `'ï»¿' is not recognized`，计划任务 Last Result 变非 0。
    路径写绝对路径，不用 %~dp0（在计划任务上下文里失效）。
    """
    body = (
        '@echo off\r\n'
        'setlocal\r\n'
        f'cd /d "{ROOT}"\r\n'
        f'"{python}" "{WORKER}"\r\n'
        'exit /b %ERRORLEVEL%\r\n'
    )
    CMD.write_bytes(body.encode('ascii'))
    return CMD


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def build_xml():
    """用 XML 定义任务：最高权限、不限时长、不因电池/空闲退出、交互式会话。"""
    user = Path.home().name
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Runs ok-script automation scripts with highest privileges without UAC prompts.</Description>
    <URI>\\{TASK_NAME}</URI>
  </RegistrationInfo>
  <Triggers />
  <Principals>
    <Principal id="Author">
      <UserId>{user}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>4</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>cmd.exe</Command>
      <Arguments>/c "{CMD}"</Arguments>
      <WorkingDirectory>{ROOT}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def main():
    python = find_python()
    cmd = write_cmd(python)
    print(f'解释器: {python}')
    print(f'包装脚本: {cmd}')

    if not is_admin():
        print('需要管理员权限注册计划任务，正在提权（这是最后一次 UAC）...')
        rc = ctypes.windll.shell32.ShellExecuteW(
            None, 'runas', str(python), f'"{Path(__file__).resolve()}"', str(ROOT), 1)
        if rc <= 32:
            print(f'提权失败 rc={rc}（1223 = 用户取消）')
            return 1
        return 0

    xml_path = ROOT / 'work' / 'task.xml'
    # Task Scheduler 要求 UTF-16
    xml_path.write_text(build_xml(), encoding='utf-16')

    print(f'注册计划任务 {TASK_NAME} ...')
    subprocess.run(['schtasks', '/Delete', '/TN', TASK_NAME, '/F'],
                   capture_output=True, text=True)
    r = subprocess.run(['schtasks', '/Create', '/TN', TASK_NAME, '/XML', str(xml_path), '/F'],
                       capture_output=True, text=True)
    print('stdout:', r.stdout.strip())
    if r.returncode != 0:
        print('stderr:', r.stderr.strip())
        return 1

    q = subprocess.run(['schtasks', '/Query', '/TN', TASK_NAME, '/V', '/FO', 'LIST'],
                       capture_output=True, text=True, encoding='gbk', errors='replace')
    for line in q.stdout.splitlines():
        if any(k in line for k in ('任务名', 'TaskName', '运行方式', 'Run As User',
                                   '最高', 'Highest', '状态', 'Status')):
            print('  ' + line.strip())

    print(f'\n完成。之后运行脚本用：')
    print(f'  python work/run_job.py work/verify_daily3.py')
    return 0


if __name__ == '__main__':
    sys.exit(main())
