"""只读截屏验证：能不能稳定拿到画面。

刻意不做任何窗口操作（不 ShowWindow / 不 MoveWindow / 不 SetForegroundWindow），
只读 config 里配置的窗口，取 3 帧并落盘，验证链路稳定。
"""
import json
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

    runtime = OK(settings)
    dm = runtime.device_manager
    w = dm.hwnd_window
    print(f'[1] hwnd={w.hwnd} exists={w.exists} visible={w.visible} '
          f'size={w.width}x{w.height} real={w.real_width}x{w.real_height}', flush=True)

    dm.do_refresh(True)
    print(f'[2] after refresh hwnd={w.hwnd} size={w.width}x{w.height}', flush=True)

    dm.do_start()
    time.sleep(0.6)
    cap = dm.capture_method
    print(f'[3] capture={type(cap).__name__ if cap else None} interaction={type(dm.interaction).__name__ if dm.interaction else None}', flush=True)

    results = []
    for i in range(3):
        frame = cap.get_frame() if cap else None
        ok = frame is not None
        shape = frame.shape if ok else None
        if ok:
            cv2.imwrite(str(OUT / f'verify_{i}.png'), frame)
        results.append(dict(index=i, ok=ok, shape=list(shape) if shape else None))
        print(f'[4.{i}] ok={ok} shape={shape}', flush=True)
        time.sleep(0.35)

    report = dict(hwnd=w.hwnd, size=[w.width, w.height],
                  real=[w.real_width, w.real_height],
                  visible=bool(w.visible), exists=bool(w.exists),
                  capture=type(cap).__name__ if cap else None,
                  interaction=type(dm.interaction).__name__ if dm.interaction else None,
                  frames=results)
    (OUT / 'verify.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print('written verify.json', flush=True)
    runtime.quit()


if __name__ == '__main__':
    main()
