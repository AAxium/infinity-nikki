"""用鼠标点击操作美鸭梨菜单，验证能否进出。

实测：CapsLock 打开菜单后，键盘无法关闭（Tab/Esc/M 都无效），
说明这是需要点击关闭的模态界面。本脚本用点击测试。
"""
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'verify' / 'click'
OUT.mkdir(parents=True, exist_ok=True)
LOG = ROOT / 'logs' / 'verify' / 'click.log'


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


def classify(texts):
    joined = ' '.join(texts)
    if any(k in joined for k in ('地图', '标记点筛选', '创建标记点')):
        return 'map'
    if any(k in joined for k in ('美鸭梨', '美鸭梨挖掘', '搭配师课题')):
        return 'pearpal'
    if any(k in joined for k in ('CapsLock', '心誓', '失控的变奏曲')):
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

    def tap(rx, ry, wait=1.5):
        """相对坐标点击（0-1）。"""
        w = cap.width
        h = cap.height
        inter.click(int(rx * w), int(ry * h))
        time.sleep(wait)

    # 当前状态
    frame, texts = grab('00_state')
    state = classify(texts)
    log(f'当前状态: {state}')

    # 如果在菜单里，尝试各种关闭方式
    if state == 'pearpal':
        log('[1] 尝试点击右上角关闭')
        for rx, ry, label in ((0.965, 0.075, '右上角'),
                              (0.035, 0.075, '左上角'),
                              (0.5, 0.5, '中心空白')):
            log(f'  点击 {label} ({rx},{ry})')
            tap(rx, ry, 1.6)
            frame, texts = grab(f'01_{label}')
            state = classify(texts)
            log(f'    -> {state}')
            if state != 'pearpal':
                break

    if state == 'pearpal':
        log('[2] 仍卡在菜单，尝试点「美鸭梨挖掘」入口')
        # 实测坐标 (856,550) 宽148 高40，中心约 (930, 570) / 1920x1080
        tap(930 / 1920, 570 / 1080, 2.5)
        frame, texts = grab('02_dig')
        state = classify(texts)
        log(f'  -> {state}')
        log(f'  TEXT: {" | ".join(texts[:20])}')

    if state == 'pearpal':
        log('[3] 尝试点菜单外区域（右侧边缘）')
        tap(0.98, 0.5, 1.6)
        frame, texts = grab('03_right')
        state = classify(texts)
        log(f'  -> {state}')

    log(f'\n最终状态: {state}')

    runtime.quit()
    log('=== end ===')


if __name__ == '__main__':
    try:
        main()
    except Exception:
        traceback.print_exc()
