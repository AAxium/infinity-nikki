"""提权运行器：以管理员身份重新启动一个 Python 脚本。

无限暖暖的输入注入需要管理员权限（Pynput 与 PostMessage 都会被拒），
所以所有需要按键盘/点鼠标的脚本都要经过这里。

用法（在普通 PowerShell 里）：
    python work/run_elevated.py work/calibrate_live.py
会弹 UAC，确认后以管理员身份跑该脚本，输出仍写 logs/。
"""
import ctypes
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    if len(sys.argv) < 2:
        print('用法: python work/run_elevated.py <脚本路径> [参数...]')
        return 2
    target = Path(sys.argv[1])
    if not target.is_absolute():
        target = (Path.cwd() / target).resolve()
    if not target.exists():
        print(f'脚本不存在: {target}')
        return 2

    python = ROOT / '.venv-runtime' / 'Scripts' / 'python.exe'
    if not python.exists():
        python = Path(sys.executable)

    args = ' '.join([f'"{python}"', f'"{target}"'] + [f'"{a}"' for a in sys.argv[2:]])
    print(f'请求管理员权限: {target.name}')
    # ShellExecuteW 的 runas 会触发 UAC
    rc = ctypes.windll.shell32.ShellExecuteW(None, 'runas', str(python),
                                             f'"{target}" ' + ' '.join(f'"{a}"' for a in sys.argv[2:]),
                                             str(ROOT), 1)
    if rc <= 32:
        print(f'提权失败，ShellExecuteW 返回 {rc}（1223 = 用户取消 UAC）')
        return 1
    print('已以管理员身份启动，请在弹出的窗口确认 UAC。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
