"""星海总览的参考帧约定：一份实现，控制台与任务共用。

坐标约定（全项目唯一真源）：
  * 底图 `routes/_map-frame.png` 是实机星海地图总览（960×495，从 1920×1080 截图等比缩放后裁掉底部黑边）。
  * `routes/*.json` 里的 `waypoints` / `legs[].at` 是 **相对「星海」地名标签** 的 960×540 偏移，
    这与 `tasks/stardust_route.py` 的 `STATIONS` 完全同一约定，可以直接喂给 `Navigator`。
  * 控制台要把航点画到底图上时，用 `to_frame()` 换回绝对帧坐标。

`origin` 是「星海」标签在底图上的位置。它不是猜的：
把内置 STATIONS 的偏移与底图上量到的五个传送塔绝对坐标做最小二乘，解出 origin ≈ (537, 373)。
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ROUTES = ROOT / 'routes'
FRAME_FILE = '_map-frame.png'
FRAME_WIDTH = 960
FRAME_HEIGHT = 495
# 「星海」地名标签在底图上的中心；航点偏移加它就是底图绝对坐标
ORIGIN = (537.0, 373.0)
# 偏移坐标系按 960×540 设计（与 STATIONS 一致），用于把 960×495 底图的 y 归一化
OFFSET_FRAME = (960, 540)


def to_frame(point):
    """相对偏移 -> 底图绝对坐标。"""
    return (round(float(point[0]) + ORIGIN[0], 1),
            round(float(point[1]) + ORIGIN[1], 1))


def to_offset(point):
    """底图绝对坐标 -> 相对偏移。"""
    return (round(float(point[0]) - ORIGIN[0], 1),
            round(float(point[1]) - ORIGIN[1], 1))


def frame_path():
    return ROUTES / FRAME_FILE


def info():
    path = frame_path()
    return dict(width=FRAME_WIDTH, height=FRAME_HEIGHT, origin=list(ORIGIN),
                offset_frame=list(OFFSET_FRAME), file=FRAME_FILE,
                available=path.is_file(),
                url='/api/map/frame' if path.is_file() else None)


def load_stations():
    """锚点表：优先标定结果，缺失时回退内置近似值。"""
    path = ROUTES / '_stations.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data, dict) and data:
            return {k: [float(v[0]), float(v[1])] for k, v in data.items()
                    if isinstance(v, (list, tuple)) and len(v) >= 2}
    except Exception:
        pass
    from tasks.stardust_route import STATIONS
    return {k: [float(v[0]), float(v[1])] for k, v in STATIONS.items()}


def load_route(name):
    """读 routes/<name>.json；name 可带或不带 .json。"""
    path = Path(name)
    if not path.is_absolute():
        path = ROUTES / (path.name if path.suffix else f'{path.name}.json')
    if not path.is_file():
        raise FileNotFoundError(f'路线文件不存在: {path}')
    return path, json.loads(path.read_text(encoding='utf-8'))


def route_legs(route):
    """把 legs 补全为统一结构：at（偏移）、label、action、hint。"""
    out = []
    for leg in route.get('legs') or []:
        at = leg.get('at') or []
        if len(at) < 2:
            continue
        out.append(dict(at=[float(at[0]), float(at[1])],
                        label=leg.get('label') or '',
                        action=leg.get('action') or 'collect',
                        hint=leg.get('hint') or ''))
    return out


def station_for(route, stations=None):
    """路线的起始锚点：显式声明优先，否则取最近的锚点。"""
    stations = stations or load_stations()
    station = route.get('station')
    if station in stations:
        return station
    waypoints = route.get('waypoints') or []
    if not waypoints:
        return next(iter(stations))
    first = waypoints[0]
    return min(stations, key=lambda n: (stations[n][0] - first[0]) ** 2
               + (stations[n][1] - first[1]) ** 2)


def walkable_mask(frame=None):
    """底图上的可走区域掩膜（True = 不可走）。

    水面按色相 + 饱和度判定；UI 遮挡区按底图实际位置硬编码——
    底图已经裁掉了 540 版底栏，所以这里不再按比例遮底部。

    饱和度下限取 32 而不是 25（2026-12-05 实测）：
    底图上灰色岩石与浅沙滩的 S 只有 17–35、H 也可能落在 100–105，
    用 S>=25 会把岩石误判成水，导致 P2/P5 的合法路径被测试判成「穿水」。
    真实海水的 S 在 36–67，S>=32 能干净分开，不可走占比只从 41.3% 降到 41.0%。
    """
    import cv2
    import numpy as np

    if frame is None:
        frame = cv2.imread(str(frame_path()))
    if frame is None:
        return None
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    water = cv2.inRange(hsv, (100, 32, 35), (140, 255, 225))
    blocked = cv2.morphologyEx(water, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)) > 0
    # 星海面板（右上）、左上「地图」标题、左下模式按钮组、右下标记筛选
    blocked[0:132, 770:] = True
    blocked[0:22, 0:82] = True
    blocked[430:, 0:264] = True
    blocked[430:, 810:] = True
    return blocked
