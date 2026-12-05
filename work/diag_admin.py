"""诊断提权后的截屏：为什么 admin 进程 get_frame() 返回 None。

逐步打印窗口状态、capture 对象、多次 get_frame 尝试。
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
from ok import OK  # noqa: E402
from config import config  # noqa: E402

OUT = ROOT / 'logs' / 'observe'
OUT.mkdir(parents=True, exist_ok=True)


def main():
    settings = dict(config)
    settings['gui'] = None
    settings['use_gui'] = False
    settings['mcp'] = dict(settings.get('mcp') or {})
    settings['mcp']['enabled'] = False

    print('[a] building', flush=True)
    runtime = OK(settings)
    dm = runtime.device_manager
    w = dm.hwnd_window
    print(f'[b] hwnd={w.hwnd} exists={w.exists} visible={w.visible} '
          f'size={w.width}x{w.height} client={w.client_width}x{w.client_height}', flush=True)

    dm.do_refresh(True)
    time.sleep(0.3)
    print(f'[c] refresh -> hwnd={w.hwnd} visible={w.visible} size={w.width}x{w.height}', flush=True)

    dm.do_start()
    time.sleep(1.0)
    cap = dm.capture_method
    print(f'[d] capture={type(cap).__name__ if cap else None}', flush=True)
    if cap is None:
        print('no capture; interaction=', dm.interaction, flush=True)
        runtime.quit()
        return 1

    print(f'[e] cap attrs: name={getattr(cap,"name",None)} '
          f'w={getattr(cap,"width",None)} h={getattr(cap,"height",None)} '
          f'connected={getattr(cap,"connected",None)}', flush=True)

    for i in range(8):
        f = cap.get_frame()
        size = None if f is None else f.shape
        print(f'[f.{i}] frame={size}', flush=True)
        if f is not None:
            cv2.imwrite(str(OUT / 'admin_frame.png'), f)
            print('[g] saved admin_frame.png', flush=True)
            break
        time.sleep(0.5)
    else:
        print('[g] all None', flush=True)
        # 退一步：直接抓桌面
        try:
            from PIL import ImageGrab
            img = ImageGrab.grab()
            img.save(str(OUT / 'admin_desktop.png'))
            print(f'[h] desktop grab ok {img.size}', flush=True)
        except Exception as e:
            print('[h] desktop grab err', e, flush=True)

    runtime.quit()
    return 0


if __name__ == '__main__':
    sys.exit(main())
