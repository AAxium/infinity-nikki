"""诊断：测试多个按键，找出游戏真正响应的。

当前 HUD 有任务追踪提示，怀疑有对话/任务状态拦截了 Esc。
逐个测试 M / Esc / Tab / F / X，看哪个能改变画面。
"""
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'verify'
OUT.mkdir(parents=True, exist_ok=True)
LOG = OUT / 'keys_diag.log'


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
    log(f'game hwnd={hwnd}')

    # 置前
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
    log(f'foreground is game: {win32gui.GetForegroundWindow() == hwnd}')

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
    log(f'capture={type(cap).__name__ if cap else None} '
        f'interaction={type(inter).__name__ if inter else None}')

    def sig(frame):
        # 用缩小后的灰度图做签名，忽略细微动画
        small = cv2.resize(frame, (96, 54))
        return hashlib.sha256(small.tobytes()).hexdigest()[:12]

    def grab(tag):
        f = cap.get_frame()
        if f is None:
            return None, None
        cv2.imwrite(str(OUT / f'key_{tag}.png'), f)
        return f, sig(f)

    base_frame, base = grab('00_base')
    log(f'baseline sig={base}')

    tests = [
        ('m', 'map'),
        ('esc', 'esc'),
        ('tab', 'tab'),
        ('f', 'f'),
        ('x', 'x'),
        ('capslock', 'caps'),
    ]

    for key, tag in tests:
        log(f'--- send {key} ---')
        try:
            inter.send_key(key)
        except Exception as exc:
            log(f'  err: {type(exc).__name__}: {exc}')
            continue
        time.sleep(1.6)
        frame, s = grab(f'{tag}')
        changed = s != base
        log(f'  sig={s} changed={changed}')
        if changed:
            # 尝试读文字判断是什么界面
            try:
                raw = runtime.task_executor.ocr_lib().ocr(frame)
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
                log('  TEXT: ' + ' | '.join(texts[:20]))
            except Exception as exc:
                log(f'  ocr err: {exc}')
            # 回退：再按一次同键
            log(f'  revert: send {key} again')
            try:
                inter.send_key(key)
                time.sleep(1.4)
            except Exception:
                pass
            _, base = grab(f'{tag}_back')
            log(f'  new baseline sig={base}')
        else:
            log('  no change, continue')

    runtime.quit()
    log('=== end ===')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
