"""最小截屏探针：绕过任务框架，直接走 DeviceManager 拿一帧。

用来区分「截屏后端问题」和「任务框架问题」。不改游戏状态。
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402

print('--- import ok ---', flush=True)
from ok import OK  # noqa: E402
from config import config  # noqa: E402

print('--- build headless runtime ---', flush=True)
settings = dict(config)
settings['gui'] = None
settings['use_gui'] = False
settings['mcp'] = dict(settings.get('mcp') or {})
settings['mcp']['enabled'] = False

t0 = time.time()
runtime = OK(settings)
print(f'OK() done in {time.time() - t0:.1f}s', flush=True)
print('init_error:', getattr(runtime, 'init_error', None), flush=True)

dm = runtime.device_manager
print('device_manager:', type(dm).__name__, flush=True)

print('--- refresh ---', flush=True)
dm.refresh()
print(f'refresh done in {time.time() - t0:.1f}s', flush=True)
print('hwnd_window.hwnd:', dm.hwnd_window.hwnd, flush=True)
print('capture_method:', type(dm.capture_method).__name__ if dm.capture_method else None, flush=True)
print('interaction:', type(dm.interaction).__name__ if dm.interaction else None, flush=True)

print('--- start ---', flush=True)
dm.start()
print(f'start done in {time.time() - t0:.1f}s', flush=True)

out = ROOT / 'logs' / 'observe'
out.mkdir(parents=True, exist_ok=True)
for i in range(3):
    frame = dm.capture_method.get_frame_from_stream()
    if frame is None:
        print(f'frame {i}: None', flush=True)
        time.sleep(0.4)
        continue
    print(f'frame {i}: {frame.shape}', flush=True)
    cv2.imwrite(str(out / f'probe_{i}.png'), frame)

# 窗口信息
w = dm.hwnd_window
print('is_foreground:', w.is_foreground(), flush=True)
print('--- done ---', flush=True)
dm.close()
runtime.quit()
