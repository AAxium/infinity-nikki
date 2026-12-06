"""Follow visible shards and Starbell guidance, with progress verified on the Star Sea map."""
import json
import math
from datetime import datetime
from pathlib import Path

import cv2

from tasks.stardust import Task as CollectionMap, dismiss_pickups, read_collection
from tasks.daily import ROOT
from tasks.camera_motion import estimate_camera_motion
from tasks.dust_path import draw_route, image_route
from tasks.dust_vision import (
    detect_ground_targets,
    estimate_player_feet,
    ground_candidates,
    map_stars,
    minimap_heading,
    movement_direction,
)


# Offsets in the 960 x 540 map overview, relative to the 星海 map label.
# The destination card is verified before every teleport.
STATIONS = {'海滩': (225, 104), '主岛': (145, 2), '晶簇之谷': (-151, -208),
            '繁星之滨': (62, -181), '无界枢纽': (-283, 24)}
MAP = dict(x=0, y=0, to_x=.2, to_y=.10)
CARD = dict(x=.08, y=.71, to_x=.49, to_y=.80)

# BV1wo9GB3EED P3. Registered the author's north-up minimap against the
# account's overview. These bends leave the straight line between the three souls.
SHORE_STRAIGHT = (
    ((35,-160), '贝壳灯台阶'), ((13,-132), '路边岩壁'), ((11,-128), '岩台'),
    ((-7,-143), '坡上结晶'), ((4,-156), '折回岩脊'), ((-5,-132), '小径'),
    ((-22,-144), '紫晶岩'), ((-14,-131), '返回小径'), ((-37,-116), '纸鹤台阶'),
    ((-60,-114), '台阶外侧'), ((-67,-112), '临海岩壁'), ((-61,-106), '海边下层'),
)


def player_arrow(frame):
    height, width = frame.shape[:2]
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    cyan = cv2.inRange(hsv, (78, 30, 202), (102, 140, 255))
    _, _, shapes, centres = cv2.connectedComponentsWithStats(cyan)
    scale = width * height / (1920 * 1080)
    arrows = [(x * 960 / width, y * 540 / height)
              for (_, _, w, h, area), (x, y) in zip(shapes[1:], centres[1:])
              if 185 * scale < area < 395 * scale and .55 < w / h < 1.85
              and .17 * width < x < .83 * width and .18 * height < y < .82 * height]
    assert len(arrows) == 1, f'角色箭头候选数 {len(arrows)}'
    return arrows[0]


def map_overview(task):
    task.await_text('^地图$', timeout=12, **MAP)
    task.require('^星海$', **CollectionMap.header)
    for _ in range(10):
        label = task.read('^星海$', x=.03, y=.14, to_x=.96, to_y=.945)
        if len(label) == 1:
            break
        task.tap(.033, .962, wait=.15)
    # Finish at the calibrated overview scale, even when the label is already visible.
    for _ in range(3):
        task.tap(.033, .962, wait=.2)
    return map_anchor(task)


def map_anchor(task, frame=None):
    if frame is None:
        frame = task.executor.next_frame()
    labels = task.read('^星海$', x=.03, y=.14, to_x=.96, to_y=.945, frame=frame)
    if len(labels) != 1:
        labels = [box for box in task.read('^星海$', frame=frame)
                  if .14*task.height < box.y < .945*task.height]
    if len(labels) != 1:
        dismiss_pickups(task)
        labels = [box for box in task.read('^星海$') if .14*task.height < box.y < .945*task.height]
    assert len(labels) == 1, '地图总览地名缺失或不唯一'
    box = labels[0]
    return ((box.x + box.width / 2) * 960 / task.width,
            (box.y + box.height / 2) * 540 / task.height)


def map_position(task):
    for _ in range(4):
        frame = task.executor.next_frame()
        try:
            x, y = player_arrow(frame)
            ax, ay = map_anchor(task, frame)
            return float(x-ax), float(y-ay)
        except AssertionError:
            dismiss_pickups(task)
            task.sleep(.5)
    task.evidence('unreadable-position')
    raise RuntimeError('地图未显示可定位的角色箭头或星海地名')


def select_station(task, name, offset):
    for _ in range(4):
        ax, ay = map_overview(task)
        x, y = ax + offset[0], ay + offset[1]
        if 30 < x < 920 and 32 < y < 490 and not (x > 770 and y < 170):
            task.tap(x / 960, y / 540, wait=.75)
            task.require(name, **CARD)
            return
        dx = max(-.22, min(.22, (480 - x) / 960))
        dy = max(-.22, min(.22, (270 - y) / 540))
        with task.mouse():
            task.swipe_relative(.49, .49, .49 + dx, .49 + dy, duration=.7)
        task.sleep(.7)
    raise AssertionError(f'{name}超出当前地图视野')



def branch_route(stars):
    """Order today's observed markers from the closest verified teleport spire."""
    if not 1 <= len(stars) <= 3:
        raise ValueError(f'地图上辨认出 {len(stars)} 个星之魄指引，无法确定路线')
    station = min(STATIONS, key=lambda name: min(math.dist(STATIONS[name], p) for p in stars))
    current = STATIONS[station]
    ordered, remaining = [], list(stars)
    while remaining:
        current = min(remaining, key=lambda p: math.dist(current, p))
        remaining.remove(current)
        ordered.append(current)
    branch = station
    if station == '繁星之滨' and len(stars) == 3:
        a, b, c = sorted(math.dist(p, q) for i, p in enumerate(stars) for q in stars[:i])
        s = (a+b+c)/2
        height = 2 * math.sqrt(max(0, s*(s-a)*(s-b)*(s-c))) / max(c, 1)
        branch += '·直线到纸鹤' if height < c*.12 else '·三角'
    return station, branch, ordered


class Task(CollectionMap):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '星光微尘采集'
        self.description = '跟随地面微尘和摇铃指引，按地图累计数核验至 100/100'
        self._route_ready = False

    def reset_to_start(self):
        super().reset_to_start()
        if self.read('^传送$|^追踪$', x=.70, y=.885, to_x=.96, to_y=.98):
            self.tap(.883, .747, wait=.45)
        self._route_ready = True

    def close_map(self):
        dismiss_pickups(self)
        self.key('esc', wait=.8)
        self.await_world(15)

    def world_visible(self):
        return (minimap_heading(self.executor.next_frame()) is not None or
                bool(self.read(r'L\.?Shift|TAB', x=.68, y=.86, to_x=.99, to_y=.99)))

    def await_world(self, seconds):
        for _ in range(seconds):
            if self.world_visible():
                return
            dismiss_pickups(self)
            self.sleep(.7)
        self.evidence('world-not-visible')
        raise RuntimeError('未识别到大世界小地图或移动快捷键')

    def open_map(self):
        for _ in range(4):
            dismiss_pickups(self)
            if self.read('^地图$', **MAP):
                return
            if self.world_visible():
                self.key('m', wait=1)
            else:
                self.sleep(.6)
        self.await_text('^地图$', timeout=5, **MAP)

    def walk(self, sideways, forward, duration, jump=False):
        magnitude = max(abs(forward), abs(sideways), .01)
        keys = []
        if abs(forward) >= magnitude * .42:
            keys.append('w' if forward > 0 else 's')
        if abs(sideways) >= magnitude * .42:
            keys.append('d' if sideways > 0 else 'a')
        self.focus()
        held = []
        try:
            for key in keys:
                self.send_key_down(key)
                held.append(key)
            if jump:
                self.send_key('space', down_time=.12)
            self.sleep(duration)
        finally:
            for key in reversed(held):
                self.send_key_up(key)
        self.sleep(.22)

    def warp(self, name, offset):
        select_station(self, name, offset)
        self.text('^传送$', wait=3)
        self.await_world(100)

    def survey(self, folder, counts):
        map_overview(self)
        try:
            player_arrow(self.executor.next_frame())
        except AssertionError:
            # A Star Sea map opened from another region has no local player.
            self.warp('主岛', STATIONS['主岛'])
            self.open_map()
            map_overview(self)
        for attempt in range(3):
            self.close_map()
            self.focus()
            self.send_key('x', down_time=2.1, after_sleep=.5)
            self.key('m', wait=.85)
            self.await_text('^地图$', timeout=8, **MAP)
            frame = self.executor.next_frame()
            anchor = map_anchor(self, frame)
            if attempt and math.dist(anchor, (480,270)) > 18:
                dx, dy = (480-anchor[0])/960, (270-anchor[1])/540
                with self.mouse():
                    self.swipe_relative(.50, .5, .50+dx, .5+dy, duration=.45)
                self.sleep(.4)
                frame = self.executor.next_frame()
                anchor = map_anchor(self, frame)
            stars = [(round(x-anchor[0], 1), round(y-anchor[1], 1))
                     for x, y in map_stars(frame)]
            cv2.imwrite(str(folder / f'bell-map-{attempt}.png'), frame)
            if len(stars) == 3-counts['星之魄'] and stars:
                station, branch, targets = branch_route(stars)
                guide = ()
                if branch == '繁星之滨·直线到纸鹤' and all(
                    math.dist(p,q) < 9 for p,q in zip(targets, ((9,-141),(-10,-129),(-51,-108)))
                ):
                    guide = SHORE_STRAIGHT
                path = image_route(frame, anchor, STATIONS[station], targets, guide)
                return station, branch, targets, path, frame, anchor
        raise RuntimeError('摇铃后的地图没有显示足够的星之魄指引，无法定位今天剩余的微尘')

    def pick_nearby(self, batch, max_steps=12, config=None):
        """V3.2/V3.4.1 单目标隔离拾取：融合抗换装脚底定位、仿射运动补偿与隔离状态机。"""
        from tasks.navigator import PickupState, SingleTargetPickupTracker

        tracker = SingleTargetPickupTracker(config=config)
        prev_frame = None
        for step in range(max_steps):
            frame = self.executor.next_frame()
            if frame is None:
                break
            pre_motion = estimate_camera_motion(prev_frame, frame) if prev_frame is not None else None
            feet, dets = detect_ground_targets(frame, prev_frame=prev_frame, motion=pre_motion)
            candidates = [d['center'] for d in dets]
            if step == 0 and candidates and getattr(self, 'artifact_directory', None):
                cv2.imwrite(str(Path(self.artifact_directory) / f'trail-{batch}.png'), frame)
            _, avatar_bbox = estimate_player_feet(frame, prev_frame=prev_frame, motion=pre_motion)
            motion = (
                estimate_camera_motion(prev_frame, frame, reference_center=feet)
                if prev_frame is not None else None
            )
            prev_frame = frame
            decision = tracker.step(feet, candidates, motion=motion, avatar_bbox=avatar_bbox)
            if decision.state == PickupState.PICKED:
                return True
            if decision.state == PickupState.ABORTED:
                break
            if decision.action in ('walk', 'detour'):
                self.walk(decision.side, decision.front, decision.duration, jump=decision.jump)
            else:
                self.sleep(.18)
        return False

    def approach(self, vector, detour, jump):
        self.walk(0, 1, .32)
        f_before = self.executor.next_frame()
        heading = minimap_heading(f_before) if f_before is not None else None
        if heading is None:
            return False, (0.0, 0.0), False
        side, front = movement_direction(vector, heading)
        if detour:
            self.walk(-front if detour % 2 else front, side if detour % 2 else -side, 1.15, jump=True)
        dur = min(4.5, max(.45, math.hypot(*vector) / 4.5))
        self.walk(side, front, dur, jump=jump or bool(detour))
        from tasks.navigator import quantized_map_unit_vector
        ux, uy = quantized_map_unit_vector(side, front, heading)
        f_after = self.executor.next_frame()
        motion_ok = False
        step_px = dur * 4.5 * 0.78
        if f_after is not None and f_before is not None:
            m = estimate_camera_motion(f_before, f_after)
            motion_ok = bool(m.ok)
            if motion_ok:
                step_px = 0.65 * (dur * 4.5) + 0.35 * min(dur * 6.8, math.hypot(*m.relative_displacement) * 0.052)
        return True, (ux * step_px, uy * step_px), motion_ok

    def initial_counts(self):
        self.await_text('今日尚未进行召唤摇铃|/100',timeout=15,x=.79,y=.12,to_x=.97,to_y=.32)
        if self.read('今日尚未进行召唤摇铃'):
            self.warp('主岛', (145,2))
            for key, duration in [('d',1.05),('a',.49),('w',.38)]:
                self.send_key(key,down_time=duration,after_sleep=.4)
            self.send_key('x',down_time=2.1,after_sleep=5)
            self.await_world(60)
            self.open_map()
            self.await_text('^星海$', timeout=12, **self.header)
        return read_collection(self)

    def run(self):
        if not self._route_ready:
            self.artifact_directory = str(ROOT / 'logs' / 'daily' / datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
            self.reset_to_start()
        self._route_ready = False
        folder = Path(self.artifact_directory)
        folder.mkdir(parents=True, exist_ok=True)
        counts = self.initial_counts()
        report = {'checkpoints': [counts], 'status': '采集中'}
        def record():
            (folder / 'route.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        record()
        try:
            if counts['星光微尘'] < 100:
                station, branch, targets, path, survey_frame, anchor = self.survey(folder, counts)
                report.update(branch=branch, targets=targets, waypoints=path, track=[], anchor=anchor)
                def plot():
                    image = draw_route(survey_frame, anchor, STATIONS[station], path, targets, report['track'])
                    cv2.imwrite(str(folder / 'visual-route.png'), image)
                plot()
                record()
                self.log_info(f'当天指引 {branch} {targets}')
                # Walk out along the marked trail, then revisit the gaps on the way back.
                itinerary = path + list(reversed([(STATIONS[station], '传送点')] + path[:-1]))
                report['waypoints'] = path
                import time as _time
                from tasks.navigator import MapOpenPolicyConfig, evaluate_map_open_decision
                map_pol = MapOpenPolicyConfig.from_json()
                prev_distance = None
                stalled = missed_headings = steps = index = 0
                blind_steps = 0
                blind_disp = 0.0
                degraded_streak = 0
                position = map_position(self)
                pos_is_exact = True
                last_open_ts = _time.monotonic()
                nearest = min(range(len(path)), key=lambda i: math.dist(path[i][0], position))
                if counts['星光微尘'] and math.dist(path[nearest][0], position) < 8:
                    index = nearest
                    self.close_map()
                else:
                    self.warp(station, STATIONS[station])
                    position = tuple(float(v) for v in STATIONS[station])
                    pos_is_exact = False
                for batch in range(max(64, len(itinerary)*6)):
                    picked_any = self.pick_nearby(batch)
                    if picked_any:
                        pos_is_exact = False
                    target, landmark = itinerary[index]
                    est_dist = math.hypot(target[0] - position[0], target[1] - position[1])
                    need_open, _ = evaluate_map_open_decision(
                        map_pol,
                        has_known_pos=True,
                        pos_is_exact=pos_is_exact,
                        est_distance=est_dist,
                        tolerance=5.0,
                        blind_steps=blind_steps,
                        blind_disp_map_px=blind_disp,
                        elapsed_since_open_s=(_time.monotonic() - last_open_ts),
                        motion_degraded_streak=degraded_streak,
                        anomaly_detected=(picked_any or missed_headings >= 2 or batch == 0),
                    )
                    if need_open:
                        self.open_map()
                        last_open_ts = _time.monotonic()
                        self.await_text('^星海$', timeout=12, **self.header)
                        try:
                            latest = read_collection(self)
                        except ValueError:
                            self.close_map()
                            self.open_map()
                            self.require('^星海$', **self.header)
                            latest = read_collection(self)
                        if any(latest[k] < counts[k] for k in counts):
                            raise RuntimeError('地图累计数回退，请重新开始当天采集')
                        gain = latest['星光微尘'] - counts['星光微尘']
                        gained = gain > 0
                        counts = latest
                        report['checkpoints'].append(counts)
                        self.info.update(counts)
                        record()
                        if gained or batch == 0 or counts['星光微尘'] == 100:
                            self.evidence(f'progress-{batch}')
                        if counts['星光微尘'] == 100:
                            break
                        position = map_position(self)
                        pos_is_exact = True
                        blind_steps = 0
                        blind_disp = 0.0
                        degraded_streak = 0
                        report['track'].append(dict(position=position, gain=gain, dust=counts['星光微尘']))
                        record()
                        plot()
                        vector = (target[0]-position[0], target[1]-position[1])
                        distance = math.hypot(*vector)
                        stalled = stalled+1 if prev_distance is not None and distance > prev_distance-1.5 and not gained else 0
                        if distance < 5 or stalled >= 4 or steps >= 14:
                            index += 1
                            if index == len(itinerary):
                                break
                            target, landmark = itinerary[index]
                            vector = (target[0]-position[0], target[1]-position[1])
                            stalled = steps = 0
                        self.log_info(f'微尘 {counts["星光微尘"]}/100，位置 {position}，目标 {landmark} {target}')
                        self.close_map()
                        prev_distance = math.hypot(*vector)
                    else:
                        vector = (target[0]-position[0], target[1]-position[1])
                        self.log_info(f'微尘 [航位推算] 估计位置 ({position[0]:.1f},{position[1]:.1f})，目标 {landmark} {target}')

                    moved, delta_m, m_ok = self.approach(vector, stalled, landmark in ('岩台', '坡上结晶', '折回岩脊', '紫晶岩'))
                    if moved:
                        missed_headings = 0
                        position = (position[0] + delta_m[0], position[1] + delta_m[1])
                        pos_is_exact = False
                        blind_steps += 1
                        blind_disp += math.hypot(*delta_m)
                        degraded_streak = 0 if m_ok else (degraded_streak + 1)
                    else:
                        missed_headings += 1
                    if missed_headings >= 3:
                        raise RuntimeError('连续三次未能识别小地图角色朝向')
                    steps += 1
            if counts['星光微尘'] != 100:
                raise RuntimeError(f'沿当日指引往返后仍有遗漏，累计 {counts}')
            self.close_map()
            report['status'] = '已集满'
        except Exception as exc:
            report['status'] = str(exc)
            raise
        finally:
            record()
