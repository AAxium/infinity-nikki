"""只读标定：打开星海地图总览，检测地名与传送塔，写 routes/_stations.json。

安全约束：不移动窗口、不改变窗口状态，只发游戏内按键（M 开地图、Esc 关）。
所有动作都可逆，且带前后截图。
"""
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from ok import OK  # noqa: E402
from config import config  # noqa: E402

OUT = ROOT / 'logs' / 'calibrate'
OUT.mkdir(parents=True, exist_ok=True)
ROUTES = ROOT / 'routes'


def save(folder, name, frame):
    p = folder / name
    cv2.imwrite(str(p), frame)
    return p


def teal_candidates(frame, min_area=60, max_area=1800):
    """传送塔图标：青绿/青色系连通块。返回 960x540 归一化坐标。"""
    h, w = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (70, 40, 100), (105, 255, 255))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    _, _, stats, centres = cv2.connectedComponentsWithStats(mask)
    out = []
    for (x, y, cw, ch, area), (cx, cy) in zip(stats[1:], centres[1:]):
        if not (min_area <= area <= max_area):
            continue
        if not (9 <= cw <= 60 and 9 <= ch <= 60):
            continue
        if not (.4 <= cw / max(1, ch) <= 2.6):
            continue
        out.append(dict(x=round(cx * 960 / w, 1), y=round(cy * 540 / h, 1),
                        px=int(cx), py=int(cy), w=int(cw), h=int(ch), area=int(area)))
    return sorted(out, key=lambda d: -d['area'])


def label_boxes(items, w, h):
    """从 OCR 结果里挑 2~6 个汉字的短词，视作地名。"""
    out = {}
    for it in items:
        text = it['text'].strip()
        if not (2 <= len(text) <= 6):
            continue
        if not all('\u4e00' <= c <= '\u9fff' for c in text):
            continue
        cx = (it['x'] + it['w'] / 2) * 960 / w
        cy = (it['y'] + it['h'] / 2) * 540 / h
        out.setdefault(text, (round(cx, 1), round(cy, 1)))
    return out


def main():
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    folder = OUT / stamp
    folder.mkdir(parents=True, exist_ok=True)

    settings = dict(config)
    settings['gui'] = None
    settings['use_gui'] = False
    settings['mcp'] = dict(settings.get('mcp') or {})
    settings['mcp']['enabled'] = False

    runtime = OK(settings)
    dm = runtime.device_manager
    dm.do_refresh(True)
    dm.do_start()
    time.sleep(0.6)
    cap = dm.capture_method
    assert cap is not None, '截屏后端未建立'

    def grab(tag):
        f = cap.get_frame()
        assert f is not None, f'{tag}: 拿不到画面'
        save(folder, f'{tag}.png', f)
        return f

    report = dict(started=stamp, screens=[], stations={}, labels={}, candidates=[])

    # 1) 当前界面
    before = grab('00_before')
    report['screens'].append('00_before')

    # 2) 按 M 开地图
    print('[1] press M', flush=True)
    dm.interaction.send_key('m')
    time.sleep(1.6)
    map_frame = grab('01_map')

    # 3) 缩到最小（滚轮向下），拿总览
    print('[2] zoom out', flush=True)
    for _ in range(6):
        dm.interaction.scroll(int(map_frame.shape[1] * 0.5), int(map_frame.shape[0] * 0.5), -3)
        time.sleep(0.35)
    time.sleep(0.8)
    overview = grab('02_overview')

    # 4) OCR 找地名
    print('[3] ocr', flush=True)
    raw = runtime.task_executor.ocr_lib().ocr(overview)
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
    h, w = overview.shape[:2]
    labels = label_boxes(items, w, h)
    report['labels'] = labels
    print('[3.a] labels: ' + json.dumps(labels, ensure_ascii=False), flush=True)

    # 5) 传送塔候选
    cands = teal_candidates(overview)
    report['candidates'] = cands
    print(f'[3.b] teal candidates: {len(cands)}', flush=True)
    for c in cands[:12]:
        print(f'      ({c["x"]},{c["y"]}) area={c["area"]} {c["w"]}x{c["h"]}', flush=True)

    # 6) 匹配：地名附近 160 内的最大青绿块
    stations = {}
    for name, (lx, ly) in labels.items():
        near = [c for c in cands if ((c['x'] - lx) ** 2 + (c['y'] - ly) ** 2) ** .5 < 160]
        if near:
            best = max(near, key=lambda c: c['area'])
            stations[name] = (round(best['x'] - lx, 1), round(best['y'] - ly, 1))
    report['stations'] = stations
    print('[3.c] stations: ' + json.dumps(stations, ensure_ascii=False), flush=True)

    # 7) 可视化
    vis = overview.copy()
    for c in cands:
        cv2.circle(vis, (c['px'], c['py']), 26, (0, 255, 0), 2)
        cv2.putText(vis, str(c['area']), (c['px'] + 16, c['py']),
                    cv2.FONT_HERSHEY_SIMPLEX, .6, (0, 255, 0), 2, cv2.LINE_AA)
    for name, (lx, ly) in labels.items():
        px, py = int(lx * w / 960), int(ly * h / 540)
        cv2.circle(vis, (px, py), 6, (255, 0, 255), -1)
        cv2.putText(vis, name, (px - 40, py - 14),
                    cv2.FONT_HERSHEY_SIMPLEX, .8, (255, 0, 255), 2, cv2.LINE_AA)
    save(folder, '03_detected.png', vis)

    # 8) 关地图，复原
    print('[4] close map', flush=True)
    dm.interaction.send_key('esc')
    time.sleep(1.2)
    grab('04_after')

    (folder / 'report.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    if stations:
        ROUTES.mkdir(parents=True, exist_ok=True)
        (ROUTES / '_stations.json').write_text(
            json.dumps(stations, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'[5] wrote {len(stations)} stations to routes/_stations.json', flush=True)
    else:
        print('[5] no stations matched, routes/_stations.json unchanged', flush=True)
    print(f'done -> {folder}', flush=True)
    runtime.quit()


if __name__ == '__main__':
    main()
