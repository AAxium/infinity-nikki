"""诊断：当前为什么按键无效。

HUD 显示「动作」「快捷设置」浮层，怀疑是某个 UI 打开了在拦截按键。
逐步按 Esc 清理浮层，每步截图 + OCR。
"""
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'verify' / 'clean'
OUT.mkdir(parents=True, exist_ok=True)
LOG = ROOT / 'logs' / 'verify' / 'clean.log'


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
        return ui.state(f), [b.name for b in boxes]

    st, names = snap('00_start')
    log(f'起始: {st}')
    log(f'  文字: {" | ".join(names[:20])}')

    # 检查关键浮层词
    joined = ' '.join(names)
    has_action = '动作' in joined
    has_quick = '快捷设置' in joined
    log(f'  有「动作」浮层: {has_action}')
    log(f'  有「快捷设置」浮层: {has_quick}')

    # 连按 Esc 清理
    log('--- 连按 Esc 5 次清理浮层 ---')
    for i in range(5):
        ad.inter.send_key('esc')
        time.sleep(1.5)
        st, names = snap(f'01_esc_{i}')
        joined = ' '.join(names)
        log(f'  esc#{i+1}: state={st} 动作={"动作" in joined} 快捷={"快捷设置" in joined}')
        log(f'    文字: {" | ".join(names[:15])}')

    # 测试 M
    log('--- 测试 M 开地图 ---')
    ad.inter.send_key('m')
    time.sleep(2.5)
    st, names = snap('02_map')
    log(f'  state={st}')
    log(f'  文字: {" | ".join(names[:20])}')

    # 再按 M 关
    if st == 'map':
        ad.inter.send_key('m')
        time.sleep(2.0)
        st, names = snap('03_back')
        log(f'  关闭后 state={st}')

    # 测试 CapsLock
    log('--- 测试 CapsLock 开美鸭梨 ---')
    ad.inter.send_key('capslock')
    time.sleep(2.5)
    st, names = snap('04_pearpal')
    log(f'  state={st}')
    log(f'  文字: {" | ".join(names[:20])}')

    runtime.quit()
    log('=== end ===')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
