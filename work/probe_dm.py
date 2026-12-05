"""追踪 DeviceManager 的 refresh/start 流程，定位窗口尺寸为何归零。

逐阶段打印 hwnd_window 的关键字段，并直接调用 get_window_bounds 对照。
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from ok import OK  # noqa: E402
from config import config  # noqa: E402


def dump(tag, w):
    print(f'[{tag}] hwnd={w.hwnd} top={w.top_hwnd} exists={w.exists} visible={w.visible} '
          f'xy=({w.x},{w.y}) win={w.window_width}x{w.window_height} '
          f'client={w.client_width}x{w.client_height} size={w.width}x{w.height} scale={w.scaling} '
          f'real={w.real_width}x{w.real_height}', flush=True)


settings = dict(config)
settings['gui'] = None
settings['use_gui'] = False
settings['mcp'] = dict(settings.get('mcp') or {})
settings['mcp']['enabled'] = False

print('building OK...', flush=True)
runtime = OK(settings)
dm = runtime.device_manager
print('dm:', type(dm).__name__, flush=True)
print('windows config:', dm.windows_capture_config, flush=True)
print('interaction cfg:', dm.windows_capture_config.get('interaction'), flush=True)
dump('after OK', dm.hwnd_window)

print('--- do_refresh ---', flush=True)
dm.do_refresh(True)
dump('after do_refresh', dm.hwnd_window)
print('capture_method:', type(dm.capture_method).__name__ if dm.capture_method else None, flush=True)
print('interaction:', type(dm.interaction).__name__ if dm.interaction else None, flush=True)

print('--- do_update_window_size direct ---', flush=True)
dm.hwnd_window.do_update_window_size()
dump('after update', dm.hwnd_window)

print('--- do_start ---', flush=True)
try:
    dm.do_start()
except Exception as exc:
    print('do_start error:', type(exc).__name__, exc, flush=True)
time.sleep(1.5)
dump('after do_start', dm.hwnd_window)
print('capture_method:', type(dm.capture_method).__name__ if dm.capture_method else None, flush=True)

if dm.capture_method:
    for i in range(2):
        frame = dm.capture_method.get_frame_from_stream()
        print(f'frame{i}:', None if frame is None else frame.shape, flush=True)
        if frame is not None:
            import cv2
            out = ROOT / 'logs' / 'observe'
            out.mkdir(parents=True, exist_ok=True)
            cv2.imwrite(str(out / f'dm_{i}.png'), frame)

runtime.quit()
print('done', flush=True)
