"""Plan a walking route on the visible Star Sea overview, in 960×540 map pixels."""
import heapq
import math

import cv2
import numpy as np


def terrain(frame):
    view = cv2.resize(frame, (960, 540), interpolation=cv2.INTER_AREA)
    small = cv2.resize(view, (480, 270), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    # The overview uses cool blue-violet for open water and warm pink for land.
    water = cv2.inRange(hsv, (100, 25, 35), (130, 255, 225))
    blocked = cv2.morphologyEx(water, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)) > 0
    blocked[:13] = blocked[247:] = True
    blocked[:85, 389:] = blocked[225:, :67] = True
    blocked[:, :8] = blocked[:, 471:] = True
    road = cv2.inRange(hsv, (6, 9, 168), (35, 78, 249)) > 0
    costs = np.where(road, 1., 1.65)
    costs[blocked] = np.inf
    return costs


def walk_grid(costs, start, goal):
    height, width = costs.shape
    def inside(p):
        x, y = p
        return 0 <= x < width and 0 <= y < height and math.isfinite(costs[y, x])

    if not inside(start) or not inside(goal):
        raise ValueError('路线端点被水面或界面遮挡')
    queue = [(math.dist(start, goal), 0., start)]
    previous, best = {}, {start: 0.}
    while queue:
        _, dist, curr = heapq.heappop(queue)
        if dist != best[curr]:
            continue
        if curr == goal:
            path = [goal]
            while path[-1] != start:
                path.append(previous[path[-1]])
            return path[::-1]
        x, y = curr
        for dx, dy in ((-1,0),(1,0),(0,1),(0,-1),(-1,-1),(1,-1),(-1,1),(1,1)):
            nxt = x+dx, y+dy
            if not inside(nxt) or not inside((x+dx,y)) or not inside((x,y+dy)):
                continue
            new = dist + math.hypot(dx,dy)*costs[nxt[1], nxt[0]]
            if new < best.get(nxt, math.inf):
                previous[nxt], best[nxt] = curr, new
                heapq.heappush(queue, (new + math.dist(nxt,goal), new, nxt))
    raise ValueError('当前地图画面未显示连接标记的陆路')


def clear_segment(costs, a, b):
    x, y = a
    n = 2*max(abs(b[0]-x), abs(b[1]-y), 1)
    for t in range(1, n+1):
        nx, ny = round(a[0]+(b[0]-a[0])*t/n), round(a[1]+(b[1]-a[1])*t/n)
        if not np.isfinite([costs[ny,nx], costs[y,nx], costs[ny,x]]).all():
            return False
        x, y = nx, ny
    return True


def image_route(frame, anchor, spire, targets, guide=()):
    if not targets:
        raise ValueError('缺少摇铃标记')
    stops = [(spire, '传送点'), *guide]
    for target in targets:
        point = (target, '摇铃标记')
        if not guide:
            stops.append(point)
            continue
        # Insert the current bell targets into the matching guide's terrain bends.
        def extra(i):
            a = stops[i-1][0]
            if i == len(stops):
                return math.dist(a, target)
            b = stops[i][0]
            return math.dist(a,target) + math.dist(target,b) - math.dist(a,b)
        stops.insert(min(range(1,len(stops)+1), key=extra), point)
    costs = terrain(frame)
    def cell(p):
        return tuple(round((a+b)/2) for a,b in zip(anchor, p))
    route = []
    for (a, _), (b, label) in zip(stops, stops[1:]):
        cells = walk_grid(costs, cell(a), cell(b))
        i = 0
        while i < len(cells)-1:
            j = min(i+9, len(cells)-1)
            while j > i+1 and not clear_segment(costs, cells[i], cells[j]):
                j -= 1
            x, y = cells[j]
            route.append(((round(2*x-anchor[0],1), round(2*y-anchor[1],1)),
                          label if j == len(cells)-1 else '地图陆路'))
            i = j
    if not route:
        raise ValueError('摇铃标记与起点重合')
    return route


def draw_route(frame, anchor, spire, path, targets, track=()):
    image = cv2.resize(frame, (960,540), interpolation=cv2.INTER_AREA).copy()
    def pixel(p):
        return tuple(round(v+a) for v,a in zip(p,anchor))
    planned = np.array([pixel(spire)] + [pixel(p) for p,_ in path], np.int32)
    cv2.polylines(image, [planned], False, (50,215,245), 2, cv2.LINE_AA)
    for point in targets:
        cv2.circle(image, pixel(point), 7, (220,90,250), 2, cv2.LINE_AA)
    for mark in track:
        cv2.circle(image, pixel(mark['position']), 4 if mark['gain'] else 2,
                   (60,235,90) if mark['gain'] else (255,195,65), -1)
    return image
