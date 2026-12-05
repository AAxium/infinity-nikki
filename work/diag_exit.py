"""诊断：挖掘界面怎么退出。

当前卡在 dig 界面，尝试：
  1. 精确定位右上角 X 并点击（多个候选位置）
  2. 尝试 Esc / Tab / Backspace
  3. 每次操作后截图 + OCR 判断状态
"""
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'verify' / 'exit'
OUT.mkdir(parents=True, exist_ok=True)
LOG = ROOT / 'logs' / 'verify' / 'exit.log'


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
    log(f'size={adapter.width}x{adapter.height}')

    def shot(tag):
        f = adapter.frame()
        if f is not None:
            cv2.imwrite(str(OUT / f'{tag}.png'), f)
        return f

    def detail(tag):
        f = shot(tag)
        if f is None:
            return 'no frame', []
        boxes = adapter.ocr(f)
        st = ui.state(f)
        return st, [(b.name, b.x, b.y, b.width, b.height) for b in boxes]

    st, boxes = detail('00_start')
    log(f'起始状态: {st}')
    log('全部 OCR 段:')
    for name, x, y, w, h in sorted(boxes, key=lambda t: (t[2], t[1])):
        log(f'  ({x:4d},{y:4d}) {w:3d}x{h:2d}  {name}')

    # 找所有像 X / 关闭 的元素
    log('')
    log('候选关闭元素:')
    for name, x, y, w, h in boxes:
        if name.strip() in ('X', 'x', '×', '关闭', 'Esc', '返回'):
            log(f'  {name!r} at ({x},{y}) {w}x{h} -> 中心 ({x + w // 2},{y + h // 2})')

    # 尝试点击各个候选位置
    candidates = [(1714 + 19, 22 + 19)]
    for name, x, y, w, h in boxes:
        if name.strip() in ('X', 'x', '×', '关闭', '返回'):
            candidates.append((x + w // 2, y + h // 2))

    for i, (cx, cy) in enumerate(candidates):
        log(f'--- 点击候选 {i}: ({cx},{cy}) ---')
        ui.tap_px((cx, cy), wait=2.0)
        st2, _ = detail(f'01_click_{i}')
        log(f'  -> {st2}')
        if st2 != 'dig':
            log('  已离开挖掘界面')
            break

    # 键盘兜底
    if st2 == 'dig':
        for key in ('esc', 'tab', 'backspace', 'm', 'capslock'):
            log(f'--- 按键 {key} ---')
            ui.key(key, wait=1.8)
            st3, _ = detail(f'02_key_{key}')
            log(f'  -> {st3}')
            if st3 != 'dig':
                log(f'  {key} 有效')
                break

    runtime.quit()
    log('=== end ===')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
