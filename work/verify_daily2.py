"""验证日常（含窗口前置）：把游戏窗口拉到前台，再验证识别链路。

无限暖暖的 ForegroundBitBlt 截屏与 Pynput 输入都要求游戏在前台，
所以脚本自己负责置前（只对已存在的游戏窗口调用 SetForegroundWindow，
不移动、不改尺寸）。
"""
import json
import re
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'verify'
OUT.mkdir(parents=True, exist_ok=True)
LOG = OUT / 'daily_verify.log'


class Tee:
    def __init__(self, path):
        self.f = open(path, 'w', encoding='utf-8', buffering=1)

    def write(self, s):
        self.f.write(s)
        self.f.flush()

    def flush(self):
        self.f.flush()


def log(msg):
    print(msg, flush=True)


def find_game_hwnd():
    import win32gui

    found = []

    def cb(h, _):
        try:
            if win32gui.GetClassName(h) == 'UnrealWindow':
                if '暖暖' in win32gui.GetWindowText(h):
                    found.append(h)
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, found)
    return found[0] if found else 0


def bring_front(hwnd):
    """把游戏窗口置于前台。返回是否成功。"""
    import win32con
    import win32gui

    if not hwnd:
        return False
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            time.sleep(0.8)
        if win32gui.GetForegroundWindow() == hwnd:
            return True
        # 置前需要先解除最小化并尝试多种手段
        win32gui.BringWindowToTop(hwnd)
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        time.sleep(0.6)
        if win32gui.GetForegroundWindow() != hwnd:
            # 用 ALT 键骗过前台锁定
            import ctypes
            ctypes.windll.user32.keybd_event(0x12, 0, 0, 0)
            ctypes.windll.user32.keybd_event(0x12, 0, 2, 0)
            time.sleep(0.2)
            try:
                win32gui.SetForegroundWindow(hwnd)
            except Exception:
                pass
            time.sleep(0.5)
        return win32gui.GetForegroundWindow() == hwnd
    except Exception as exc:
        log(f'    bring_front err: {type(exc).__name__}: {exc}')
        return False


def main():
    sys.stdout = Tee(LOG)
    sys.stderr = sys.stdout

    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    folder = OUT / stamp
    folder.mkdir(parents=True, exist_ok=True)

    import ctypes
    log(f'=== daily verify {stamp} ===')
    log(f'elevated={bool(ctypes.windll.shell32.IsUserAnAdmin())}')

    hwnd = find_game_hwnd()
    log(f'game hwnd={hwnd}')
    if not hwnd:
        log('ABORT: 没找到游戏窗口')
        return

    front = bring_front(hwnd)
    log(f'brought to front: {front}')

    import cv2
    from ok import OK
    from config import config

    settings = dict(config)
    settings['gui'] = None
    settings['use_gui'] = False
    settings['mcp'] = dict(settings.get('mcp') or {})
    settings['mcp']['enabled'] = False

    log('building runtime...')
    runtime = OK(settings)
    dm = runtime.device_manager
    w = dm.hwnd_window

    # 等窗口状态刷新到 visible
    for attempt in range(8):
        dm.do_refresh(True)
        time.sleep(0.4)
        if w.visible and w.width > 0:
            break
    log(f'hwnd={w.hwnd} visible={w.visible} size={w.width}x{w.height} attempt={attempt}')

    dm.do_start()
    time.sleep(0.8)
    cap = dm.capture_method
    inter = dm.interaction
    log(f'capture={type(cap).__name__ if cap else None} interaction={type(inter).__name__ if inter else None}')
    assert cap is not None, '截屏后端未建立'

    def grab(tag):
        for _ in range(6):
            f = cap.get_frame()
            if f is not None:
                cv2.imwrite(str(folder / f'{tag}.png'), f)
                return f
            time.sleep(0.4)
        return None

    def ocr_text(frame):
        raw = runtime.task_executor.ocr_lib().ocr(frame)
        items = []
        for entry in raw:
            try:
                pts, (text, score) = entry
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                items.append(dict(text=text, score=round(float(score), 3),
                                  x=int(min(xs)), y=int(min(ys)),
                                  w=int(max(xs) - min(xs)), h=int(max(ys) - min(ys))))
            except Exception:
                continue
        items.sort(key=lambda d: (round(d['y'] / 22), d['x']))
        return items

    report = dict(stamp=stamp, hwnd=hwnd, steps={}, texts={})
    world_keys = ['无限之心', 'CapsLock', '暂无追踪中的任务', '任务', '商城']

    # --- 1. 大世界 ---
    log('[1] 大世界 HUD')
    world = grab('01_world')
    if world is None:
        log('    FAIL: 拿不到画面')
        report['steps']['world'] = dict(ok=False, reason='no frame')
    else:
        items = ocr_text(world)
        text = ' | '.join(d['text'] for d in items)
        report['texts']['world'] = text
        log('    TEXT: ' + text[:500])
        hits = [k for k in world_keys if k in text]
        report['steps']['world'] = dict(hits=hits, ok=bool(hits))
        log(f'    hits={hits} ok={bool(hits)}')
        m = re.search(r'(\d+)\s*/\s*350', text)
        if m:
            report['steps']['energy'] = dict(value=int(m.group(1)), ok=True)
            log(f'    能量: {m.group(1)}/350')

    # --- 2. Esc 菜单 ---
    log('[2] Esc 打开菜单')
    inter.send_key('esc')
    time.sleep(1.8)
    menu = grab('02_menu')
    if menu is not None:
        mitems = ocr_text(menu)
        mtext = ' | '.join(d['text'] for d in mitems)
        report['texts']['menu'] = mtext
        log('    TEXT: ' + mtext[:500])
        menu_keys = ['每日灵感', '美鸭梨挖掘', '朝夕心愿', '地图']
        mhits = [k for k in menu_keys if k in mtext]
        report['steps']['menu'] = dict(hits=mhits, ok=bool(mhits))
        log(f'    hits={mhits} ok={bool(mhits)}')

    # --- 3. 关闭 ---
    log('[3] Esc 关闭菜单')
    inter.send_key('esc')
    time.sleep(1.4)
    back = grab('03_back')
    if back is not None:
        btext = ' | '.join(d['text'] for d in ocr_text(back))
        report['texts']['back'] = btext
        restored = any(k in btext for k in world_keys)
        report['steps']['restore'] = dict(ok=restored)
        log(f'    恢复大世界: {restored}')

    (folder / 'verify.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    log(f'written {folder / "verify.json"}')

    ok_steps = [k for k, v in report['steps'].items() if v.get('ok')]
    bad_steps = [k for k, v in report['steps'].items() if not v.get('ok')]
    log(f'PASS: {ok_steps}')
    log(f'FAIL: {bad_steps}')
    log('=== end ===')

    runtime.quit()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
