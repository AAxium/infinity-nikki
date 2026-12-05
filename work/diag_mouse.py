"""用鼠标点击验证：绕开按键失效问题。

HUD 显示「失控的变奏曲」任务追踪，怀疑任务引导状态拦截了 M/CapsLock。
但鼠标点击应该仍然有效（之前点「美鸭梨挖掘」成功过）。

测试：
  1. 点击 HUD 上的地图图标
  2. 点击 HUD 上的菜单图标
  3. 记录每次点击后的状态
"""
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'verify' / 'mouse'
OUT.mkdir(parents=True, exist_ok=True)
LOG = ROOT / 'logs' / 'verify' / 'mouse.log'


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
    from tasks.daily_ui import DeviceUI, DailyUI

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
    ui = DailyUI(ad)

    def snap(tag):
        f = ad.frame()
        if f is not None:
            cv2.imwrite(str(OUT / f'{tag}.png'), f)
        boxes = ad.ocr(f) if f is not None else []
        return ui.state(f), [(b.name, b.x, b.y, b.width, b.height) for b in boxes]

    st, boxes = snap('00_start')
    log(f'起始 state={st}')
    log('HUD 元素（按位置）:')
    for name, x, y, w, h in sorted(boxes, key=lambda t: (t[2], t[1])):
        log(f'  ({x:4d},{y:4d}) {w:3d}x{h:2d}  {name}')

    # 找按键提示的位置：M / CapsLock / Esc 等通常标在图标旁
    hints = {}
    for name, x, y, w, h in boxes:
        key = name.strip()
        if key in ('M', 'CapsLock', 'F12', 'C', 'G', 'R', 'k', 'J', 'Esc', 'Tab'):
            hints[key] = (x, y, w, h)
    log('')
    log(f'按键提示位置: {hints}')

    # 尝试点击每个按键提示附近（图标通常在提示的左边或下方）
    log('')
    log('--- 尝试点击按键提示附近的图标 ---')
    tried = set()
    for key, (x, y, w, h) in hints.items():
        for dx, dy, label in ((-30, 0, '左'), (0, 30, '下'), (30, 0, '右')):
            cx, cy = x + w // 2 + dx, y + h // 2 + dy
            if not (0 < cx < 1920 and 0 < cy < 1080):
                continue
            sig = (cx // 20, cy // 20)
            if sig in tried:
                continue
            tried.add(sig)
            log(f'  点击 {key} 提示{label}侧 ({cx},{cy})')
            ad.inter.click(cx, cy)
            time.sleep(1.8)
            st2, _ = snap(f'01_{key}_{label}')
            log(f'    -> {st2}')
            if st2 != 'world':
                log(f'    成功进入 {st2}')
                # 回退
                ad.inter.send_key('esc')
                time.sleep(1.5)
                st3, _ = snap(f'02_back')
                log(f'    回退后 {st3}')
                if st3 != 'world':
                    ad.inter.send_key('tab')
                    time.sleep(1.5)

    runtime.quit()
    log('=== end ===')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
