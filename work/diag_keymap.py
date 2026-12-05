"""确认按键映射：M / Esc / Tab 各自打开什么。

上一轮发现 M 打开的是「美鸭梨」菜单，与项目里 daily.py 的假设（esc 开菜单、m 开地图）不符。
本脚本逐个确认，并留下截图与 OCR 文字。
"""
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'verify' / 'keymap'
OUT.mkdir(parents=True, exist_ok=True)
LOG = ROOT / 'logs' / 'verify' / 'keymap.log'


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

    import hashlib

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
        log('ABORT: no game window')
        return
    hwnd = hits[0][0]

    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(0.8)
    if win32gui.GetForegroundWindow() != hwnd:
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        time.sleep(0.5)
    log(f'hwnd={hwnd} foreground={win32gui.GetForegroundWindow() == hwnd}')

    from ok import OK
    from config import config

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
    cap = dm.capture_method
    inter = dm.interaction
    ocr = runtime.task_executor.ocr_lib()

    def read(frame):
        raw = ocr.ocr(frame)
        texts = []

        def walk(n):
            if isinstance(n, (list, tuple)):
                if (len(n) == 2 and isinstance(n[1], (list, tuple))
                        and len(n[1]) == 2 and isinstance(n[1][0], str)):
                    texts.append(n[1][0])
                    return
                for c in n:
                    walk(c)

        walk(raw)
        return texts

    def sig(frame):
        small = cv2.resize(frame, (96, 54))
        return hashlib.sha256(small.tobytes()).hexdigest()[:12]

    def grab(tag):
        f = cap.get_frame()
        if f is None:
            return None, None, []
        cv2.imwrite(str(OUT / f'{tag}.png'), f)
        return f, sig(f), read(f)

    # 先回到确定的大世界
    log('--- 回到大世界（按 esc 两次） ---')
    for _ in range(2):
        inter.send_key('esc')
        time.sleep(1.2)
    frame, base, texts = grab('00_world')
    log(f'world sig={base}')
    log(f'world TEXT: {" | ".join(texts[:25])}')

    def probe(key, label):
        log(f'--- {label}: 按 {key} ---')
        inter.send_key(key)
        time.sleep(2.0)
        f, s, t = grab(f'{label}')
        changed = s != base
        log(f'  sig={s} changed={changed}')
        log(f'  TEXT: {" | ".join(t[:25])}')
        # 关回去
        inter.send_key(key)
        time.sleep(1.6)
        f2, s2, t2 = grab(f'{label}_back')
        log(f'  back sig={s2} restored={s2 == base}')
        if s2 != base:
            # 用 esc 兜底
            inter.send_key('esc')
            time.sleep(1.2)
        return changed, t

    probe('m', '01_key_m')
    probe('esc', '02_key_esc')
    probe('tab', '03_key_tab')
    probe('capslock', '04_key_caps')

    runtime.quit()
    log('=== end ===')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
