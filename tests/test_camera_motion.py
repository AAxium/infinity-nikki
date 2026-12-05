"""Offline unit tests for tasks/camera_motion.py (V3.1 full 2x3 affine compensation).

Covers:
  1. Pure translation
  2. Pure rotation around reference center
  3. Scaled rotation (A = s * R), strictly verifying c - A @ c includes scale s
  4. General 2x3 affine matrix (anisotropic scale + rotation + shear + translation)
  5. End-to-end image estimation on warped real scene frames
  6. Safe degradation on empty/textureless/unrelated frames and degenerate matrices
  7. Coordinate contract: outputs relative displacement only (no world absolute claims)
"""
import math
import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tasks.camera_motion import (  # noqa: E402
    DEFAULT_CENTER,
    RelativeMotionTracker,
    compensate_affine_motion,
    compensate_point_motion,
    decompose_affine_linear,
    estimate_camera_motion,
    invert_affine_point,
    is_affine_well_conditioned,
    predict_static_point,
)


def _make_textured_frame(seed=42, width=960, height=540):
    """Deterministic richly textured synthetic frame (no external image dependency)."""
    rng = np.random.default_rng(seed)
    img = np.full((height, width, 3), 40, dtype=np.uint8)
    # Multi-scale geometric landmarks across the background
    for _ in range(260):
        x = int(rng.integers(20, width - 20))
        y = int(rng.integers(20, height - 20))
        r = int(rng.integers(6, 26))
        color = tuple(int(v) for v in rng.integers(80, 245, size=3))
        if rng.random() < 0.5:
            cv2.rectangle(img, (x - r, y - r), (x + r, y + r), color, -1)
            cv2.rectangle(img, (x - r, y - r), (x + r, y + r), (20, 20, 20), 2)
        else:
            pts = np.array([
                [x, y - r],
                [x - r, y + r],
                [x + r, y + r],
            ], dtype=np.int32)
            cv2.fillConvexPoly(img, pts, color)
            cv2.polylines(img, [pts], True, (255, 255, 255), 1)
    return img


def _build_centered_affine(A, center, bg_disp=(0.0, 0.0)):
    """Build M = [A | t] such that p_t = A @ (p_{t-1} - c) + c + bg_disp."""
    c = np.asarray(center, dtype=np.float64)
    d = np.asarray(bg_disp, dtype=np.float64)
    t = (c - A @ c) + d
    M = np.zeros((2, 3), dtype=np.float64)
    M[:, :2] = A
    M[:, 2] = t
    return M


class AffineFormulaTest(unittest.TestCase):
    """Exact algebraic verification of full 2x3 affine center compensation."""

    def test_pure_translation(self):
        M = np.array([[1.0, 0.0, 18.5], [0.0, 1.0, -9.25]], dtype=np.float64)
        out = compensate_affine_motion(M, reference_center=(480.0, 270.0))
        self.assertEqual('relative_displacement', out['coordinate_mode'])
        self.assertAlmostEqual(0.0, out['center_compensation'][0], places=9)
        self.assertAlmostEqual(0.0, out['center_compensation'][1], places=9)
        self.assertAlmostEqual(18.5, out['background_displacement'][0], places=9)
        self.assertAlmostEqual(-9.25, out['background_displacement'][1], places=9)
        self.assertAlmostEqual(-18.5, out['relative_displacement'][0], places=9)
        self.assertAlmostEqual(9.25, out['relative_displacement'][1], places=9)

    def test_pure_rotation_around_center_has_zero_relative_displacement(self):
        center = (480.0, 320.0)
        M = cv2.getRotationMatrix2D(center, angle=12.5, scale=1.0)
        out = compensate_affine_motion(M, reference_center=center)
        self.assertAlmostEqual(0.0, out['relative_displacement'][0], places=9)
        self.assertAlmostEqual(0.0, out['relative_displacement'][1], places=9)
        self.assertAlmostEqual(1.0, out['scale_x'], places=9)
        self.assertAlmostEqual(1.0, out['scale_y'], places=9)
        self.assertAlmostEqual(-12.5, out['rotation_deg'], places=6)

    def test_scaled_rotation_uses_exact_c_minus_Ac_with_scale_factor(self):
        """A = s * R: center compensation MUST be c - s*R*c, never omitting s."""
        center = np.array([480.0, 374.0], dtype=np.float64)
        s = 1.08
        theta = math.radians(7.0)
        R = np.array([
            [math.cos(theta), -math.sin(theta)],
            [math.sin(theta), math.cos(theta)],
        ], dtype=np.float64)
        A = s * R
        true_bg_disp = np.array([12.0, -7.5], dtype=np.float64)
        M = _build_centered_affine(A, center, bg_disp=true_bg_disp)

        out = compensate_affine_motion(M, reference_center=tuple(center))
        expected_comp = center - (A @ center)
        wrong_comp_no_scale = center - (R @ center)

        # Confirm omitting s would cause a large (>30 px) error here
        self.assertGreater(np.linalg.norm(expected_comp - wrong_comp_no_scale), 30.0)

        self.assertAlmostEqual(expected_comp[0], out['center_compensation'][0], places=9)
        self.assertAlmostEqual(expected_comp[1], out['center_compensation'][1], places=9)
        self.assertAlmostEqual(-true_bg_disp[0], out['relative_displacement'][0], places=9)
        self.assertAlmostEqual(-true_bg_disp[1], out['relative_displacement'][1], places=9)
        self.assertAlmostEqual(s, out['scale_x'], places=9)
        self.assertAlmostEqual(s, out['scale_y'], places=9)

    def test_general_affine_with_anisotropic_scale_and_shear(self):
        center = np.array([480.0, 270.0], dtype=np.float64)
        theta = math.radians(-6.0)
        R = np.array([
            [math.cos(theta), -math.sin(theta)],
            [math.sin(theta), math.cos(theta)],
        ], dtype=np.float64)
        S = np.array([[1.07, 0.0], [0.0, 0.94]], dtype=np.float64)
        Sh = np.array([[1.0, 0.08], [0.0, 1.0]], dtype=np.float64)
        A = R @ S @ Sh
        true_bg_disp = np.array([-15.2, 8.6], dtype=np.float64)
        M = _build_centered_affine(A, center, bg_disp=true_bg_disp)

        out = compensate_affine_motion(M, reference_center=tuple(center))
        expected_comp = center - (A @ center)
        self.assertAlmostEqual(expected_comp[0], out['center_compensation'][0], places=9)
        self.assertAlmostEqual(expected_comp[1], out['center_compensation'][1], places=9)
        self.assertAlmostEqual(-true_bg_disp[0], out['relative_displacement'][0], places=9)
        self.assertAlmostEqual(-true_bg_disp[1], out['relative_displacement'][1], places=9)
        self.assertNotAlmostEqual(out['scale_x'], out['scale_y'], places=2)
        self.assertGreater(abs(out['shear']), 0.05)

    def test_point_prediction_and_inverse_roundtrip(self):
        A = np.array([[1.05, 0.06], [-0.04, 0.96]], dtype=np.float64)
        M = _build_centered_affine(A, DEFAULT_CENTER, bg_disp=(10.0, -5.0))
        p_prev = (310.0, 220.0)
        p_static = predict_static_point(p_prev, M)
        residual_static = compensate_point_motion(p_prev, p_static, M)
        self.assertAlmostEqual(0.0, residual_static[0], places=9)
        self.assertAlmostEqual(0.0, residual_static[1], places=9)

        # Object moved (+4, -3) on top of camera motion
        p_moved = (p_static[0] + 4.0, p_static[1] - 3.0)
        residual_moved = compensate_point_motion(p_prev, p_moved, M)
        self.assertAlmostEqual(4.0, residual_moved[0], places=9)
        self.assertAlmostEqual(-3.0, residual_moved[1], places=9)

        recovered = invert_affine_point(p_static, M)
        self.assertAlmostEqual(p_prev[0], recovered[0], places=9)
        self.assertAlmostEqual(p_prev[1], recovered[1], places=9)


class ImageEstimationTest(unittest.TestCase):
    """End-to-end offline image estimation with cv2.warpAffine ground truth."""

    @classmethod
    def setUpClass(cls):
        cls.base = _make_textured_frame(seed=101)
        cls.center = (480.0, 270.0)
        # Use full-frame mask so synthetic landmarks across the frame are available
        cls.mask = np.full((540, 960), 255, dtype=np.uint8)

    def test_image_pure_translation(self):
        M_true = np.array([[1.0, 0.0, 22.0], [0.0, 1.0, -14.0]], dtype=np.float64)
        warped = cv2.warpAffine(self.base, M_true, (960, 540), flags=cv2.INTER_LINEAR)
        res = estimate_camera_motion(self.base, warped, reference_center=self.center, mask=self.mask)
        self.assertTrue(res.ok, res.reason)
        self.assertFalse(res.degraded)
        self.assertEqual('relative_displacement', res.coordinate_mode)
        self.assertLess(math.dist(res.relative_displacement, (-22.0, 14.0)), 1.5)

    def test_image_pure_rotation(self):
        M_true = cv2.getRotationMatrix2D(self.center, angle=5.0, scale=1.0)
        warped = cv2.warpAffine(self.base, M_true, (960, 540), flags=cv2.INTER_LINEAR)
        res = estimate_camera_motion(self.base, warped, reference_center=self.center, mask=self.mask)
        self.assertTrue(res.ok, res.reason)
        self.assertLess(math.hypot(*res.relative_displacement), 1.5)
        self.assertAlmostEqual(-5.0, res.rotation_deg, delta=0.5)

    def test_image_scaled_rotation_with_translation(self):
        s = 1.06
        theta = math.radians(4.0)
        R = np.array([
            [math.cos(theta), -math.sin(theta)],
            [math.sin(theta), math.cos(theta)],
        ], dtype=np.float64)
        M_true = _build_centered_affine(s * R, self.center, bg_disp=(15.0, -10.0))
        warped = cv2.warpAffine(self.base, M_true, (960, 540), flags=cv2.INTER_LINEAR)
        res = estimate_camera_motion(self.base, warped, reference_center=self.center, mask=self.mask)
        self.assertTrue(res.ok, res.reason)
        self.assertLess(math.dist(res.relative_displacement, (-15.0, 10.0)), 2.0)
        self.assertAlmostEqual(s, res.scale_x, delta=0.02)
        self.assertAlmostEqual(s, res.scale_y, delta=0.02)

    def test_image_general_affine_with_shear(self):
        theta = math.radians(-3.5)
        R = np.array([
            [math.cos(theta), -math.sin(theta)],
            [math.sin(theta), math.cos(theta)],
        ], dtype=np.float64)
        A = R @ np.array([[1.05, 0.05], [0.0, 0.96]], dtype=np.float64)
        M_true = _build_centered_affine(A, self.center, bg_disp=(-18.0, 11.0))
        warped = cv2.warpAffine(self.base, M_true, (960, 540), flags=cv2.INTER_LINEAR)
        res = estimate_camera_motion(self.base, warped, reference_center=self.center, mask=self.mask)
        self.assertTrue(res.ok, res.reason)
        self.assertLess(math.dist(res.relative_displacement, (18.0, -11.0)), 2.5)
        self.assertGreater(abs(res.shear), 0.02)

    def test_real_world_image_warped_with_default_hud_mask(self):
        world_path = ROOT / 'tests' / 'images' / 'world.png'
        img = cv2.imread(str(world_path))
        self.assertIsNotNone(img)
        img960 = cv2.resize(img, (960, 540), interpolation=cv2.INTER_AREA)
        s = 1.04
        theta = math.radians(2.5)
        R = np.array([
            [math.cos(theta), -math.sin(theta)],
            [math.sin(theta), math.cos(theta)],
        ], dtype=np.float64)
        M_true = _build_centered_affine(s * R, (480.0, 360.0), bg_disp=(14.0, -6.0))
        warped = cv2.warpAffine(img960, M_true, (960, 540), flags=cv2.INTER_LINEAR)
        res = estimate_camera_motion(img960, warped, reference_center=(480.0, 360.0))
        self.assertTrue(res.ok, res.reason)
        self.assertLess(math.dist(res.relative_displacement, (-14.0, 6.0)), 2.5)


class DegradationTest(unittest.TestCase):
    """Safe fallback when keypoints are insufficient or matching degenerates."""

    def test_empty_or_none_frame_degrades_safely(self):
        res = estimate_camera_motion(None, np.zeros((540, 960, 3), dtype=np.uint8))
        self.assertFalse(res.ok)
        self.assertTrue(res.degraded)
        self.assertEqual('empty_frame', res.reason)
        self.assertEqual((0.0, 0.0), res.relative_displacement)

    def test_textureless_frames_degrade_safely(self):
        blank1 = np.full((540, 960, 3), 120, dtype=np.uint8)
        blank2 = np.full((540, 960, 3), 125, dtype=np.uint8)
        res = estimate_camera_motion(blank1, blank2)
        self.assertFalse(res.ok)
        self.assertTrue(res.degraded)
        self.assertEqual('insufficient_keypoints', res.reason)
        self.assertEqual((0.0, 0.0), res.relative_displacement)

    def test_unrelated_scenes_degrade_safely(self):
        f1 = _make_textured_frame(seed=1)
        f2 = _make_textured_frame(seed=999)
        res = estimate_camera_motion(f1, f2)
        self.assertFalse(res.ok)
        self.assertTrue(res.degraded)
        self.assertEqual((0.0, 0.0), res.relative_displacement)
        self.assertIn(res.reason, (
            'insufficient_matches', 'low_inliers', 'affine_estimation_failed',
            'degenerate_determinant', 'extreme_scale_or_shear', 'ill_conditioned_affine',
            'excessive_displacement',
        ))

    def test_degenerate_affine_matrix_rejected(self):
        singular = np.array([[1.0, 2.0, 0.0], [2.0, 4.0, 0.0]])
        ok, reason = is_affine_well_conditioned(singular)
        self.assertFalse(ok)
        self.assertEqual('degenerate_determinant', reason)

        flipped = np.array([[-1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
        ok, _ = is_affine_well_conditioned(flipped)
        self.assertFalse(ok)

        extreme_shear = np.array([[1.0, 5.0, 0.0], [0.0, 1.0, 0.0]])
        ok, _ = is_affine_well_conditioned(extreme_shear)
        self.assertFalse(ok)

        self.assertIsNone(invert_affine_point((10.0, 10.0), singular))

    def test_tracker_accumulates_relative_displacement_and_survives_degraded_step(self):
        base = _make_textured_frame(seed=7)
        mask = np.full((540, 960), 255, dtype=np.uint8)
        f1 = cv2.warpAffine(base, np.array([[1., 0., 10.], [0., 1., 0.]]), (960, 540))
        blank = np.zeros((540, 960, 3), dtype=np.uint8)

        tracker = RelativeMotionTracker(reference_center=(480.0, 270.0))
        self.assertEqual('relative_cumulative_displacement', tracker.coordinate_mode)
        r0 = tracker.update(base, mask=mask)
        self.assertTrue(r0.ok)
        r1 = tracker.update(f1, mask=mask)
        self.assertTrue(r1.ok)
        r2 = tracker.update(blank, mask=mask)
        self.assertTrue(r2.degraded)
        self.assertEqual(1, tracker.degraded_steps)
        # Degraded step adds (0, 0), preserving previous relative accumulation
        self.assertLess(math.dist(tracker.cumulative_displacement, (-10.0, 0.0)), 1.5)


if __name__ == '__main__':
    unittest.main(verbosity=2)
