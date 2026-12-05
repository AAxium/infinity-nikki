"""实机验证按键映射：Esc 到底能不能开美鸭梨菜单。

背景：2026-12-03 曾把菜单键从 Esc 改成 CapsLock，导致 open_pearpal 连按 8 次
都停在大世界。2026-12-04 从 HUD 截图的键位标签本身确认：
    * 左上角美鸭梨吉祥物图标下方标签是 `ESC`
    * 右侧 `<<` 折叠箭头下方标签才是 `CapsLock`
本脚本在实机上把这件事一次钉死：逐个按 esc / capslock，记录 OCR 文字变化。

必须先有游戏在前台，且通过提权计划任务跑（否则 Pynput 静默失败）：
    & $py work\\run_job.py work\\verify_keys_live.py --timeout 300 --tail 80

只读探针：不 MoveWindow，不 ShowWindow，只 SetForegroundWindow。
"""
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OUT = ROOT / 'logs' / 'verify' / 'keyslive'
OUT.mkdir(parents=True, exist_ok=True)
LOG = ROOT / 'logs' / 'verify' / 'keyslive.log'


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
        log('ABORT: 没找到游戏窗口（UnrealWindow + 标题含「暖暖」）')
        return 2
    hwnd = hits[0][0]

    # 只置前，绝不 MoveWindow / ShowWindow
    if win32gui.IsIconic(hwnd):
        log('ABORT: 游戏窗口最小化了，请手动还原后再跑（不替你 ShowWindow）')
        return 2
    for _ in range(3):
        if win32gui.GetForegroundWindow() == hwnd:
            break
        try:
            win32gui.BringWindowToTop(hwnd)
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass
        time.sleep(0.4)
    fg = win32gui.GetForegroundWindow() == hwnd
    log(f'hwnd={hwnd} foreground={fg} rect={win32gui.GetWindowRect(hwnd)}')
    if not fg:
        log('警告: 拿不到前台，Pynput 可能静默失败')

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

    ad = DeviceUI(dm, runtime.task_executor.ocr_lib())
    ui = DailyUI(ad)

    log(f'capture={type(dm.capture_method).__name__} '
        f'interaction={type(dm.interaction).__name__} '
        f'size={ad.width}x{ad.height}')

    frame = ad.frame()
    if frame is None:
        log('ABORT: 拿不到画面（ForegroundBitBlt 要求游戏真前台且不被遮挡）')
        runtime.quit()
        return 2

    def snap(tag):
        f = ad.frame()
        if f is not None:
            cv2.imwrite(str(OUT / f'{tag}.png'), f)
        return f

    def describe(tag):
        f = snap(tag)
        if f is None:
            return 'NOFRAME', []
        texts = ui.texts(f)
        st = ui.state(f)
        return st, texts

    # 先回大世界
    log('--- 先回大世界 ---')
    ui.to_world()
    st0, t0 = describe('00_world')
    log(f'  state={st0}')
    log(f'  TEXT: {" | ".join(t0[:20])}')
    if st0 != 'world':
        log(f'警告: 起点不是大世界（{st0}），结果仅供参考')

    results = {}

    def probe(key, tag):
        """按一次 key，看状态变成什么，再用 esc 退回大世界。"""
        log(f'--- 按 {key} ---')
        before = ui.state()
        ui.key(key, wait=2.2)
        after, texts = describe(tag)
        log(f'  {before} -> {after}')
        log(f'  TEXT: {" | ".join(texts[:22])}')
        changed = after != before
        log(f'  状态变化: {changed}')
        # 退回大世界（esc 逐层）
        for _ in range(3):
            if ui.state() == 'world':
                break
            ui.key('esc', wait=1.6)
        log(f'  退回后: {ui.state()}')
        results[key] = dict(before=before, after=after, changed=changed,
                            opened=after in ('pearpal', 'dig'))
        return results[key]

    probe('esc', '01_esc')
    probe('capslock', '02_capslock')

    # 结论
    log('')
    log('=== 结论 ===')
    esc_ok = results.get('esc', {}).get('opened')
    caps_ok = results.get('capslock', {}).get('opened')
    log(f'  Esc      开美鸭梨: {esc_ok}')
    log(f'  CapsLock 开美鸭梨: {caps_ok}')
    if esc_ok and not caps_ok:
        log('  判定: 菜单键是 Esc，与 daily_ui.py 当前实现一致 ✅')
        verdict = 0
    elif caps_ok and not esc_ok:
        log('  判定: 菜单键是 CapsLock —— 与截图键位标签冲突，需要重新确认 ❌')
        verdict = 1
    elif esc_ok and caps_ok:
        log('  判定: 两个键都能开，说明菜单键不唯一')
        verdict = 0
    else:
        log('  判定: 两个都打不开。看 TEXT 是否真的变了，'
            '再查是不是有对话/任务状态吃掉按键 ❌')
        verdict = 1

    runtime.quit()
    log('=== end ===')
    return verdict


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
