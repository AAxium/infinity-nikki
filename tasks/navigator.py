"""通用跑图导航：先传送，再用小地图朝向闭环走路，每一步都用地图读数验收。

设计原则（和 tasks/stardust_route.py 一致）：
1. 不用固定坐标走盲路径。每一步都重新读地图上的角色箭头，算出剩余向量。
2. 朝向由小地图箭头朝向换算，不假设相机固定朝北。
3. 传送优先：能点地图锚点就不走地面，只有锚点到目标这段才走。
4. 走不动就抛错，不无限重试——上层任务负责恢复。

用法：
    nav = Navigator(self)                      # self 是 DailyTask 子类
    nav.teleport('无界枢纽')                    # 地图点选锚点 + 传送
    nav.goto((145, 2), tolerance=5)            # 960x540 地图坐标系里的目标点
"""
import math

from tasks.dust_vision import minimap_heading, movement_direction
from tasks.stardust_route import player_arrow, STATIONS

MAP = dict(x=0, y=0, to_x=.2, to_y=.10)
CARD = dict(x=.08, y=.71, to_x=.49, to_y=.80)
ZOOM_OUT = (.033, .962)


class Navigator:
    """把"地图传送 + 小地图朝向闭环"抽成可复用对象，供任意跑图任务调用。"""

    def __init__(self, task, region='星海', anchors=None):
        self.task = task
        self.region = region
        # anchors: {锚点名: (相对地名标签的 dx, dy)}，坐标系为 960x540 地图像素
        self.anchors = dict(anchors if anchors is not None else STATIONS)

    # ---------------- 地图读数 ----------------

    def open_map(self):
        t = self.task
        for _ in range(4):
            if t.read('^地图$', **MAP):
                return
            if t.world_visible():
                t.key('m', wait=1)
            else:
                t.sleep(.6)
        t.await_text('^地图$', timeout=5, **MAP)

    def close_map(self):
        t = self.task
        t.key('esc', wait=.8)
        self.await_world(15)

    def await_world(self, seconds):
        t = self.task
        for _ in range(seconds):
            if t.world_visible():
                return
            t.sleep(.7)
        raise RuntimeError('未回到大世界')

    def overview(self):
        """把地图缩到标定过的总览比例，返回地名标签在 960x540 里的位置。"""
        t = self.task
        t.await_text('^地图$', timeout=12, **MAP)
        for _ in range(10):
            if len(t.read('^' + self.region + '$', x=.03, y=.14, to_x=.96, to_y=.945)) == 1:
                break
            t.tap(*ZOOM_OUT, wait=.15)
        for _ in range(3):
            t.tap(*ZOOM_OUT, wait=.2)
        return self.anchor()

    def anchor(self, frame=None):
        t = self.task
        if frame is None:
            frame = t.executor.next_frame()
        labels = [b for b in t.read('^' + self.region + '$', frame=frame)
                  if .14 * t.height < b.y < .945 * t.height]
        if len(labels) != 1:
            raise AssertionError(f'{self.region} 地名缺失或不唯一')
        box = labels[0]
        return ((box.x + box.width / 2) * 960 / t.width,
                (box.y + box.height / 2) * 540 / t.height)

    def position(self):
        """角色在地图坐标系里相对地名标签的偏移。"""
        t = self.task
        for _ in range(4):
            frame = t.executor.next_frame()
            try:
                x, y = player_arrow(frame)
                ax, ay = self.anchor(frame)
                return float(x - ax), float(y - ay)
            except AssertionError:
                t.sleep(.5)
        raise RuntimeError('地图未显示可定位的角色箭头')

    # ---------------- 传送 ----------------

    def select(self, name):
        """点选锚点并校验目的地卡片；锚点在视野外时拖动地图再试。"""
        t = self.task
        offset = self.anchors[name]
        for _ in range(4):
            ax, ay = self.overview()
            x, y = ax + offset[0], ay + offset[1]
            if 30 < x < 920 and 32 < y < 490 and not (x > 770 and y < 170):
                t.tap(x / 960, y / 540, wait=.75)
                t.require(name, **CARD)
                return
            dx = max(-.22, min(.22, (480 - x) / 960))
            dy = max(-.22, min(.22, (270 - y) / 540))
            with t.mouse():
                t.swipe_relative(.49, .49, .49 + dx, .49 + dy, duration=.7)
            t.sleep(.7)
        raise AssertionError(f'{name} 超出当前地图视野')

    def teleport(self, name):
        t = self.task
        self.select(name)
        t.text('^传送$', wait=3)
        self.await_world(100)

    # ---------------- 走路 ----------------

    def walk(self, sideways, forward, duration, jump=False):
        """按住 WASD 走 duration 秒；sideways/forward 是相对朝向的分量。"""
        t = self.task
        magnitude = max(abs(forward), abs(sideways), .01)
        keys = []
        if abs(forward) >= magnitude * .42:
            keys.append('w' if forward > 0 else 's')
        if abs(sideways) >= magnitude * .42:
            keys.append('d' if sideways > 0 else 'a')
        t.focus()
        held = []
        try:
            for key in keys:
                t.send_key_down(key)
                held.append(key)
            if jump:
                t.send_key('space', down_time=.12)
            t.sleep(duration)
        finally:
            for key in reversed(held):
                t.send_key_up(key)
        t.sleep(.22)

    def approach(self, vector, jump=False):
        """把地图向量换算成相对当前朝向的 WASD 位移并走一步。返回是否拿到朝向。"""
        t = self.task
        heading = minimap_heading(t.executor.next_frame())
        if heading is None:
            return False
        side, front = movement_direction(vector, heading)
        self.walk(side, front, min(4.5, max(.45, math.hypot(*vector) / 4.5)), jump=jump)
        return True

    def goto(self, target, tolerance=5, max_steps=40, jump=False, on_step=None):
        """闭环走到地图坐标系里的 target；每一步都重新读位置。"""
        t = self.task
        for step in range(max_steps):
            self.open_map()
            position = self.position()
            vector = (target[0] - position[0], target[1] - position[1])
            distance = math.hypot(*vector)
            t.log_info(f'导航 第{step + 1}步 位置{position} 距离{distance:.1f}')
            if on_step is not None:
                on_step(step, position, distance)
            if distance <= tolerance:
                return position
            self.close_map()
            if not self.approach(vector, jump=jump):
                t.sleep(.4)
        raise RuntimeError(f'导航未能在 {max_steps} 步内到达 {target}')

    def goto_world_point(self, target, station=None, **kwargs):
        """先传送到最近的已知锚点，再走过去。station 为 None 时按地图距离自动选。"""
        if station is None:
            station = min(self.anchors, key=lambda n: math.dist(self.anchors[n], target))
        self.teleport(station)
        return self.goto(target, **kwargs)
