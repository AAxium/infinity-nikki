"""诊断：为什么 Esc 按键没打开菜单。

逐步检查：
  1. 当前前台窗口是谁
  2. 游戏窗口是否在前台
  3. 强制置前后，前台变成谁
  4. Pynput 发 Esc 后，画面是否变化
"""
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'verify'
OUT.mkdir(parents=True, exist_ok=True)
LOG = OUT / 'focus_diag.log'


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
    import hashlib

    import cv2
    import win32con
    import win32gui
    import win32process

    log('=== focus diag ===')
    log(f'elevated={bool(ctypes.windll.shell32.IsUserAnAdmin())}')

    # 找游戏窗口
    hits = []

    def cb(h, _):
        try:
            if win32gui.GetClassName(h) == 'UnrealWindow':
                if '暖暖' in win32gui.GetWindowText(h):
                    _, pid = win32process.GetWindowThreadProcessId(h)
                    hits.append((h, pid, win32gui.IsIconic(h)))
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, hits)
    log(f'game windows: {hits}')
    if not hits:
        log('ABORT: 没有游戏窗口')
        return
    hwnd, pid, iconic = hits[0]

    fg = win32gui.GetForegroundWindow()
    log(f'foreground before: hwnd={fg} title={win32gui.GetWindowText(fg)[:40]!r}')
    log(f'game is foreground: {fg == hwnd}')

    # 尝试置前
    if win32gui.IsIconic(hwnd):
        log('window is iconic, restoring')
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(1.0)

    if win32gui.GetForegroundWindow() != hwnd:
        log('attempting SetForegroundWindow')
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        except Exception as exc:
            log(f'  SetForegroundWindow err: {exc}')
        time.sleep(0.5)

    if win32gui.GetForegroundWindow() != hwnd:
        log('attempting Alt-key trick')
        ctypes.windll.user32.keybd_event(0x12, 0, 0, 0)
        ctypes.windll.user32.keybd_event(0x12, 0, 2, 0)
        time.sleep(0.3)
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception as exc:
            log(f'  err: {exc}')
        time.sleep(0.5)

    fg2 = win32gui.GetForegroundWindow()
    log(f'foreground after: hwnd={fg2} is_game={fg2 == hwnd}')

    # 建运行时
    from ok import OK
    from config import config

    settings = dict(config)
    settings['gui'] = None
    settings['use_gui'] = False
    settings['mcp'] = dict(settings.get('mcp') or {})
    settings['mcp']['enabled'] = False

    log('building runtime...')
    runtime = OK(settings)
    dm = runtime.device_manager
    w = dm.hwnd_window
    dm.do_refresh(True)
    time.sleep(0.4)
    dm.do_start()
    time.sleep(0.8)
    cap = dm.capture_method
    inter = dm.interaction
    log(f'hwnd={w.hwnd} visible={w.visible} size={w.width}x{w.height}')
    log(f'capture={type(cap).__name__ if cap else None} '
        f'interaction={type(inter).__name__ if inter else None}')

    def grab(tag):
        f = cap.get_frame()
        if f is None:
            log(f'  {tag}: no frame')
            return None, None
        p = OUT / f'diag_{tag}.png'
        cv2.imwrite(str(p), f)
        h = hashlib.sha256(f.tobytes()).hexdigest()[:16]
        log(f'  {tag}: saved {p.name} hash={h}')
        return f, h

    log('[1] baseline')
    _, h0 = grab('before')

    log('[2] send Esc via Pynput')
    try:
        inter.send_key('esc')
        log('  send_key returned')
    except Exception as exc:
        log(f'  send_key err: {type(exc).__name__}: {exc}')
        traceback.print_exc()
    time.sleep(1.8)
    _, h1 = grab('after_esc')
    log(f'  changed: {h0 != h1}')

    log('[3] send Esc again to close')
    try:
        inter.send_key('esc')
    except Exception as exc:
        log(f'  err: {exc}')
    time.sleep(1.5)
    _, h2 = grab('after_esc2')
    log(f'  changed from baseline: {h0 != h2}')

    # 对比：用 keybd_event 直接发 Esc
    log('[4] send Esc via keybd_event (VK_ESCAPE=0x1B)')
    ctypes.windll.user32.keybd_event(0x1B, 0, 0, 0)
    time.sleep(0.05)
    ctypes.windll.user32.keybd_event(0x1B, 0, 2, 0)
    time.sleep(1.8)
    _, h3 = grab('after_keybd')
    log(f'  changed from baseline: {h0 != h3}')

    # 清理：再发一次 Esc 回到大世界
    ctypes.windll.user32.keybd_event(0x1B, 0, 0, 0)
    time.sleep(0.05)
    ctypes.windll.user32.keybd_event(0x1B, 0, 2, 0)
    time.sleep(1.0)

    runtime.quit()
    log('=== end ===')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
