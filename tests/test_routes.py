"""星海路线的离线校验：路线文件与地图帧的一致性，以及坐标约定。

这些测试不启动游戏、不启动浏览器，只验证 routes/*.json 与 routes/_map-frame.png
在几何上说得通：
  1. 每个航点都能换算到底图上的像素，且落在底图范围内；
  2. 航点落在陆地上（不是水面/UI 遮挡区）；
  3. 相邻航点连线不跨水（允许贴岸）；
  4. legs 的坐标必须出现在 waypoints 里，不能是脱轨的注释；
  5. 锚点表与底图上量到的传送塔位置一致（±14px）。

跑法：
    .venv-runtime\\Scripts\\python.exe -m unittest tests.test_routes -v
"""
import json
import math
import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import map_frame  # noqa: E402

ROUTES = ROOT / 'routes'
CODES = [f'P{i}' for i in range(1, 9)]

# 底图上量到的传送塔绝对坐标（读自 routes/_map-frame.png，单位：960 宽帧像素）
SPIRE_PIXELS = {
    '晶簇之谷': (370.0, 172.0),
    '繁星之滨': (598.0, 195.0),
    '无界枢纽': (254.0, 398.0),
    '主岛': (682.0, 378.0),
    '海滩': (762.0, 477.0),
}


def walkable_mask():
    """可走判定只允许有一个实现：直接复用 map_frame.walkable_mask()。

    以前这里写过一份阈值副本，结果生成器与校验器的水面判定不同步，
    测试会报"航点落在水里"而生成器认为一切正常。共用一份就不会再分叉。
    """
    return map_frame.walkable_mask()


class RouteFilesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.routes = {}
        for code in CODES:
            path = ROUTES / f'{code}.json'
            if path.is_file():
                cls.routes[code] = json.loads(path.read_text(encoding='utf-8'))
        cls.frame = cv2.imread(str(map_frame.frame_path()))
        cls.blocked = walkable_mask()

    def test_all_eight_routes_exist_and_are_calibrated(self):
        self.assertEqual(set(self.routes), set(CODES))
        for code, route in self.routes.items():
            with self.subTest(code=code):
                self.assertEqual(route['status'], 'calibrated')
                self.assertGreaterEqual(len(route.get('waypoints') or []), 4)

    def test_waypoints_are_relative_to_the_region_label(self):
        # 相对偏移的量级必须比帧尺寸小：最大 |偏移| < 400，否则说明写成了绝对坐标
        for code, route in self.routes.items():
            for x, y in route['waypoints']:
                with self.subTest(code=code, at=(x, y)):
                    self.assertLess(abs(x), 420)
                    self.assertLess(abs(y), 300)

    def test_waypoints_fall_inside_frame_after_projection(self):
        w, h = map_frame.FRAME_WIDTH, map_frame.FRAME_HEIGHT
        for code, route in self.routes.items():
            for point in route['waypoints']:
                fx, fy = map_frame.to_frame(point)
                with self.subTest(code=code, at=point):
                    self.assertTrue(0 <= fx <= w, f'x 越界 {fx}')
                    self.assertTrue(0 <= fy <= h, f'y 越界 {fy}')

    def test_waypoints_land_on_land(self):
        if self.blocked is None:
            self.skipTest('缺少 routes/_map-frame.png')
        for code, route in self.routes.items():
            for point in route['waypoints']:
                fx, fy = map_frame.to_frame(point)
                x, y = int(round(fx)), int(round(fy))
                with self.subTest(code=code, at=point):
                    self.assertEqual(self.blocked[y, x], 0,
                                     f'{code} 的航点 {point} 落在水面或 UI 上')

    def test_segments_stay_on_land(self):
        """相邻航点连线不得穿越水面/UI。

        采样密度很关键：早先版本用 `n = int(dist)//2`（每 2px 一点），
        在 960 宽的图上会跳过只有 1–2px 宽的细窄水道和 UI 边界，
        于是 P2 段0、P5 段1/2 实际穿水却全部通过。
        这里改成每 0.25px 一点，宁可慢也不漏。
        """
        if self.blocked is None:
            self.skipTest('缺少 routes/_map-frame.png')
        h, w = self.blocked.shape
        for code, route in self.routes.items():
            pts = [map_frame.to_frame(p) for p in route['waypoints']]
            for a, b in zip(pts, pts[1:]):
                distance = math.dist(a, b)
                n = max(2, int(distance * 4))  # 每 0.25px 采样一次
                for t in range(n + 1):
                    x = a[0] + (b[0] - a[0]) * t / n
                    y = a[1] + (b[1] - a[1]) * t / n
                    ix, iy = int(round(x)), int(round(y))
                    with self.subTest(code=code, seg=(a, b), t=t):
                        self.assertTrue(0 <= iy < h and 0 <= ix < w,
                                        f'{code} 线段越界于 ({x:.1f},{y:.1f})')
                        self.assertEqual(self.blocked[iy, ix], 0,
                                         f'{code} 线段穿过不可走区域于 ({x:.1f},{y:.1f})')

    def test_legs_reference_real_waypoints(self):
        for code, route in self.routes.items():
            waypoints = {(round(p[0], 1), round(p[1], 1)) for p in route['waypoints']}
            for leg in route.get('legs') or []:
                at = (round(leg['at'][0], 1), round(leg['at'][1], 1))
                with self.subTest(code=code, leg=leg.get('label')):
                    self.assertIn(at, waypoints, f'{code} 的地标 {leg.get("label")} 不在航点里')

    def test_legs_carry_action_and_hint(self):
        allowed = {'warp', 'collect', 'photo', 'place', 'summon', 'claim', ''}
        for code, route in self.routes.items():
            for leg in route.get('legs') or []:
                with self.subTest(code=code, leg=leg.get('label')):
                    self.assertIn(leg.get('action') or '', allowed)
                    self.assertTrue(leg.get('label'), '地标必须有名字')
                    self.assertTrue(leg.get('hint'), '地标必须带可执行提示')

    def test_first_leg_is_a_warp_at_the_station(self):
        for code, route in self.routes.items():
            legs = route.get('legs') or []
            with self.subTest(code=code):
                self.assertTrue(legs)
                self.assertEqual(legs[0]['action'], 'warp')


class StationsTest(unittest.TestCase):
    def test_stations_match_measured_spire_pixels(self):
        stations = map_frame.load_stations()
        for name, pixel in SPIRE_PIXELS.items():
            with self.subTest(name=name):
                self.assertIn(name, stations)
                projected = map_frame.to_frame(stations[name])
                self.assertLess(math.dist(projected, pixel), 14,
                                f'{name} 投影到 {projected}，实测塔在 {pixel}')

    def test_stations_file_is_utf8_json(self):
        path = ROUTES / '_stations.json'
        self.assertTrue(path.is_file())
        raw = path.read_bytes()
        self.assertNotEqual(raw[:3], b'\xef\xbb\xbf')
        data = json.loads(raw.decode('utf-8'))
        self.assertEqual(set(data), set(SPIRE_PIXELS))


class FrameTest(unittest.TestCase):
    def test_frame_image_and_size(self):
        path = map_frame.frame_path()
        self.assertTrue(path.is_file(), '缺少 routes/_map-frame.png')
        frame = cv2.imread(str(path))
        self.assertIsNotNone(frame)
        self.assertEqual(frame.shape[1], map_frame.FRAME_WIDTH)
        self.assertEqual(frame.shape[0], map_frame.FRAME_HEIGHT)

    def test_origin_round_trip(self):
        for point in ((0, 0), (-283, 24), (145, 2), (225, 104)):
            frame = map_frame.to_frame(point)
            back = map_frame.to_offset(frame)
            with self.subTest(point=point):
                self.assertAlmostEqual(back[0], point[0], places=1)
                self.assertAlmostEqual(back[1], point[1], places=1)

    def test_info_reports_availability(self):
        info = map_frame.info()
        self.assertTrue(info['available'])
        self.assertEqual(info['file'], '_map-frame.png')
        self.assertEqual(info['url'], '/api/map/frame')


class ManifestTest(unittest.TestCase):
    def test_manifest_matches_route_files(self):
        data = json.loads((ROUTES / '_manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(set(data), set(CODES))
        for code in CODES:
            route = json.loads((ROUTES / f'{code}.json').read_text(encoding='utf-8'))
            with self.subTest(code=code):
                self.assertEqual(data[code]['waypoint_count'], len(route['waypoints']))
                self.assertEqual(data[code]['status'], route['status'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
