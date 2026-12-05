"""V3.2 单目标拾取隔离条件与状态机离线单元测试。

覆盖：
  1. 正常单目标逼近与拾取全流程（IDLE -> ACQUIRING -> LOCKED -> APPROACHING -> VERIFYING_PICKUP -> PICKED）
  2. 严禁单一 60px 距离阈值直接判拾取
  3. 空间隔离：双目标贴近干扰（初始贴近 / 追踪中途贴近 / 多目标跳过不隔离项）
  4. 时序稳定性：单帧闪烁误检过滤
  5. 消失归因校验：相机大角度旋转防误判、移出视野防误判、角色遮挡防误判、未逼近即消失防误判
  6. 严格相对位移口径校验
"""
import math
import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tasks.camera_motion import CameraMotionResult  # noqa: E402
from tasks.navigator import (  # noqa: E402
    PickupIsolationConfig,
    PickupState,
    SingleTargetPickupTracker,
)


def _motion(dx=0.0, dy=0.0, rot_deg=0.0, scale=1.0, ok=True, reason='ok', center=(480.0, 380.0)):
    """构造确定性 CameraMotionResult（严格使用相对位移与完整 2x3 仿射矩阵）。"""
    if not ok:
        return CameraMotionResult(
            ok=False, degraded=True, reason=reason, reference_center=center,
            relative_displacement=(0.0, 0.0),
        )
    M = cv2.getRotationMatrix2D(center, angle=-rot_deg, scale=scale)
    # 相对位移 (dx, dy) 对应静态背景在画面中移动 (-dx, -dy)
    M[0, 2] -= dx
    M[1, 2] -= dy
    return CameraMotionResult(
        ok=True,
        degraded=False,
        reason=reason,
        relative_displacement=(dx, dy),
        background_displacement=(-dx, -dy),
        reference_center=center,
        affine_matrix=M,
        scale_x=scale,
        scale_y=scale,
        rotation_deg=rot_deg,
        det_a=scale * scale,
        num_inliers=40,
        inlier_ratio=0.9,
        confidence=0.9,
        coordinate_mode='relative_displacement',
    )


class PickupIsolationStateMachineTest(unittest.TestCase):
    def test_normal_single_target_approach_and_verified_pickup(self):
        cfg = PickupIsolationConfig(min_stable_frames=3, confirm_disappear_frames=2)
        tracker = SingleTargetPickupTracker(cfg)
        feet = (480.0, 380.0)

        # Frame 1-2: ACQUIRING（建立时序稳定，不盲目大步走）
        d1 = tracker.step(feet, [(480.0, 250.0)], motion=None)
        self.assertEqual(PickupState.ACQUIRING, d1.state)
        self.assertEqual('none', d1.action)
        self.assertEqual('relative_displacement', d1.coordinate_mode)

        d2 = tracker.step(feet, [(480.0, 250.0)], motion=_motion(0.0, 0.0))
        self.assertEqual(PickupState.ACQUIRING, d2.state)

        # Frame 3: 连续稳定 3 帧 -> LOCKED，开始朝目标逼近
        d3 = tracker.step(feet, [(480.0, 250.0)], motion=_motion(0.0, 0.0))
        self.assertEqual(PickupState.LOCKED, d3.state)
        self.assertEqual('walk', d3.action)
        self.assertGreater(d3.front, 0.0)

        # Frame 4: 向前移动 70px（相对位移 dy=-70，背景向下移 +70），进入近身逼近区
        d4 = tracker.step(feet, [(480.0, 320.0)], motion=_motion(0.0, -70.0))
        self.assertEqual(PickupState.APPROACHING, d4.state)
        self.assertTrue(tracker.ever_approached)

        # Frame 5: 继续靠近至脚底前方 35px
        d5 = tracker.step(feet, [(480.0, 345.0)], motion=_motion(0.0, -25.0))
        self.assertEqual(PickupState.APPROACHING, d5.state)

        # Frame 6: 角色再前移 10px，目标在安全视野内消失（无遮挡、无剧烈旋转）-> VERIFYING_PICKUP
        d6 = tracker.step(feet, [], motion=_motion(0.0, -10.0), avatar_bbox=(450, 180, 60, 150))
        self.assertEqual(PickupState.VERIFYING_PICKUP, d6.state)

        # Frame 7: 连续第 2 帧确认消失 -> PICKED
        d7 = tracker.step(feet, [], motion=_motion(0.0, 0.0), avatar_bbox=(450, 180, 60, 150))
        self.assertEqual(PickupState.PICKED, d7.state)
        self.assertEqual('done', d7.action)
        self.assertEqual('verified_isolated_pickup', d7.reason)

    def test_single_60px_distance_alone_never_triggers_pickup(self):
        """即使距离脚底 < 60px，也不允许仅凭距离阈值判拾取。"""
        tracker = SingleTargetPickupTracker()
        feet = (480.0, 380.0)
        # 仅出现 1 帧、距脚底仅 40px -> 必须处于 ACQUIRING，绝不能判 PICKED
        d1 = tracker.step(feet, [(480.0, 340.0)], motion=None)
        self.assertEqual(PickupState.ACQUIRING, d1.state)
        self.assertNotEqual(PickupState.PICKED, d1.state)
        # 下一帧立刻消失（单帧闪烁）-> 必须判 ABORTED，绝不能判 PICKED
        d2 = tracker.step(feet, [], motion=_motion(0.0, 0.0))
        self.assertEqual(PickupState.ABORTED, d2.state)
        self.assertEqual('unstable_target_flicker', d2.reason)

    def test_dual_close_targets_rejected_by_spatial_isolation(self):
        """双目标贴近（间距 20px < 45px）在锁定阶段必须被空间隔离拦截。"""
        tracker = SingleTargetPickupTracker()
        feet = (480.0, 380.0)
        dec = tracker.step(feet, [(470.0, 290.0), (490.0, 290.0)], motion=None)
        self.assertEqual(PickupState.ABORTED, dec.state)
        self.assertEqual('isolation_violated', dec.reason)
        self.assertAlmostEqual(20.0, dec.nearest_neighbor_dist, places=3)

    def test_intruding_neighbor_during_tracking_aborts_cleanly(self):
        """追踪中途出现邻近干扰物闯入隔离区，必须立即中止避免串扰。"""
        tracker = SingleTargetPickupTracker(PickupIsolationConfig(min_stable_frames=2))
        feet = (480.0, 380.0)
        tracker.step(feet, [(480.0, 280.0)], motion=None)
        d2 = tracker.step(feet, [(480.0, 280.0)], motion=_motion(0.0, 0.0))
        self.assertEqual(PickupState.LOCKED, d2.state)
        # 第 3 帧在目标旁 25px 处出现另一个候选干扰
        d3 = tracker.step(feet, [(480.0, 280.0), (505.0, 280.0)], motion=_motion(0.0, 0.0))
        self.assertEqual(PickupState.ABORTED, d3.state)
        self.assertEqual('isolation_violated_during_track', d3.reason)

    def test_selects_isolated_secondary_target_when_closest_pair_is_crowded(self):
        """最近一对目标相互贴近不满足隔离，但远处有孤立目标时应跳过拥挤对、锁定孤立目标。"""
        tracker = SingleTargetPickupTracker()
        feet = (480.0, 380.0)
        dec = tracker.step(feet, [(470.0, 320.0), (490.0, 320.0), (300.0, 240.0)], motion=None)
        self.assertEqual(PickupState.ACQUIRING, dec.state)
        self.assertEqual((300.0, 240.0), dec.locked_target)
        self.assertGreaterEqual(dec.nearest_neighbor_dist, 45.0)

    def test_large_camera_rotation_prevents_false_pickup(self):
        """镜头大角度旋转（25°）导致目标消失，必须判 ABORTED 而非 PICKED。"""
        cfg = PickupIsolationConfig(min_stable_frames=2, max_pickup_rotation_deg=12.0)
        tracker = SingleTargetPickupTracker(cfg)
        feet = (480.0, 380.0)
        tracker.step(feet, [(480.0, 330.0)], motion=None)
        d2 = tracker.step(feet, [(480.0, 330.0)], motion=_motion(0.0, 0.0))
        self.assertEqual(PickupState.APPROACHING, d2.state)
        # 第 3 帧镜头猛转 25 度且目标消失
        d3 = tracker.step(feet, [], motion=_motion(0.0, 0.0, rot_deg=25.0))
        self.assertEqual(PickupState.ABORTED, d3.state)
        self.assertEqual('camera_rotation_too_large', d3.reason)

    def test_target_exiting_fov_prevents_false_pickup(self):
        """目标经仿射预测落到视野外/HUD 边缘，必须归因 exited_fov 而非 PICKED。"""
        cfg = PickupIsolationConfig(min_stable_frames=2, fov_margin=35.0)
        tracker = SingleTargetPickupTracker(cfg)
        feet = (480.0, 380.0)
        # 目标靠近视野右边缘，假装已近身
        tracker.step((860.0, 340.0), [(890.0, 340.0)], motion=None)
        tracker.step((860.0, 340.0), [(890.0, 340.0)], motion=_motion(0.0, 0.0))
        # 背景向右平推 50px -> 预期目标移出 x=940 > 960-35
        d3 = tracker.step((860.0, 340.0), [], motion=_motion(dx=-50.0, dy=0.0))
        self.assertEqual(PickupState.ABORTED, d3.state)
        self.assertEqual('exited_fov', d3.reason)

    def test_avatar_occlusion_prevents_false_pickup(self):
        """目标落入角色身体/裙摆遮挡框，必须归因 occluded_by_avatar 而非 PICKED。"""
        cfg = PickupIsolationConfig(min_stable_frames=2, max_occluded_frames=2)
        tracker = SingleTargetPickupTracker(cfg)
        feet = (480.0, 380.0)
        tracker.step(feet, [(480.0, 340.0)], motion=None)
        tracker.step(feet, [(480.0, 340.0)], motion=_motion(0.0, 0.0))
        # 角色裙摆遮挡框覆盖 (480, 340)
        avatar_box = (440, 200, 90, 180)
        d3 = tracker.step(feet, [], motion=_motion(0.0, 0.0), avatar_bbox=avatar_box)
        self.assertNotEqual(PickupState.PICKED, d3.state)
        self.assertEqual('occluded_wait', d3.reason)
        d4 = tracker.step(feet, [], motion=_motion(0.0, 0.0), avatar_bbox=avatar_box)
        self.assertEqual(PickupState.ABORTED, d4.state)
        self.assertEqual('occluded_by_avatar', d4.reason)

    def test_disappear_before_approaching_never_triggers_pickup(self):
        """目标远在 200px 外从未接近就消失，绝不能判 PICKED。"""
        cfg = PickupIsolationConfig(min_stable_frames=2, max_lost_frames=2)
        tracker = SingleTargetPickupTracker(cfg)
        feet = (480.0, 380.0)
        tracker.step(feet, [(480.0, 180.0)], motion=None)
        tracker.step(feet, [(480.0, 180.0)], motion=_motion(0.0, 0.0))
        d3 = tracker.step(feet, [], motion=_motion(0.0, 0.0))
        self.assertNotEqual(PickupState.PICKED, d3.state)
        d4 = tracker.step(feet, [], motion=_motion(0.0, 0.0))
        self.assertEqual(PickupState.ABORTED, d4.state)
        self.assertEqual('target_lost_before_approach', d4.reason)


if __name__ == '__main__':
    unittest.main(verbosity=2)
