"""精确点击 CapsLock 提示附近的图标。

HUD 实测：CapsLock 提示在 (1826, 214) 58x20。
游戏习惯把按键提示标在图标右下角，所以图标中心约在 (1826-20, 214-10)。
同时测试「奇迹之旅」「共鸣」等已知菜单入口。
"""
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'verify' / 'menu2'
OUT.mkdir(parents=True, exist_ok=True)
LOG = ROOT / 'logs' / 'verify' / 'menu2.log'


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

    if ui.state() != 'world':
        ui.to_world()
    log(f'state={ui.state()}')

    f = ad.frame()
    boxes = ad.ocr(f)
    # 精确定位各提示
    hints = {}
    for b in boxes:
        n = b.name.strip()
        if n in ('CapsLock', 'F12', 'ESC', '奇迹之旅', '共鸣', '心誓'):
            hints[n] = (b.x, b.y, b.width, b.height)
    log(f'关键元素: {hints}')

    # 计算候选点击点
    cands = []
    if 'CapsLock' in hints:
        x, y, w, h = hints['CapsLock']
        cx, cy = x + w // 2, y + h // 2
        # 提示通常在图标右下，图标在左上方向
        for dx, dy in ((-45, -5), (-45, 5), (-35, -18), (-55, 0), (0, -30), (-30, -30)):
            cands.append((f'CapsLock提示偏移({dx},{dy})', (cx + dx, cy + dy)))
    for name in ('奇迹之旅', '共鸣'):
        if name in hints:
            x, y, w, h = hints[name]
            cands.append((f'点{name}', (x + w // 2, y + h // 2)))

    log('')
    log('--- 逐个尝试 ---')
    for label, (cx, cy) in cands:
        if not (0 < cx < 1920 and 0 < cy < 1080):
            continue
        log(f'  {label} ({cx},{cy})')
        ad.inter.click(cx, cy)
        time.sleep(2.2)
        st = ui.state()
        log(f'    -> {st}')
        if st in ('pearpal', 'dig'):
            log(f'    命中！')
            f2 = ad.frame()
            cv2.imwrite(str(OUT / '01_hit.png'), f2)
            b2 = ad.ocr(f2)
            log(f'    文字: {" | ".join(b.name for b in b2[:22])}')
            break
        # 如果进了别的界面，退回来
        if st != 'world':
            for _ in range(3):
                if ui.state() == 'world':
                    break
                ad.inter.send_key('esc')
                time.sleep(1.4)

    runtime.quit()
    log('=== end ===')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
