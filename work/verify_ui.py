"""用 daily_ui 的 DeviceUI 验证日常界面导航（轻量，不构造 BaseTask）。

之前版本继承 DailyTask 导致卡住，本版直接用 DeviceManager。
"""
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'verify' / 'ui'
OUT.mkdir(parents=True, exist_ok=True)
LOG = ROOT / 'logs' / 'verify' / 'ui.log'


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
    from tasks.daily_ui import DailyUI, DeviceUI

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

    adapter = DeviceUI(dm, runtime.task_executor.ocr_lib())
    ui = DailyUI(adapter)
    log(f'capture={type(dm.capture_method).__name__} '
        f'interaction={type(dm.interaction).__name__} '
        f'size={adapter.width}x{adapter.height}')

    # 先确认能拿到画面
    t0 = time.time()
    frame = adapter.frame()
    log(f'first frame: {None if frame is None else frame.shape} '
        f'({time.time() - t0:.1f}s)')
    if frame is None:
        log('ABORT: 拿不到画面')
        runtime.quit()
        return

    # 预热 OCR（首次加载模型慢，单独计时）
    t0 = time.time()
    warm = adapter.ocr(frame)
    log(f'ocr warmup: {len(warm)} boxes ({time.time() - t0:.1f}s)')
    log(f'  首行: {" | ".join(b.name for b in warm[:12])}')

    results = {}

    def shot(tag):
        f = adapter.frame()
        if f is not None:
            cv2.imwrite(str(OUT / f'{tag}.png'), f)
        return f

    # ---- 1. 回大世界 ----
    log('[1] to_world')
    shot('01_before')
    log(f'  当前: {ui.state()}')
    ok = ui.to_world()
    log(f'  结果: {ui.state()} ok={ok}')
    results['to_world'] = ok
    shot('01_after')

    # ---- 2. 开美鸭梨 ----
    log('[2] open_pearpal')
    ok = ui.open_pearpal()
    log(f'  结果: {ui.state()} ok={ok}')
    results['open_pearpal'] = ok
    shot('02_pearpal')

    # ---- 3. 进挖掘 ----
    log('[3] open_dig')
    ok = ui.open_dig()
    log(f'  结果: {ui.state()} ok={ok}')
    results['open_dig'] = ok
    shot('03_dig')

    # ---- 4. 读挖掘状态 ----
    if ok:
        log('[4] dig_status')
        st = ui.dig_status()
        log(f'  {st}')
        results['dig_status'] = st.get('queues') is not None
    else:
        results['dig_status'] = False

    # ---- 5. 关回大世界 ----
    log('[5] to_world (from dig)')
    ok = ui.to_world()
    log(f'  结果: {ui.state()} ok={ok}')
    results['close_to_world'] = ok
    shot('05_world')

    # ---- 6. 开地图 ----
    log('[6] open_map')
    ok = ui.open_map()
    log(f'  结果: {ui.state()} ok={ok}')
    results['open_map'] = ok
    shot('06_map')

    # ---- 7. 读地图三档 ----
    if ok:
        import re
        joined = ' | '.join(ui.texts())
        for pat, name in ((r'(\d+)/3\b', '星之魄'),
                          (r'(\d+)/30\b', '星光结晶'),
                          (r'(\d+)/100\b', '星光微尘')):
            m = re.search(pat, joined)
            log(f'  {name}: {m.group(0) if m else "未识别"}')

    # ---- 8. 关地图 ----
    log('[8] close_map')
    ok = ui.close_map()
    log(f'  结果: {ui.state()} ok={ok}')
    results['close_map'] = ok
    shot('08_world')

    # ---- 汇总 ----
    log('')
    log('=== 结果 ===')
    bools = [(k, v) for k, v in results.items() if isinstance(v, bool)]
    for k, v in bools:
        log(f'  {k}: {"PASS" if v else "FAIL"}')
    log(f'通过 {sum(1 for _, v in bools if v)}/{len(bools)}')

    runtime.quit()
    log('=== end ===')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
