"""提权诊断（自带日志文件）：验证 admin 进程能否截到游戏画面，以及 Pynput 是否可用。

所有输出同时写到 logs/observe/admin_diag.log，便于从非提权会话读取结果。
"""
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'observe'
OUT.mkdir(parents=True, exist_ok=True)
LOG = OUT / 'admin_diag.log'


class Tee:
    def __init__(self, path):
        self.f = open(path, 'w', encoding='utf-8', buffering=1)

    def write(self, s):
        self.f.write(s)
        self.f.flush()

    def flush(self):
        self.f.flush()


def log(msg):
    print(msg, flush=True)


def main():
    sys.stdout = Tee(LOG)
    sys.stderr = sys.stdout
    log('=== admin diag start ===')

    import ctypes
    try:
        elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        elevated = False
    log(f'elevated={elevated}')

    import cv2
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
    log(f'hwnd={w.hwnd} exists={w.exists} visible={w.visible} '
        f'size={w.width}x{w.height} client={w.client_width}x{w.client_height}')

    dm.do_refresh(True)
    time.sleep(0.3)
    log(f'after refresh hwnd={w.hwnd} visible={w.visible} size={w.width}x{w.height}')

    dm.do_start()
    time.sleep(1.0)
    cap = dm.capture_method
    log(f'capture={type(cap).__name__ if cap else None} '
        f'interaction={type(dm.interaction).__name__ if dm.interaction else None}')

    got = None
    if cap:
        for i in range(8):
            f = cap.get_frame()
            log(f'frame[{i}]={None if f is None else f.shape}')
            if f is not None:
                got = f
                break
            time.sleep(0.5)
    if got is not None:
        cv2.imwrite(str(OUT / 'admin_frame.png'), got)
        log(f'saved admin_frame.png {got.shape}')

    # Pynput 是否可用
    try:
        from ok.device.interaction_methods.pynput import PynputInteraction
        pi = PynputInteraction(cap, w) if cap else None
        log(f'pynput construct ok: {pi is not None}')
        if pi:
            log('trying send_key("m")...')
            pi.send_key('m')
            time.sleep(1.2)
            f2 = cap.get_frame()
            if f2 is not None:
                cv2.imwrite(str(OUT / 'admin_after_m.png'), f2)
                log('saved admin_after_m.png')
    except Exception as exc:
        log(f'pynput err: {type(exc).__name__}: {exc}')
        log(traceback.format_exc())

    runtime.quit()
    log('=== admin diag end ===')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
        raise
