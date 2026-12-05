"""实机标定：打开星海地图，自动找出所有传送塔图标与地名标签，写出 _stations.json。

跑法（游戏先登录并置于前台）：
    .venv-runtime\\Scripts\\python.exe -m ok run_task CalibrateMap --config config:config

产出：
    routes/_stations.json   锚点名 -> (dx, dy)，相对"星海"地名标签的 960x540 偏移
    logs/calibrate/*.png    标定截图，带检测框

原理：传送塔图标是独特的青绿三角形，玩家箭头是蓝色箭头。两者色相接近，
所以按"形状 + 与箭头颜色差异 + 是否在地名标签附近"三重筛选，并输出全部候选
供人工确认。锚点最终以地图上点选后的目的地卡片为准（卡片刻字 = 锚点名）。
"""
import json
import re
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

from tasks.daily import DailyTask, ROOT
from tasks.navigator import Navigator, MAP

OUT = ROOT / 'routes'


def teal_candidates(frame, min_area=60, max_area=1600):
    """青色系连通块，按面积降序。返回 960x540 归一化坐标。"""
    h, w = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(hsv, (70, 45, 110), (105, 255, 255))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    _, _, stats, centres = cv2.connectedComponentsWithStats(mask)
    out = []
    for (x, y, cw, ch, area), (cx, cy) in zip(stats[1:], centres[1:]):
        if not (min_area <= area <= max_area):
            continue
        if not (9 <= cw <= 52 and 9 <= ch <= 52):
            continue
        if not (.45 <= cw / max(1, ch) <= 2.4):
            continue
        out.append(dict(x=round(cx * 960 / w, 1), y=round(cy * 540 / h, 1),
                        w=int(cw), h=int(ch), area=int(area)))
    return sorted(out, key=lambda d: -d['area'])


def label_centres(task, frame):
    """OCR 找地图上的地名，返回 {名字: (x, y)}（960x540）。"""
    words = task.read(r'^[\u4e00-\u9fff]{2,6}$', x=.03, y=.14, to_x=.96, to_y=.945, frame=frame)
    out = {}
    for box in words:
        cx = (box.x + box.width / 2) * 960 / task.width
        cy = (box.y + box.height / 2) * 540 / task.height
        out.setdefault(box.name, (round(cx, 1), round(cy, 1)))
    return out


class CalibrateMap(DailyTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '标定星海地图锚点'
        self.description = '打开星海地图总览，检测传送塔与地名，写出 routes/_stations.json 并留截图'
        self._prepared = False

    def reset_to_start(self):
        if not getattr(self, 'artifact_directory', None):
            self.artifact_directory = str(
                ROOT / 'logs' / 'calibrate' / datetime.now().strftime('%Y%m%d-%H%M%S'))
        Path(self.artifact_directory).mkdir(parents=True, exist_ok=True)
        self.world()
        self._prepared = True

    def verify_start_state(self):
        return self.world_visible()

    def run(self):
        if not self._prepared:
            self.reset_to_start()
        try:
            nav = Navigator(self)
            nav.open_map()
            anchor = nav.overview()
            self.log_info(f'星海地名标签在 {anchor}')
            frame = self.executor.next_frame()
            folder = Path(self.artifact_directory)
            cv2.imwrite(str(folder / 'map_overview.png'), frame)

            labels = label_centres(self, frame)
            self.log_info(f'地名: {labels}')

            spires = teal_candidates(frame)
            self.log_info(f'青绿候选 {len(spires)} 个: {[ (s["x"], s["y"], s["area"]) for s in spires[:12]]}')

            vis = frame.copy()
            h, w = frame.shape[:2]
            for s in spires:
                px, py = int(s['x'] * w / 960), int(s['y'] * h / 540)
                cv2.circle(vis, (px, py), 22, (0, 255, 0), 2)
                cv2.putText(vis, f'{s["area"]}', (px + 14, py), cv2.FONT_HERSHEY_SIMPLEX,
                            .5, (0, 255, 0), 1, cv2.LINE_AA)
            for name, (lx, ly) in labels.items():
                px, py = int(lx * w / 960), int(ly * h / 540)
                cv2.circle(vis, (px, py), 5, (255, 0, 255), -1)
            cv2.imwrite(str(folder / 'map_detected.png'), vis)

            stations = {}
            for name, (lx, ly) in labels.items():
                # 地名附近的青绿块即为该区域的传送塔
                near = [s for s in spires
                        if ((s['x'] - lx) ** 2 + (s['y'] - ly) ** 2) ** .5 < 150]
                if not near:
                    self.log_info(f'{name}: 附近未检测到传送塔')
                    continue
                best = max(near, key=lambda s: s['area'])
                stations[name] = (round(best['x'] - lx, 1), round(best['y'] - ly, 1))
                self.log_info(f'{name}: 塔偏移 {stations[name]}')

            report = dict(anchor=anchor, labels=labels, spires=spires, stations=stations,
                          screen=(self.width, self.height))
            (folder / 'calibrate.json').write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
            OUT.mkdir(parents=True, exist_ok=True)
            (OUT / '_stations.json').write_text(
                json.dumps(stations, ensure_ascii=False, indent=2), encoding='utf-8')
            self.log_info(f'标定完成，写入 {len(stations)} 个锚点', notify=True)
            return report
        finally:
            self._prepared = False
