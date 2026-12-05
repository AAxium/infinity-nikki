"""日常一键入口：检查环境 → 确保游戏在前台 → 提权执行任务。

用法：
    python work/daily_run.py                      # 跑日常（tasks/daily.py 的 Task）
    python work/daily_run.py work/verify_daily3.py  # 跑指定脚本
    python work/daily_run.py --check               # 只检查环境，不做任何操作

不做的事：不移动/缩放/最小化游戏窗口（那会把游戏弄卡死）。
"""
import argparse
import ctypes
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# 用当前解释器，避免硬编码路径在沙箱/杀软环境下误判（实测 Path.exists 会间歇性报 WinError 3）
PYTHON = Path(sys.executable)
TASK_NAME = 'OkScriptNikkiElevated'


def log(msg):
    print(msg, flush=True)


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def find_game():
    """返回 (hwnd, pid, iconic) 或 (0, 0, False)。"""
    import win32gui
    import win32process

    hits = []

    def cb(h, _):
        try:
            if win32gui.GetClassName(h) == 'UnrealWindow':
                if '暖暖' in win32gui.GetWindowText(h):
                    tid, pid = win32process.GetWindowThreadProcessId(h)
                    hits.append((h, pid, win32gui.IsIconic(h)))
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, hits)
    return hits[0] if hits else (0, 0, False)


def bring_front(hwnd):
    """只调 SetForegroundWindow，不碰位置/尺寸。"""
    import win32con
    import win32gui

    if not hwnd:
        return False
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(0.8)
    if win32gui.GetForegroundWindow() == hwnd:
        return True
    try:
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    time.sleep(0.4)
    if win32gui.GetForegroundWindow() == hwnd:
        return True
    # 用 Alt 解除前台锁定
    ctypes.windll.user32.keybd_event(0x12, 0, 0, 0)
    ctypes.windll.user32.keybd_event(0x12, 0, 2, 0)
    time.sleep(0.2)
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    time.sleep(0.4)
    return win32gui.GetForegroundWindow() == hwnd


def task_ready():
    r = subprocess.run(['schtasks', '/Query', '/TN', TASK_NAME],
                       capture_output=True, text=True, encoding='gbk', errors='replace')
    return r.returncode == 0


def file_ok(path, retries=3):
    """稳健的文件存在性检查。

    实测该环境下 Path.exists()/os.stat() 会间歇性返回 WinError 3
    （PowerShell 侧同时访问正常），所以以「能否执行 --version」为准。
    """
    import subprocess

    target = str(path)
    try:
        r = subprocess.run([target, '--version'], capture_output=True, timeout=20)
        if r.returncode == 0:
            return True
    except Exception:
        pass
    import os
    for _ in range(retries):
        try:
            os.stat(target)
            return True
        except OSError:
            time.sleep(0.25)
    return False


def check_env():
    ok = True
    log('=== 环境检查 ===')

    log(f'[1] Python: {PYTHON}')
    if file_ok(PYTHON):
        log('    OK')
    else:
        log('    FAIL 解释器不存在')
        ok = False

    log(f'[2] 计划任务 {TASK_NAME}')
    if task_ready():
        log('    OK 已注册（零 UAC 可用）')
    else:
        log('    FAIL 未注册，先跑: python work/setup_task.py')
        ok = False

    hwnd, pid, iconic = find_game()
    log(f'[3] 游戏窗口')
    if hwnd:
        log(f'    OK hwnd={hwnd} pid={pid} iconic={iconic}')
        if iconic:
            log('    注意：窗口最小化，需要恢复')
    else:
        log('    FAIL 游戏未运行，请先启动并登录进大世界')
        ok = False

    log(f'[4] 当前进程是否管理员: {is_admin()}')
    log('    （不需要，提权由计划任务负责）')
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('script', nargs='?', default=None)
    ap.add_argument('--check', action='store_true')
    args = ap.parse_args()

    if args.check:
        return 0 if check_env() else 1

    if not check_env():
        log('\n环境检查未通过，已停止。')
        return 1

    hwnd, pid, iconic = find_game()
    log(f'\n=== 置前游戏窗口 hwnd={hwnd} ===')
    if not bring_front(hwnd):
        log('警告：置前失败，截屏可能拿不到画面。请手动点一下游戏窗口。')

    script = args.script or 'tasks/daily.py'
    log(f'\n=== 提交任务 {script}（零 UAC）===')
    r = subprocess.run([str(PYTHON), str(ROOT / 'work' / 'run_job.py'), script,
                        '--timeout', '900'],
                       cwd=str(ROOT))
    return r.returncode


if __name__ == '__main__':
    sys.exit(main())
