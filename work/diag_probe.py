"""验证按键是否真的送达：对比「发键」与「不发键」的画面变化。

如果连按同一个键 5 次画面都完全一样（像素级），说明按键没送达。
如果画面有小幅变化，说明游戏在响应（只是可能被拦截）。
"""
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'verify' / 'probe'
OUT.mkdir(parents=True, exist_ok=True)
LOG = ROOT / 'logs' / 'verify' / 'probe.log'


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

    import cv2
    import numpy as np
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
        time.sleep(0.8)
    for _ in range(3):
        if win32gui.GetForegroundWindow() == hwnd:
            break
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        time.sleep(0.4)
    log(f'hwnd={hwnd} fg={win32gui.GetForegroundWindow() == hwnd}')

    from ok import OK
    from config import config
    from tasks.daily_ui import DeviceUI

    settings = dict(config)
    settings['gui'] = None
    settings['use_gui'] = False
    settings['mcp'] = dict(settings.get('mcp') or {})
    settings['mcp']['enabled'] = False

    runtime = OK(settings)
    dm = runtime.device_manager
    dm.do_refresh(True)
    time.sleep(0.4)
    dm.do_start()
    time.sleep(0.8)

    ad = DeviceUI(dm, runtime.task_executor.ocr_lib())
    cap = ad.cap

    def grab(tag):
        f = cap.get_frame()
        if f is not None:
            cv2.imwrite(str(OUT / f'{tag}.png'), f)
        return f

    def diff(a, b):
        if a is None or b is None:
            return None
        if a.shape != b.shape:
            return 'shape mismatch'
        d = cv2.absdiff(a, b)
        return dict(mean=round(float(d.mean()), 3),
                    max=int(d.max()),
                    changed_px=int((d.sum(axis=2) > 12).sum()))

    # ---- 基线：不发键，连拍 3 张，看自然变化 ----
    log('[1] 基线：不发键连拍')
    frames = []
    for i in range(3):
        f = grab(f'base_{i}')
        frames.append(f)
        time.sleep(1.2)
    for i in range(1, 3):
        log(f'  base_0 vs base_{i}: {diff(frames[0], frames[i])}')

    # ---- 测试：发 esc 5 次 ----
    log('[2] 发 esc 5 次')
    base = grab('esc_base')
    for i in range(5):
        ad.inter.send_key('esc')
        time.sleep(1.2)
        f = grab(f'esc_{i}')
        log(f'  esc#{i + 1}: {diff(base, f)}')
        base = f

    # ---- 测试：发 m 5 次 ----
    log('[3] 发 m 5 次')
    base = grab('m_base')
    for i in range(5):
        ad.inter.send_key('m')
        time.sleep(1.2)
        f = grab(f'm_{i}')
        log(f'  m#{i + 1}: {diff(base, f)}')
        base = f

    # ---- 测试：发 capslock 5 次 ----
    log('[4] 发 capslock 5 次')
    base = grab('caps_base')
    for i in range(5):
        ad.inter.send_key('capslock')
        time.sleep(1.2)
        f = grab(f'caps_{i}')
        log(f'  caps#{i + 1}: {diff(base, f)}')
        base = f

    runtime.quit()
    log('=== end ===')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
