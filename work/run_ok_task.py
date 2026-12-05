"""以管理员身份运行一个已注册的 ok-script 任务（无界面）。

由 elevated_worker 经计划任务拉起，所以不需要 UAC：
    python work/run_ok_task.py tasks.starlight.Task

只接受 config.py 里注册过的任务 ID，不接受任意脚本路径。
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def log(msg):
    print(msg, flush=True)


def find_game_hwnd():
    import win32gui

    hits = []

    def cb(h, _):
        try:
            if win32gui.GetClassName(h) == 'UnrealWindow':
                if '暖暖' in win32gui.GetWindowText(h):
                    hits.append(h)
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, hits)
    return hits[0] if hits else 0


def bring_front(hwnd):
    """只调 SetForegroundWindow，不碰窗口位置/尺寸（那会把游戏弄卡死）。"""
    import ctypes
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


def registered_ids():
    from config import config
    ids = []
    for key in ('onetime_tasks', 'trigger_tasks'):
        for module_name, cls_name in config.get(key, []):
            ids.append(f'{module_name}.{cls_name}')
    return ids


def prepare_target(runtime):
    """让 DeviceManager 认到当前游戏窗口（句柄每次启动都会变）。"""
    import win32gui
    import win32process
    import psutil

    candidates = []

    def select(hwnd, _):
        try:
            if win32gui.GetClassName(hwnd) != 'UnrealWindow':
                return
            if '暖暖' not in win32gui.GetWindowText(hwnd):
                return
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            if psutil.Process(pid).name() == 'X6Game-Win64-Shipping.exe':
                candidates.append(hwnd)
        except Exception:
            pass

    win32gui.EnumWindows(select, None)
    if not candidates:
        raise RuntimeError('没有找到无限暖暖窗口，请先启动并登录进大世界')

    manager = runtime.device_manager
    hwnd = candidates[0]
    manager.hwnd_window.hwnd = hwnd
    manager.hwnd_window.top_hwnd = hwnd
    window = manager.hwnd_window
    if not window.is_foreground() and not window.bring_to_front():
        raise RuntimeError('Windows 阻止切回游戏，请手动点一下游戏窗口再重试')
    manager.do_refresh(True)
    manager.do_start()
    return hwnd


def main():
    if len(sys.argv) < 2:
        log('用法: run_ok_task.py <task_id>')
        return 2

    task_id = sys.argv[1].strip()
    allowed = registered_ids()
    if task_id not in allowed:
        log(f'FAIL 任务未注册: {task_id}')
        log('可用任务: ' + ', '.join(allowed))
        return 2

    hwnd = find_game_hwnd()
    if not hwnd:
        log('FAIL 游戏未运行，请先启动并登录进大世界')
        return 3
    log(f'game hwnd={hwnd} front={bring_front(hwnd)}')

    from ok import OK
    from config import config

    settings = dict(config)
    settings['gui'] = None
    settings['use_gui'] = False
    settings['mcp'] = dict(settings.get('mcp') or {})
    settings['mcp']['enabled'] = False

    log('building runtime...')
    runtime = OK(settings)

    try:
        # 每次 do_start 前刷新窗口句柄
        controller = runtime.headless_app.start_controller
        original_check = controller.check_device_error

        def check_with_target():
            try:
                prepare_target(runtime)
            except Exception as exc:
                log(f'prepare_target warning: {type(exc).__name__}: {exc}')
            return original_check()

        controller.check_device_error = check_with_target

        log(f'running task {task_id}')
        runtime.run_task(task_id)
        log('task finished')
        return 0
    except Exception as exc:
        import traceback
        log(f'FAIL {type(exc).__name__}: {exc}')
        traceback.print_exc()
        return 1
    finally:
        try:
            runtime.quit()
        except Exception:
            pass


if __name__ == '__main__':
    sys.exit(main())
