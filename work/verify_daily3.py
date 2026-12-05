"""验证日常（修正 OCR 解析）：把游戏拉到前台，读大世界与美鸭梨菜单。

onnxocr 的 ocr() 返回嵌套结构 [[[box, (text, score)], ...]]，外面多包一层，
之前的解析把它全丢了。这里做扁平化处理。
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


def flatten_ocr(raw):
    """把 onnxocr 的任意嵌套返回拍平成 [(box, (text, score)), ...]。"""
    out = []

    def walk(node):
        if isinstance(node, (list, tuple)):
            # 形如 [box, (text, score)] 的最小单元
            if (len(node) == 2 and isinstance(node[1], (list, tuple))
                    and len(node[1]) == 2 and isinstance(node[1][0], str)):
                out.append(node)
                return
            for child in node:
                walk(child)

    walk(raw)
    return out


def to_items(pairs):
    items = []
    for box, (text, score) in pairs:
        try:
            xs = [p[0] for p in box]
            ys = [p[1] for p in box]
        except Exception:
            continue
        items.append(dict(text=str(text), score=round(float(score), 3),
                          x=int(min(xs)), y=int(min(ys)),
                          w=int(max(xs) - min(xs)), h=int(max(ys) - min(ys))))
    items.sort(key=lambda d: (round(d['y'] / 22), d['x']))
    return items


def find_game_hwnd():
    import win32gui
    found = []

    def cb(h, _):
        try:
            if win32gui.GetClassName(h) == 'UnrealWindow' and '暖暖' in win32gui.GetWindowText(h):
                found.append(h)
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, found)
    return found[0] if found else 0


def bring_front(hwnd):
    import ctypes
    import win32con
    import win32gui
    if not hwnd:
        return False
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(0.8)
    if win32gui.GetForegroundWindow() == hwnd:
        return True
    try:
        win32gui.BringWindowToTop(hwnd)
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    time.sleep(0.5)
    if win32gui.GetForegroundWindow() != hwnd:
        ctypes.windll.user32.keybd_event(0x12, 0, 0, 0)
        ctypes.windll.user32.keybd_event(0x12, 0, 2, 0)
        time.sleep(0.2)
        try:
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        time.sleep(0.4)
    return win32gui.GetForegroundWindow() == hwnd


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
    log(f'brought to front: {bring_front(hwnd)}')

    import cv2
    from ok import OK
    from config import config

    settings = dict(config)
    settings['gui'] = None
    settings['use_gui'] = False
    settings['mcp'] = dict(settings.get('mcp') or {})
    settings['mcp']['enabled'] = False

    runtime = OK(settings)
    dm = runtime.device_manager
    w = dm.hwnd_window
    for _ in range(8):
        dm.do_refresh(True)
        time.sleep(0.3)
        if w.visible and w.width > 0:
            break
    dm.do_start()
    time.sleep(0.8)
    cap = dm.capture_method
    inter = dm.interaction
    log(f'hwnd={w.hwnd} visible={w.visible} size={w.width}x{w.height}')
    log(f'capture={type(cap).__name__ if cap else None} interaction={type(inter).__name__ if inter else None}')
    assert cap is not None

    ocr_lib = runtime.task_executor.ocr_lib()

    def grab(tag):
        for _ in range(6):
            f = cap.get_frame()
            if f is not None:
                cv2.imwrite(str(folder / f'{tag}.png'), f)
                return f
            time.sleep(0.4)
        return None

    def read(frame):
        raw = ocr_lib.ocr(frame)
        pairs = flatten_ocr(raw)
        items = to_items(pairs)
        return items, ' | '.join(d['text'] for d in items)

    report = dict(stamp=stamp, hwnd=hwnd, steps={}, texts={})
    world_keys = ['无限之心', 'CapsLock', '任务', '商城', '美鸭梨']

    # --- 1. 当前界面（可能是菜单，也可能是大世界）---
    log('[1] 当前界面')
    f1 = grab('01_current')
    items1, text1 = read(f1)
    report['texts']['current'] = text1
    log(f'    OCR {len(items1)} 段')
    log('    TEXT: ' + text1[:600])
    report['steps']['current'] = dict(boxes=len(items1), ok=len(items1) > 0)
    menu_keys = ['美鸭梨', '每日灵感', '奇想探索等级', '大喵相册', '奇迹之旅', '背包']
    cur_menu = [k for k in menu_keys if k in text1]
    cur_world = [k for k in ['无限之心', 'CapsLock', '心誓'] if k in text1]
    log(f'    菜单特征={cur_menu}  大世界特征={cur_world}')

    # --- 2. 如果在菜单，按 Esc 回大世界 ---
    if cur_menu and not cur_world:
        log('[2] 在菜单中，按 Esc 返回大世界')
        inter.send_key('esc')
        time.sleep(1.6)
        f2 = grab('02_world')
        items2, text2 = read(f2)
        report['texts']['world'] = text2
        log(f'    OCR {len(items2)} 段')
        log('    TEXT: ' + text2[:600])
        w_hits = [k for k in world_keys if k in text2]
        report['steps']['world'] = dict(hits=w_hits, ok=bool(w_hits))
        log(f'    大世界 hits={w_hits} ok={bool(w_hits)}')
        m = re.search(r'(\d+)\s*/\s*(\d+)', text2)
        if m:
            report['steps']['numbers'] = dict(found=m.group(0), ok=True)
            log(f'    首个分数读数: {m.group(0)}')
    else:
        log('[2] 已在大世界，跳过 Esc')
        w_hits = [k for k in world_keys if k in text1]
        report['steps']['world'] = dict(hits=w_hits, ok=bool(w_hits))

    # --- 3. 再开菜单，验证入口识别 ---
    log('[3] Esc 打开菜单并识别入口')
    inter.send_key('esc')
    time.sleep(1.8)
    f3 = grab('03_menu')
    items3, text3 = read(f3)
    report['texts']['menu'] = text3
    log(f'    OCR {len(items3)} 段')
    log('    TEXT: ' + text3[:600])
    m_hits = [k for k in menu_keys if k in text3]
    report['steps']['menu'] = dict(hits=m_hits, ok=bool(m_hits))
    log(f'    菜单 hits={m_hits} ok={bool(m_hits)}')

    # 记录「每日灵感」按钮的坐标，供后续点击
    for it in items3:
        if '每日灵感' in it['text']:
            report['steps']['daily_inspiration'] = dict(
                x=it['x'] + it['w'] // 2, y=it['y'] + it['h'] // 2,
                rel_x=round((it['x'] + it['w'] / 2) / f3.shape[1], 4),
                rel_y=round((it['y'] + it['h'] / 2) / f3.shape[0], 4), ok=True)
            log(f"    每日灵感 按钮: abs=({it['x'] + it['w']//2},{it['y'] + it['h']//2}) "
                f"rel=({report['steps']['daily_inspiration']['rel_x']},{report['steps']['daily_inspiration']['rel_y']})")
            break

    # --- 4. 关闭，恢复 ---
    log('[4] Esc 关闭菜单')
    inter.send_key('esc')
    time.sleep(1.4)
    f4 = grab('04_back')
    items4, text4 = read(f4)
    report['texts']['back'] = text4
    restored = bool([k for k in ['无限之心', 'CapsLock', '心誓'] if k in text4])
    report['steps']['restore'] = dict(ok=restored)
    log(f'    恢复大世界: {restored}')

    (folder / 'verify.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    ok_steps = [k for k, v in report['steps'].items() if v.get('ok')]
    bad_steps = [k for k, v in report['steps'].items() if not v.get('ok')]
    log(f'PASS: {ok_steps}')
    log(f'FAIL: {bad_steps}')
    log(f'written {folder / "verify.json"}')
    log('=== end ===')

    runtime.quit()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
