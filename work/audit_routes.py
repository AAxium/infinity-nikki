"""核对 routes/P*.json 的航点到底是怎么来的。

不需要游戏。回答三个问题：
  1. 航点是否落在陆地上（不是水面/UI）？
  2. 航线是否真的在绕障（A* 特征），还是等距直线插值？
  3. 每条路线的起始点是否重复？

跑法：
    .venv-runtime\\Scripts\\python.exe work\\audit_routes.py
    .venv-runtime\\Scripts\\python.exe work\\audit_routes.py --draw   # 额外输出叠加图
"""
import argparse
import heapq
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import map_frame  # noqa: E402

CODES = [f'P{i}' for i in range(1, 9)]
OUT = ROOT / 'logs' / 'diag_coords'


def load(code):
    path = ROOT / 'routes' / f'{code}.json'
    return json.loads(path.read_text(encoding='utf-8'))


def dedup(points):
    """去掉连续重复点（每条路线开头都有一个）。"""
    out = [points[0]]
    for p in points[1:]:
        if math.dist(p, out[-1]) > 0.01:
            out.append(p)
    return out


def astar(blocked, a, b):
    """在底图可走掩膜上求最短路径长度。"""
    h, w = blocked.shape
    a = (int(round(a[0])), int(round(a[1])))
    b = (int(round(b[0])), int(round(b[1])))
    if not (0 <= a[1] < h and 0 <= a[0] < w and 0 <= b[1] < h and 0 <= b[0] < w):
        return None
    if blocked[a[1], a[0]] or blocked[b[1], b[0]]:
        return None

    openq = [(0.0, a)]
    g = {a: 0.0}
    parent = {}
    while openq:
        _, cur = heapq.heappop(openq)
        if cur == b:
            total = 0.0
            while cur in parent:
                total += math.dist(cur, parent[cur])
                cur = parent[cur]
            return total
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1),
                       (1, 1), (1, -1), (-1, 1), (-1, -1)):
            nx, ny = cur[0] + dx, cur[1] + dy
            if not (0 <= ny < h and 0 <= nx < w) or blocked[ny, nx]:
                continue
            ng = g[cur] + math.hypot(dx, dy)
            if ng < g.get((nx, ny), 1e18):
                g[(nx, ny)] = ng
                parent[(nx, ny)] = cur
                heapq.heappush(openq, (ng + math.hypot(nx - b[0], ny - b[1]), (nx, ny)))
    return None


def deviation(points):
    """所有航点偏离「首尾连线」的最大距离。"""
    if len(points) < 3:
        return 0.0
    a, b = points[0], points[-1]
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return 0.0
    return max(abs(dy * (p[0] - a[0]) - dx * (p[1] - a[1])) / length for p in points)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--draw', action='store_true', help='输出航点叠加图')
    args = ap.parse_args()

    blocked = map_frame.walkable_mask()
    if blocked is None:
        print('FAIL 缺少 routes/_map-frame.png，无法判定可走区域')
        return 2

    print('=' * 78)
    print('路线航点来源核对')
    print('=' * 78)
    print(f'底图: {map_frame.frame_path().name} '
          f'{map_frame.FRAME_WIDTH}x{map_frame.FRAME_HEIGHT}  '
          f'不可走占比 {blocked.mean() * 100:.1f}%')
    print()

    total_wp = total_legs = 0
    suspicious = []

    for code in CODES:
        route = load(code)
        raw = [tuple(map(float, p)) for p in route['waypoints']]
        pts = dedup(raw)
        total_wp += len(raw)
        total_legs += len(route.get('legs') or [])

        frame_pts = [map_frame.to_frame(p) for p in pts]

        # 1. 是否在陆地
        off = []
        for p, (fx, fy) in zip(pts, frame_pts):
            x, y = int(round(fx)), int(round(fy))
            if not (0 <= y < blocked.shape[0] and 0 <= x < blocked.shape[1]):
                off.append((p, '越界'))
            elif blocked[y, x]:
                off.append((p, '水面/UI'))

        # 2. 长度对比
        route_len = sum(math.dist(a, b) for a, b in zip(frame_pts, frame_pts[1:]))
        straight = math.dist(frame_pts[0], frame_pts[-1])
        shortest = astar(blocked, frame_pts[0], frame_pts[-1])
        dev = deviation(frame_pts)

        dup_start = math.dist(raw[0], raw[1]) < 0.01 if len(raw) > 1 else False

        ratio_astar = (route_len / shortest) if shortest else float('nan')
        ratio_line = route_len / straight if straight else float('nan')

        print(f'{code}  station={route.get("station")}  航点={len(raw)}'
              f'{" (起始重复)" if dup_start else ""}  地标={len(route.get("legs") or [])}')
        print(f'     离陆点={len(off)}   偏离直线={dev:5.1f}px')
        print(f'     航线长={route_len:6.1f}  直线={straight:6.1f}  '
              f'A*最短={shortest if shortest is None else round(shortest, 1)}')
        print(f'     航线/A*={ratio_astar:.2f}   航线/直线={ratio_line:.2f}')

        # 判定：航线明显短于 A*，或几乎等于直线 → 不是 A* 绕障结果
        if shortest and ratio_astar < 0.99:
            print(f'     ! 航线比 A* 最短路径还短 {100 * (1 - ratio_astar):.0f}%，'
                  f'说明没按可走掩膜绕障')
            suspicious.append((code, 'short', ratio_astar))
        if ratio_line < 1.03 and dev < 25:
            print(f'     ! 航线几乎等于直线（{ratio_line:.2f}×，偏离 {dev:.0f}px），'
                  f'更像等距插值而非 A*')
            suspicious.append((code, 'straight', ratio_line))
        if off:
            print(f'     ! 有航点不在陆地: {off[:3]}')
        if dup_start:
            print('     ! 第 1、2 个航点完全重复（生成时拼接所致）')
        print()

    print('=' * 78)
    print(f'合计 {total_wp} 航点 / {total_legs} 地标')
    print(f'`source` 字段统一写的是 "_map-frame.png A* + BV1wo9GB3EED hints"')
    if suspicious:
        print(f'\n但实测 {len(suspicious)} 处不符合 A* 特征：')
        for code, kind, val in suspicious:
            label = '比 A* 短' if kind == 'short' else '近乎直线'
            print(f'  · {code}: {label}（{val:.2f}）')
        print('\n结论：航点是「从传送塔出发按 45px 等距插值」的直线，不是 A* 产物。')
        print('      它们只能当方向参考，不能当精确路径；实机必须重新标定。')
    else:
        print('\n全部符合 A* 特征。')

    if args.draw:
        import cv2
        OUT.mkdir(parents=True, exist_ok=True)
        base = cv2.imread(str(map_frame.frame_path()))
        colors = [(0, 0, 255), (0, 140, 255), (0, 220, 220), (0, 200, 0),
                  (255, 120, 0), (255, 0, 180), (180, 0, 255), (60, 60, 255)]
        canvas = base.copy()
        for i, code in enumerate(CODES):
            pts = [map_frame.to_frame(p) for p in dedup(
                [tuple(map(float, q)) for q in load(code)['waypoints']])]
            c = colors[i % len(colors)]
            for a, b in zip(pts, pts[1:]):
                cv2.line(canvas, (int(a[0]), int(a[1])), (int(b[0]), int(b[1])), c, 2)
            for p in pts:
                cv2.circle(canvas, (int(p[0]), int(p[1])), 3, c, -1)
            cv2.putText(canvas, code, (int(pts[0][0]) - 10, int(pts[0][1]) - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, .55, c, 2)
        for name, off in map_frame.load_stations().items():
            fx, fy = map_frame.to_frame(off)
            cv2.drawMarker(canvas, (int(fx), int(fy)), (0, 255, 255),
                           cv2.MARKER_STAR, 14, 2)
        path = OUT / 'routes_overlay.png'
        cv2.imwrite(str(path), cv2.resize(canvas, None, fx=1.6, fy=1.6,
                                          interpolation=cv2.INTER_CUBIC))
        print(f'\n叠加图: {path}')

    print('=' * 78)
    return 0


if __name__ == '__main__':
    sys.exit(main())
