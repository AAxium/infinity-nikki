"""V3.4.1 跑图低频开地图策略（航位推算 + 冷却节拍 + 四分类量化观测）离线单元测试。"""
import math
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tasks.camera_motion import CameraMotionResult  # noqa: E402
from tasks.navigator import (  # noqa: E402
    MapOpenPolicyConfig,
    Navigator,
    evaluate_map_open_decision,
    quantized_map_unit_vector,
)
from tasks.route_runner import execute_single_route_trial  # noqa: E402
from tasks.safety_guard import RouteSafetyGuard, SafetyBreakerConfig, V34NavParams  # noqa: E402


def _make_world_frame_with_north_minimap() -> np.ndarray:
    """构造带标准左上角北向青色小地图箭头的 1920x1080 大世界测试帧。"""
    frame = np.full((1080, 1920, 3), 90, dtype=np.uint8)
    # minimap_heading 裁剪区域 [14:226, 74:286]，中心 (106, 110) -> 原图 (180, 124)
    # 尖端朝正南 (0, +1) 或正北 (0, -1)：绘制尖端朝上 (180, 111)、燕尾内凹 (180, 125)、双翼 (169, 135)/(191, 135)
    pts = np.array([
        [180, 111],
        [169, 135],
        [180, 125],
        [191, 135],
    ], dtype=np.int32)
    cv2.fillPoly(frame, [pts], (240, 240, 160))
    return frame


class SimulatedWorldTask:
    """物理一致的跑图任务仿真桩：支持真实推进 2D 地图坐标、虚拟时钟与开图计数。"""

    width = 1920
    height = 1080

    def __init__(self, start_pos=(-283.0, 24.0)):
        self.clock = 100.0
        self.true_pos = [float(start_pos[0]), float(start_pos[1])]
        self.in_map = False
        self.held_keys = set()
        self.world_frame = _make_world_frame_with_north_minimap()
        self.logs = []

    def now(self) -> float:
        return self.clock

    @property
    def executor(self):
        outer = self

        class _Exec:
            def next_frame(self):
                return outer.world_frame

        return _Exec()

    def focus(self):
        pass

    def sleep(self, seconds):
        dt = float(seconds)
        self.clock += dt
        # 当在大世界按住 WASD 时，按 4.5 map_px/s 推进真实角色地图坐标（北向: w -> dy<0, d -> dx>0）
        if not self.in_map and self.held_keys:
            vx = (1.0 if 'd' in self.held_keys else 0.0) - (1.0 if 'a' in self.held_keys else 0.0)
            vy = (1.0 if 's' in self.held_keys else 0.0) - (1.0 if 'w' in self.held_keys else 0.0)
            n = math.hypot(vx, vy)
            if n > 1e-6:
                self.true_pos[0] += (vx / n) * 4.5 * dt
                self.true_pos[1] += (vy / n) * 4.5 * dt

    def send_key_down(self, key, **kwargs):
        self.held_keys.add(key)

    def send_key_up(self, key, **kwargs):
        self.held_keys.discard(key)

    def send_key(self, key, down_time=0.1, after_sleep=0.0, **kwargs):
        self.clock += float(down_time) + float(after_sleep)

    def key(self, name, wait=0.8):
        if name == 'm':
            self.in_map = True
        elif name == 'esc':
            self.in_map = False
        self.clock += float(wait)

    def tap(self, rx, ry, wait=0.5):
        self.clock += float(wait)

    def world_visible(self):
        return not self.in_map

    def read(self, pattern=None, **kwargs):
        class _Box:
            def __init__(self, text):
                self.name = text
                self.x = 100
                self.y = 40
                self.width = 40
                self.height = 20

        if self.in_map and pattern in ('^地图$', '无界枢纽', '^星海$'):
            return [_Box('地图')]
        return []

    def await_text(self, pattern, timeout=5.0, **kwargs):
        return self.read(pattern)

    def require(self, pattern, **kwargs):
        return self.read(pattern)

    def text(self, pattern, wait=2.0, **kwargs):
        if '传送' in pattern:
            self.in_map = False
        self.clock += float(wait)

    def log_info(self, msg, **kwargs):
        self.logs.append(msg)


class SimNavigator(Navigator):
    """重写地图 UI 定位读数为仿真真实坐标，其余全部运行真实 Navigator.goto 逻辑。"""

    def select(self, name):
        self.true_tp = self.anchors[name]

    def teleport(self, name):
        self.task.in_map = False
        self.task.clock += 2.0
        ax, ay = self.anchors[name]
        # 模拟实机传送落地距锚点存在 ~3px 偏移
        self.task.true_pos = [float(ax) + 2.5, float(ay) - 1.0]
        self._map_is_open = False
        self._last_known_pos = (float(ax), float(ay))
        self._pos_is_exact = False
        self._last_open_ts = self._clock()

    def position(self):
        return (float(self.task.true_pos[0]), float(self.task.true_pos[1]))


class MapOpenPolicyDecisionTest(unittest.TestCase):
    def test_loads_v34_nav_params_map_open_policy(self):
        pol = MapOpenPolicyConfig.from_json()
        self.assertTrue(pol.enabled)
        self.assertGreaterEqual(pol.min_cooldown_s, 4.0)
        self.assertGreaterEqual(pol.min_verify_disp_map_px, 5.0)
        self.assertGreaterEqual(pol.max_blind_steps, 2)

    def test_cooldown_and_min_displacement_block_premature_reopen(self):
        pol = MapOpenPolicyConfig(
            enabled=True,
            min_cooldown_s=6.0,
            min_verify_disp_map_px=12.0,
            arrival_verify_radius_map_px=8.0,
            max_blind_steps=3,
        )
        # 即使盲走步数已到 3，但冷却仅过 2.5s -> 禁止开图
        ok, reason = evaluate_map_open_decision(
            pol,
            has_known_pos=True,
            pos_is_exact=False,
            est_distance=35.0,
            tolerance=5.0,
            blind_steps=4,
            blind_disp_map_px=20.0,
            elapsed_since_open_s=2.5,
            motion_degraded_streak=3,
            anomaly_detected=False,
        )
        self.assertFalse(ok)
        self.assertIsNone(reason)

        # 冷却已满 7.0s，但累计估算位移仅 4.0 < 12.0 -> 同样禁止无意义开图
        ok2, _ = evaluate_map_open_decision(
            pol,
            has_known_pos=True,
            pos_is_exact=False,
            est_distance=35.0,
            tolerance=5.0,
            blind_steps=4,
            blind_disp_map_px=4.0,
            elapsed_since_open_s=7.0,
            motion_degraded_streak=0,
            anomaly_detected=False,
        )
        self.assertFalse(ok2)

    def test_all_four_trigger_categories_fire_accurately(self):
        pol = MapOpenPolicyConfig(
            enabled=True,
            min_cooldown_s=6.0,
            min_verify_disp_map_px=10.0,
            arrival_verify_radius_map_px=9.0,
            max_blind_steps=4,
            max_blind_distance_map_px=40.0,
            max_motion_degraded_streak=2,
        )
        # 1. 到达确认 (arrival_confirm) 不受冷却阻塞
        self.assertEqual(
            (True, 'arrival_confirm'),
            evaluate_map_open_decision(
                pol, has_known_pos=True, pos_is_exact=False, est_distance=7.5,
                tolerance=5.0, blind_steps=1, blind_disp_map_px=8.0,
                elapsed_since_open_s=2.0, motion_degraded_streak=0,
            ),
        )
        # 精确坐标已在容差内 -> 无需重复开图
        self.assertEqual(
            (False, None),
            evaluate_map_open_decision(
                pol, has_known_pos=True, pos_is_exact=True, est_distance=3.0,
                tolerance=5.0, blind_steps=0, blind_disp_map_px=0.0,
                elapsed_since_open_s=0.5, motion_degraded_streak=0,
            ),
        )
        # 2. 退化兜底 (motion_degraded)
        self.assertEqual(
            (True, 'motion_degraded'),
            evaluate_map_open_decision(
                pol, has_known_pos=True, pos_is_exact=False, est_distance=30.0,
                tolerance=5.0, blind_steps=2, blind_disp_map_px=15.0,
                elapsed_since_open_s=6.5, motion_degraded_streak=2,
            ),
        )
        # 3. 盲走上限 (blind_limit)
        self.assertEqual(
            (True, 'blind_limit'),
            evaluate_map_open_decision(
                pol, has_known_pos=True, pos_is_exact=False, est_distance=60.0,
                tolerance=5.0, blind_steps=4, blind_disp_map_px=25.0,
                elapsed_since_open_s=8.0, motion_degraded_streak=0,
            ),
        )
        # 4. 异常恢复 (anomaly_recovery)
        self.assertEqual(
            (True, 'anomaly_recovery'),
            evaluate_map_open_decision(
                pol, has_known_pos=True, pos_is_exact=False, est_distance=30.0,
                tolerance=5.0, blind_steps=2, blind_disp_map_px=5.0,
                elapsed_since_open_s=3.0, motion_degraded_streak=0, anomaly_detected=True,
            ),
        )

    def test_quantized_map_unit_vector_inverts_movement_direction(self):
        # 朝向正北 (0, -1)：按前 W (side=0, front=10) -> 地图位移应指向 (0, -1)
        ux, uy = quantized_map_unit_vector(0.0, 10.0, (0.0, -1.0))
        self.assertAlmostEqual(0.0, ux, places=4)
        self.assertAlmostEqual(-1.0, uy, places=4)
        # 朝向正北 (0, -1)：按右 D (side=10, front=0) -> 地图位移应指向正东 (+1, 0)
        rx, ry = quantized_map_unit_vector(10.0, 0.0, (0.0, -1.0))
        self.assertAlmostEqual(1.0, rx, places=4)
        self.assertAlmostEqual(0.0, ry, places=4)

    def test_p1_route_low_frequency_policy_cuts_map_opens_dramatically(self):
        def ok_motion(_f1, _f2, reference_center=None):
            return CameraMotionResult(
                ok=True, degraded=False, reason='ok',
                relative_displacement=(0.0, -180.0),
                inlier_ratio=0.85,
            )

        def empty_detector(_frame):
            return (480, 360), []

        def run_sim(enable_low_freq: bool):
            sim_task = SimulatedWorldTask()
            pol = MapOpenPolicyConfig.from_json()
            pol.enabled = enable_low_freq
            nav = SimNavigator(sim_task, map_policy=pol, clock=sim_task.now)
            params = V34NavParams(max_pickup_steps=1)
            guard = RouteSafetyGuard(
                config=SafetyBreakerConfig(timeout_s=120.0, max_steps=2),
                hotkey_probe=lambda: False,
                foreground_probe=lambda: True,
                clock=sim_task.now,
                route_timeout_s=600.0,
                waypoint_timeout_s=120.0,
            )
            with tempfile.TemporaryDirectory() as tmp:
                return execute_single_route_trial(
                    task=sim_task,
                    nav=nav,
                    route_name='P1.json',
                    nav_params=params,
                    map_policy=pol,
                    safety_guard=guard,
                    out_dir=Path(tmp),
                    detector=empty_detector,
                    motion_estimator=ok_motion,
                )

        legacy_summary = run_sim(enable_low_freq=False)
        v341_summary = run_sim(enable_low_freq=True)

        self.assertEqual(1.0, legacy_summary['arrival_rate'])
        self.assertEqual(1.0, v341_summary['arrival_rate'])

        old_opens = legacy_summary['map_open_stats']['total_map_opens']
        new_opens = v341_summary['map_open_stats']['total_map_opens']
        self.assertGreaterEqual(old_opens, 16)
        self.assertLessEqual(new_opens, int(old_opens * 0.45),
                             f'低频开图次数未显著下降: old={old_opens}, new={new_opens}')
        self.assertLess(v341_summary['elapsed_s'], legacy_summary['elapsed_s'])

        zh = v341_summary['map_open_stats']['reasons_zh']
        for key in ('到达确认', '退化兜底', '盲走上限', '异常恢复'):
            self.assertIn(key, zh)
        self.assertGreaterEqual(zh['到达确认'], 4)
        self.assertIsNotNone(v341_summary['map_open_stats']['avg_open_interval_s'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
