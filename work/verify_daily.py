"""验证日常：以只读方式检查日常任务的识别链路是否成立。

做四件事，全部可逆、不消耗任何游戏资源：
  1. 确认能截到画面、窗口在前台
  2. OCR 大世界 HUD，验证 DailyTask.world_visible() 判据
  3. 打开美鸭梨菜单，验证菜单入口识别（Esc 打开 → 读文字 → Esc 关闭）
  4. 输出结论：哪些日常步骤当前可识别、哪些还不能

输出同时写 logs/verify/daily_verify.log，便于从非提权会话读取。
"""
import json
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


def main():
    sys.stdout = Tee(LOG)
    sys.stderr = sys.stdout

    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    folder = OUT / stamp
    folder.mkdir(parents=True, exist_ok=True)

    import ctypes
    log(f'=== daily verify {stamp} ===')
    log(f'elevated={bool(ctypes.windll.shell32.IsUserAnAdmin())}')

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
    log(f'hwnd={w.hwnd} exists={w.exists} visible={w.visible} size={w.width}x{w.height}')

    dm.do_refresh(True)
    time.sleep(0.3)
    dm.do_start()
    time.sleep(0.8)
    cap = dm.capture_method
    inter = dm.interaction
    log(f'capture={type(cap).__name__ if cap else None} interaction={type(inter).__name__ if inter else None}')
    assert cap is not None, '截屏后端未建立'

    def grab(tag):
        for _ in range(5):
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

    report = dict(stamp=stamp, steps={}, texts={})

    # --- 1. 大世界 ---
    log('[1] 大世界 HUD')
    world = grab('01_world')
    assert world is not None, '拿不到画面'
    items = ocr_text(world)
    text = ' | '.join(d['text'] for d in items)
    report['texts']['world'] = text
    log('    TEXT: ' + text[:400])

    world_keys = ['无限之心', 'CapsLock', '暂无追踪中的任务', '任务', '商城']
    hits = [k for k in world_keys if k in text]
    report['steps']['world'] = dict(hits=hits, ok=bool(hits))
    log(f'    hits={hits} ok={bool(hits)}')

    # 能量/泡泡读数（用于确认数值识别链路）
    import re
    energy = re.search(r'(\d+)\s*/\s*350', text)
    if energy:
        report['steps']['energy'] = dict(value=int(energy.group(1)), ok=True)
        log(f'    能量读数: {energy.group(1)}/350')

    # --- 2. Esc 打开美鸭梨 ---
    log('[2] Esc 打开菜单')
    inter.send_key('esc')
    time.sleep(1.6)
    menu = grab('02_menu')
    if menu is not None:
        mitems = ocr_text(menu)
        mtext = ' | '.join(d['text'] for d in mitems)
        report['texts']['menu'] = mtext
        log('    TEXT: ' + mtext[:400])
        menu_keys = ['每日灵感', '美鸭梨挖掘', '朝夕心愿']
        mhits = [k for k in menu_keys if k in mtext]
        report['steps']['menu'] = dict(hits=mhits, ok=bool(mhits))
        log(f'    hits={mhits} ok={bool(mhits)}')

    # --- 3. 关闭菜单，恢复 ---
    log('[3] Esc 关闭菜单')
    inter.send_key('esc')
    time.sleep(1.2)
    back = grab('03_back')
    if back is not None:
        bitems = ocr_text(back)
        btext = ' | '.join(d['text'] for d in bitems)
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
