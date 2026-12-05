"""按实测按键映射验证日常流程：CapsLock 开美鸭梨，M 开地图，Tab 回大世界。

实测映射（2026-12-03，游戏版本当前）：
  M          -> 星海地图
  Tab        -> 回大世界
  CapsLock   -> 美鸭梨菜单
  Esc        -> 无明显作用（既不开菜单也不关地图）

这与 tasks/daily.py 里的假设（esc 开菜单）不符，本脚本用来验证正确路径。
"""
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'verify' / 'flow'
OUT.mkdir(parents=True, exist_ok=True)
LOG = ROOT / 'logs' / 'verify' / 'flow.log'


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


WORLD_KEYS = ('CapsLock', '心誓', '失控的变奏曲')
MAP_KEYS = ('地图', '标记点筛选', '创建标记点')
PEAR_KEYS = ('美鸭梨', '美鸭梨挖掘', '搭配师课题')


def classify(texts):
    joined = ' '.join(texts)
    if any(k in joined for k in MAP_KEYS):
        return 'map'
    if any(k in joined for k in PEAR_KEYS):
        return 'pearpal'
    if any(k in joined for k in WORLD_KEYS):
        return 'world'
    return 'unknown'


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
    cap = dm.capture_method
    inter = dm.interaction
    ocr = runtime.task_executor.ocr_lib()

    def read(frame):
        raw = ocr.ocr(frame)
        texts = []

        def walk(n):
            if isinstance(n, (list, tuple)):
                if (len(n) == 2 and isinstance(n[1], (list, tuple))
                        and len(n[1]) == 2 and isinstance(n[1][0], str)):
                    texts.append(n[1][0])
                    return
                for c in n:
                    walk(c)

        walk(raw)
        return texts

    def grab(tag):
        f = cap.get_frame()
        if f is None:
            return None, []
        cv2.imwrite(str(OUT / f'{tag}.png'), f)
        return f, read(f)

    results = {}

    # ---- 1. 回到大世界 ----
    log('[1] 回大世界')
    frame, texts = grab('01_initial')
    state = classify(texts)
    log(f'  初始状态: {state}')
    for attempt in range(3):
        if state == 'world':
            break
        inter.send_key('tab')
        time.sleep(1.6)
        frame, texts = grab(f'01_back_{attempt}')
        state = classify(texts)
        log(f'  Tab 第{attempt+1}次 -> {state}')
    results['world'] = state == 'world'

    # ---- 2. CapsLock 开美鸭梨 ----
    log('[2] CapsLock 开美鸭梨菜单')
    inter.send_key('capslock')
    time.sleep(2.0)
    frame, texts = grab('02_pearpal')
    state = classify(texts)
    log(f'  状态: {state}')
    log(f'  TEXT: {" | ".join(texts[:25])}')
    results['pearpal'] = state == 'pearpal'

    # 找「每日灵感」入口
    if results['pearpal']:
        joined = ' | '.join(texts)
        log(f'  含每日灵感: {"每日灵感" in joined}')
        log(f'  含美鸭梨挖掘: {"美鸭梨挖掘" in joined}')

    # ---- 3. 关菜单 ----
    log('[3] 关菜单回大世界')
    inter.send_key('capslock')
    time.sleep(1.6)
    frame, texts = grab('03_after_pearpal')
    state = classify(texts)
    log(f'  状态: {state}')
    if state != 'world':
        inter.send_key('tab')
        time.sleep(1.6)
        frame, texts = grab('03_tab_fallback')
        state = classify(texts)
        log(f'  Tab 兜底 -> {state}')
    results['pearpal_close'] = state == 'world'

    # ---- 4. M 开地图 ----
    log('[4] M 开地图')
    inter.send_key('m')
    time.sleep(2.0)
    frame, texts = grab('04_map')
    state = classify(texts)
    log(f'  状态: {state}')
    log(f'  TEXT: {" | ".join(texts[:25])}')
    results['map'] = state == 'map'

    # 读三档进度
    if results['map']:
        import re
        joined = ' | '.join(texts)
        for pat, name in ((r'(\d+)/3\b', '星之魄'),
                          (r'(\d+)/30\b', '星光结晶'),
                          (r'(\d+)/100\b', '星光微尘')):
            m = re.search(pat, joined)
            log(f'  {name}: {m.group(0) if m else "未识别"}')

    # ---- 5. 关地图 ----
    log('[5] 关地图回大世界')
    inter.send_key('m')
    time.sleep(1.6)
    frame, texts = grab('05_after_map')
    state = classify(texts)
    log(f'  状态: {state}')
    if state != 'world':
        inter.send_key('tab')
        time.sleep(1.6)
        frame, texts = grab('05_tab_fallback')
        state = classify(texts)
        log(f'  Tab 兜底 -> {state}')
    results['map_close'] = state == 'world'

    # ---- 汇总 ----
    log('')
    log('=== 结果 ===')
    for k, v in results.items():
        log(f'  {k}: {"PASS" if v else "FAIL"}')

    runtime.quit()
    log('=== end ===')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
