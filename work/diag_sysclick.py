"""用系统级鼠标点击测试，绕开 ok-script 的封装。

如果系统级点击能打开菜单，说明 ok-script 的坐标/时序有问题；
如果也不行，说明游戏本身不接受合成点击（可能需要真实硬件事件）。
"""
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'verify' / 'sysclick'
OUT.mkdir(parents=True, exist_ok=True)
LOG = ROOT / 'logs' / 'verify' / 'sysclick.log'


class Tee:
    def __init__(self, path):
        self.f = open(path, 'w', encoding='utf-8', buffering=1)

    def write(self, s):
        self.f.write(s)
        self.f.flush()

    def flush(self):
        self.f.flush()


def log(m):
    print(m, flush=True)


def main():
    sys.stdout = Tee(LOG)
    sys.stderr = sys.stdout

    import ctypes
    import time as t

    import cv2
    import win32con
    import win32gui
    import win32process

    hits = []

    def cb(h, _):
        try:
            if win32gui.GetClassName(h) == 'UnrealWindow':
                if '暖暖' in win32gui.GetWindowText(h):
                    _, pid = win32process.GetWindowThreadProcessId(h)
                    hits.append((h, pid))
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, hits)
    if not hits:
        log('ABORT')
        return
    hwnd = hits[0][0]

    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        t.sleep(0.8)
    for _ in range(3):
        if win32gui.GetForegroundWindow() == hwnd:
            break
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        t.sleep(0.4)

    rect = win32gui.GetWindowRect(hwnd)
    log(f'hwnd={hwnd} fg={win32gui.GetForegroundWindow() == hwnd} rect={rect}')

    from ok import OK
    from config import config
    from tasks.daily_ui import DeviceUI, DailyUI

    settings = dict(config)
    settings['gui'] = None
    settings['use_gui'] = False
    settings['mcp'] = dict(settings.get('mcp') or {})
    settings['mcp']['enabled'] = False

    runtime = OK(settings)
    dm = runtime.device_manager
    dm.do_refresh(True)
    t.sleep(0.4)
    dm.do_start()
    t.sleep(0.8)

    ad = DeviceUI(dm, runtime.task_executor.ocr_lib())
    ui = DailyUI(ad)

    if ui.state() != 'world':
        ui.to_world()
    log(f'state={ui.state()}')

    f = ad.frame()
    cv2.imwrite(str(OUT / '00_world.png'), f)
    h, w = f.shape[:2]

    # 系统级点击：SetCursorPos + mouse_event
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004

    def sys_click(abs_x, abs_y, hold=0.06):
        ctypes.windll.user32.SetCursorPos(int(abs_x), int(abs_y))
        t.sleep(0.12)
        ctypes.windll.user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
        t.sleep(hold)
        ctypes.windll.user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        t.sleep(0.1)

    # 用 capture 的坐标转换
    def frame_to_screen(fx, fy):
        return dm.capture_method.get_abs_cords(int(fx), int(fy))

    # 候选点：从 HUD 读到的元素
    boxes = ad.ocr(f)
    targets = []
    for b in boxes:
        n = b.name.strip()
        if n in ('奇迹之旅', '共鸣'):
            targets.append((n, b.x + b.width // 2, b.y + b.height // 2))
    # 加 CapsLock 提示左侧
    for b in boxes:
        if b.name.strip() == 'CapsLock':
            targets.append(('CapsLock左', b.x - 20, b.y + b.height // 2))
            targets.append(('CapsLock上', b.x + b.width // 2, b.y - 20))

    log(f'候选点: {targets}')

    for label, fx, fy in targets:
        sx, sy = frame_to_screen(fx, fy)
        log(f'  系统点击 {label} frame=({fx},{fy}) screen=({sx},{sy})')
        sys_click(sx, sy)
        t.sleep(2.2)
        st = ui.state()
        log(f'    -> {st}')
        if st in ('pearpal', 'dig'):
            log(f'    命中！')
            f2 = ad.frame()
            cv2.imwrite(str(OUT / f'01_hit_{label}.png'), f2)
            b2 = ad.ocr(f2)
            log(f'    文字: {" | ".join(x.name for x in b2[:22])}')
            break
        if st != 'world':
            for _ in range(3):
                if ui.state() == 'world':
                    break
                ad.inter.send_key('esc')
                t.sleep(1.4)

    runtime.quit()
    log('=== end ===')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
