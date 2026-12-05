"""实机截屏 + OCR 观测：绕开 run_task 框架，直接用 DeviceManager。

这是最可靠的一条路：先建 OK 运行时 → 拿到 capture_method → get_frame() → OCR。
所有输出写文件，不依赖 stdout 缓冲。
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
from ok import OK  # noqa: E402
from config import config  # noqa: E402

OUT = ROOT / 'logs' / 'observe'
OUT.mkdir(parents=True, exist_ok=True)
REPORT = OUT / 'screen.json'


def log(msg):
    print(msg, flush=True)


def main():
    settings = dict(config)
    settings['gui'] = None
    settings['use_gui'] = False
    settings['mcp'] = dict(settings.get('mcp') or {})
    settings['mcp']['enabled'] = False

    log('building runtime...')
    runtime = OK(settings)
    dm = runtime.device_manager
    w = dm.hwnd_window
    log(f'hwnd={w.hwnd} visible={w.visible} size={w.width}x{w.height}')
    assert w.hwnd > 0, '没找到游戏窗口，请确认游戏已启动并置于前台'

    log('starting capture...')
    dm.do_start()
    time.sleep(0.8)
    cap = dm.capture_method
    assert cap is not None, '截屏后端未建立'

    frame = None
    for i in range(6):
        frame = cap.get_frame()
        if frame is not None:
            break
        time.sleep(0.4)
    assert frame is not None, '拿不到画面'
    h, wid = frame.shape[:2]
    cv2.imwrite(str(OUT / 'screen.png'), frame)
    log(f'frame {wid}x{h}')

    log('running OCR...')
    t0 = time.time()
    words = runtime.task_executor.ocr_lib().ocr(frame)
    log(f'ocr done in {time.time() - t0:.1f}s, {len(words)} boxes')

    # onnxocr 返回 [(box, (text, score)), ...]
    items = []
    for entry in words:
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

    lines = ' | '.join(d['text'] for d in items)
    log('TEXT: ' + lines)

    keys = {
        '大世界HUD': ['无限之心', 'CapsLock', '暂无追踪中的任务', 'ESC'],
        '地图': ['地图切换', '标记点筛选', '选择标记点', '创建标记点'],
        '星海面板': ['星海拾光', '星光小铺'],
        '美鸭梨': ['美鸭梨挖掘', '每日灵感'],
        '对话': ['跳过', '继续'],
    }
    hits = {}
    for name, probes in keys.items():
        found = [p for p in probes if p in lines]
        if found:
            hits[name] = found

    report = dict(screen=f'{wid}x{h}', box_count=len(items),
                  hits=hits, items=items, text=lines)
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    log('HITS: ' + json.dumps(hits, ensure_ascii=False))
    log(f'written {REPORT}')

    runtime.quit()


if __name__ == '__main__':
    main()
