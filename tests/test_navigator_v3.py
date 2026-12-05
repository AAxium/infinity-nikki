"""V3.2 导航控制改造离线仿真测试（串联 Navigator + camera_motion + 单目标拾取隔离）。

覆盖：
  1. 端到端单目标逼近与拾取仿真（真实 ORB + estimateAffine2D 仿射补偿 + FakeTask 键鼠记录）
  2. 特征点退化降级（保守小步策略 + 连续退化达上限自动安全放弃）
  3. 卡死检测与保守脱困（先跳步侧移脱困，仍卡死则安全放弃杜绝死循环）
  4. Navigator 原有 walk 接口向后兼容回归
"""
import math
import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tasks.camera_motion import estimate_camera_motion  # noqa: E402
from tasks.navigator import (  # noqa: E402
    Navigator,
    PickupIsolationConfig,
    PickupState,
)


class FakeNavTask:
    """离线仿真任务桩：只记录键鼠/休眠/日志调用并按序吐出模拟帧。"""

    width = 1920
    height = 1080

    def __init__(self, frames):
        self.frames = list(frames)
        self.calls = []

    def focus(self):
        self.calls.append(('focus',))

    def send_key_down(self, key, **kwargs):
        self.calls.append(('down', key))

    def send_key_up(self, key, **kwargs):
        self.calls.append(('up', key))

    def send_key(self, key, **kwargs):
        self.calls.append(('key', key))

    def sleep(self, seconds):
        self.calls.append(('sleep', float(seconds)))

    def log_info(self, message, **kwargs):
        self.calls.append(('log', message))

    @property
    def executor(self):
        outer = self

        class Executor:
            def next_frame(self):
                return outer.frames.pop(0) if outer.frames else None

        return Executor()


def _make_textured_bg(seed=123):
    """生成高纹理离线背景，确保真实 ORB + estimateAffine2D 可稳定估计仿射矩阵。"""
    rng = np.random.default_rng(seed)
    img = np.full((540, 960, 3), 45, dtype=np.uint8)
    for _ in range(280):
        x = int(rng.integers(20, 940))
        y = int(rng.integers(20, 520))
        r = int(rng.integers(6, 22))
        color = tuple(int(v) for v in rng.integers(85, 240, size=3))
        if rng.random() < 0.5:
            cv2.rectangle(img, (x - r, y - r), (x + r, y + r), color, -1)
            cv2.rectangle(img, (x - r, y - r), (x + r, y + r), (15, 15, 15), 2)
        else:
            pts = np.array([[x, y - r], [x - r, y + r], [x + r, y + r]], dtype=np.int32)
            cv2.fillConvexPoly(img, pts, color)
            cv2.polylines(img, [pts], True, (255, 255, 255), 1)
    return img


class NavigatorV3SimulationTest(unittest.TestCase):
    def test_end_to_end_isolated_pickup_with_real_affine_compensation(self):
        """端到端仿真：真实仿射背景平推 + 目标逼近 + 消失归因校验 -> PICKED。"""
        bg = _make_textured_bg(seed=202)
        # 模拟 7 帧：前 3 帧静止建立稳定，第 4/5 帧向前移动（背景向下平推），第 6/7 帧目标消失确认拾取
        bg_shifts = [0.0, 0.0, 0.0, 50.0, 85.0, 95.0, 95.0]
        target_y0 = 260.0
        frames = [
            cv2.warpAffine(bg, np.array([[1., 0., 0.], [0., 1., dy]]), (960, 540))
            for dy in bg_shifts
        ]
        # 模拟检测器：前 5 帧目标随背景一起下移接近脚底 (480, 380)，后 2 帧消失
        step_counter = {'i': 0}

        def sim_detector(_frame):
            i = step_counter['i']
            step_counter['i'] += 1
            feet = (480, 380)
            if i < 5:
                ty = target_y0 + bg_shifts[i]
                return feet, [{'center': (480, int(ty)), 'bbox': [474, ty - 6, 486, ty + 6]}]
            return feet, []

        task = FakeNavTask(frames)
        nav = Navigator(task)
        cfg = PickupIsolationConfig(min_stable_frames=3, confirm_disappear_frames=2)
        res = nav.pick_isolated_target(
            max_steps=10,
            config=cfg,
            detector=sim_detector,
            motion_estimator=estimate_camera_motion,
        )

        self.assertTrue(res['picked'], res)
        self.assertEqual('picked', res['status'])
        self.assertEqual('verified_isolated_pickup', res['reason'])
        self.assertEqual('relative_displacement', res['coordinate_mode'])
        # 确实向前按了 w 逼近
        pressed = [c[1] for c in task.calls if c[0] == 'down']
        self.assertIn('w', pressed)
        # 累计相对位移应接近 (0, -95)（背景向下 +95 -> 角色相对向上 -95）
        self.assertLess(abs(res['cumulative_relative_displacement'][1] + 95.0), 8.0)

    def test_camera_degradation_triggers_conservative_mode_then_safe_abort(self):
        """无纹理退化帧：先切保守小步模式，连续退化达上限后安全退出，不无限重试。"""
        bg = _make_textured_bg(seed=303)
        blank = np.full((540, 960, 3), 120, dtype=np.uint8)
        # 第 1-2 帧正常建立锁定，第 3-5 帧全部为无纹理空白帧（触发 estimate_camera_motion 退化）
        frames = [bg, bg.copy(), blank, blank, blank, blank]

        def sim_detector(_frame):
            return (480, 380), [{'center': (620, 260), 'bbox': [614, 254, 626, 266]}]

        task = FakeNavTask(frames)
        nav = Navigator(task)
        cfg = PickupIsolationConfig(
            min_stable_frames=2,
            max_degraded_steps=3,
            conservative_max_duration=0.45,
        )
        res = nav.pick_isolated_target(
            max_steps=10,
            config=cfg,
            detector=sim_detector,
            motion_estimator=estimate_camera_motion,
        )

        self.assertFalse(res['picked'])
        self.assertEqual('aborted', res['status'])
        self.assertEqual('camera_degraded_limit', res['reason'])
        # 验证退化步（第 3、4 步）切入了保守模式且持续时间受限于 conservative_max_duration
        degraded_decisions = [d for d in res['history'] if not d.motion_ok and d.action == 'walk']
        self.assertTrue(degraded_decisions)
        for dec in degraded_decisions:
            self.assertTrue(dec.conservative)
            self.assertLessEqual(dec.duration, cfg.conservative_max_duration + 1e-6)
            self.assertLessEqual(abs(dec.side), cfg.conservative_side_limit + 1e-6)

    def test_stalled_detection_attempts_detour_then_aborts_without_infinite_loop(self):
        """卡死检测：连续走路但画面不动且距离不收敛 -> 先保守跳跃脱困，仍卡死则安全放弃。"""
        bg = _make_textured_bg(seed=404)
        # 连续 12 帧画面完全静止（模拟顶墙卡死）
        frames = [bg.copy() for _ in range(12)]

        def sim_detector(_frame):
            return (480, 380), [{'center': (480, 230), 'bbox': [474, 224, 486, 236]}]

        task = FakeNavTask(frames)
        nav = Navigator(task)
        cfg = PickupIsolationConfig(
            min_stable_frames=2,
            max_stalled_steps=2,
            max_detour_attempts=1,
        )
        res = nav.pick_isolated_target(
            max_steps=12,
            config=cfg,
            detector=sim_detector,
            motion_estimator=estimate_camera_motion,
        )

        self.assertFalse(res['picked'])
        self.assertEqual('aborted', res['status'])
        self.assertEqual('stalled', res['reason'])
        # 确认先触发了 1 次带跳跃的保守脱困
        detours = [d for d in res['history'] if d.action == 'detour']
        self.assertEqual(1, len(detours))
        self.assertTrue(detours[0].jump)
        self.assertIn('space', [c[1] for c in task.calls if c[0] == 'key'])

    def test_navigator_walk_backward_compatibility(self):
        """保持 Navigator.walk 原有键序与跳跃兼容。"""
        task = FakeNavTask([])
        Navigator(task).walk(0.8, 0.8, 0.1, jump=True)
        self.assertEqual(['w', 'd'], [c[1] for c in task.calls if c[0] == 'down'])
        self.assertEqual(['d', 'w'], [c[1] for c in task.calls if c[0] == 'up'])
        self.assertIn('space', [c[1] for c in task.calls if c[0] == 'key'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
