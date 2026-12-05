"""找出美鸭梨菜单的鼠标入口。

CapsLock 按键不稳定，改找 HUD 上的菜单按钮位置。
在大世界截图，找右上角/左上角可能的面板图标。
"""
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'verify' / 'menu'
OUT.mkdir(parents=True, exist_ok=True)
LOG = ROOT / 'logs' / 'verify' / 'menu.log'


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

    # 确保在大世界
    if ui.state() != 'world':
        ui.to_world()
    log(f'state={ui.state()}')

    f = ad.frame()
    cv2.imwrite(str(OUT / '00_world.png'), f)
    boxes = ad.ocr(f)
    log(f'HUD {len(boxes)} 段:')
    for b in sorted(boxes, key=lambda x: (x.y, x.x)):
        log(f'  ({b.x:4d},{b.y:4d}) {b.width:3d}x{b.height:2d}  {b.name}')

    # 用颜色找 HUD 图标：高亮/高饱和的圆形按钮
    import numpy as np
    hsv = cv2.cvtColor(f, cv2.COLOR_BGR2HSV)
    h, w = f.shape[:2]

    # 右上角区域（菜单常在右上）
    regions = {
        'top_right': (int(w * .78), 0, w, int(h * .18)),
        'top_left': (0, 0, int(w * .22), int(h * .18)),
        'bottom_right': (int(w * .78), int(h * .82), w, h),
        'left_edge': (0, int(h * .3), int(w * .12), int(h * .7)),
    }
    for name, (x0, y0, x1, y1) in regions.items():
        roi = f[y0:y1, x0:x1]
        roi_hsv = hsv[y0:y1, x0:x1]
        # 找明亮且饱和的区域（图标）
        bright = (roi_hsv[:, :, 2] > 180) & (roi_hsv[:, :, 1] > 60)
        cnt = int(bright.sum())
        log(f'  {name}: {roi.shape[1]}x{roi.shape[0]} 明亮饱和像素={cnt}')

    # 尝试点击几个候选位置
    log('')
    log('--- 尝试点击候选菜单位置 ---')
    candidates = [
        ('右上角内', (0.955, 0.045)),
        ('右上角外', (0.975, 0.03)),
        ('左上角', (0.03, 0.045)),
        ('左下角', (0.03, 0.95)),
        ('右下角', (0.97, 0.95)),
    ]
    for label, (rx, ry) in candidates:
        cx, cy = int(rx * w), int(ry * h)
        log(f'  点击 {label} ({cx},{cy})')
        ad.inter.click(cx, cy)
        time.sleep(2.0)
        st = ui.state()
        log(f'    -> {st}')
        if st in ('pearpal', 'dig'):
            log(f'    命中！{label} 可打开菜单')
            f2 = ad.frame()
            cv2.imwrite(str(OUT / f'01_hit_{label}.png'), f2)
            b2 = ad.ocr(f2)
            log(f'    文字: {" | ".join(b.name for b in b2[:20])}')
            # 回退
            for _ in range(3):
                if ui.state() == 'world':
                    break
                ad.inter.send_key('esc')
                time.sleep(1.5)
            break
    else:
        log('  所有候选位置都无效')

    runtime.quit()
    log('=== end ===')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
