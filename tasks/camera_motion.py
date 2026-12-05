"""Full 2x3 affine camera motion compensation (V3.1).

Coordinate & scope contract:
- All internal image coordinates follow the 960x540 convention.
- Outputs camera-motion-compensated **relative displacement** only
  (`coordinate_mode='relative_displacement'`). This module does NOT claim
  world absolute coordinates; world coordinate calibration is deferred to
  later phases.

Mathematical model:
Given a full 2x3 affine transform mapping static background points from frame
t-1 to frame t:

    p_t = M @ [p_{t-1}; 1] = A @ p_{t-1} + t

where A is a general 2x2 matrix (rotation, isotropic/anisotropic scale, shear)
and t is a 2x1 translation vector.

For a reference center c = (cx, cy)^T, a static background point at c moves to:

    c' = A @ c + t

The exact center compensation term is strictly:

    center_compensation = c - A @ c

For similarity transforms A = s * R (scaled rotation), A retains the scale
factor s so center_compensation = c - s * R @ c (never omitting s).

Therefore:
- Background displacement at c:
      bg_disp = c' - c = A @ c + t - c = t - (c - A @ c)
- Camera-motion-compensated relative displacement at c (opposite of static
  background flow):
      rel_disp = c - c' = (c - A @ c) - t
"""
from dataclasses import dataclass, field
import math
from typing import Optional, Tuple

import cv2
import numpy as np

from tasks.dust_vision import INTERNAL_H, INTERNAL_W, _hud_exclusion_mask

DEFAULT_CENTER = (INTERNAL_W / 2.0, INTERNAL_H / 2.0)
_ORB_CACHE = {}
_BF_MATCHER = None
_DEFAULT_BG_MASK_CACHE = {}


def _get_orb(n_features: int):
    orb = _ORB_CACHE.get(n_features)
    if orb is None:
        orb = cv2.ORB_create(nfeatures=n_features)
        _ORB_CACHE[n_features] = orb
    return orb


def _get_bf_matcher():
    global _BF_MATCHER
    if _BF_MATCHER is None:
        _BF_MATCHER = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=False)
    return _BF_MATCHER


@dataclass
class CameraMotionResult:
    """Result of two-frame camera motion compensation (relative displacement only)."""

    ok: bool
    degraded: bool
    reason: str
    relative_displacement: Tuple[float, float] = (0.0, 0.0)
    background_displacement: Tuple[float, float] = (0.0, 0.0)
    center_compensation: Tuple[float, float] = (0.0, 0.0)
    reference_center: Tuple[float, float] = DEFAULT_CENTER
    affine_matrix: Optional[np.ndarray] = None
    scale_x: float = 1.0
    scale_y: float = 1.0
    rotation_deg: float = 0.0
    shear: float = 0.0
    det_a: float = 1.0
    num_keypoints_prev: int = 0
    num_keypoints_curr: int = 0
    num_matches: int = 0
    num_inliers: int = 0
    inlier_ratio: float = 0.0
    confidence: float = 0.0
    coordinate_mode: str = 'relative_displacement'

    def to_dict(self):
        return {
            'ok': self.ok,
            'degraded': self.degraded,
            'reason': self.reason,
            'coordinate_mode': self.coordinate_mode,
            'relative_displacement': [round(self.relative_displacement[0], 4),
                                      round(self.relative_displacement[1], 4)],
            'background_displacement': [round(self.background_displacement[0], 4),
                                        round(self.background_displacement[1], 4)],
            'center_compensation': [round(self.center_compensation[0], 4),
                                    round(self.center_compensation[1], 4)],
            'reference_center': [round(self.reference_center[0], 2),
                                 round(self.reference_center[1], 2)],
            'affine_matrix': (
                [[round(float(v), 6) for v in row] for row in self.affine_matrix]
                if self.affine_matrix is not None else None
            ),
            'scale_x': round(self.scale_x, 6),
            'scale_y': round(self.scale_y, 6),
            'rotation_deg': round(self.rotation_deg, 4),
            'shear': round(self.shear, 6),
            'det_a': round(self.det_a, 6),
            'num_keypoints_prev': self.num_keypoints_prev,
            'num_keypoints_curr': self.num_keypoints_curr,
            'num_matches': self.num_matches,
            'num_inliers': self.num_inliers,
            'inlier_ratio': round(self.inlier_ratio, 4),
            'confidence': round(self.confidence, 4),
        }


def decompose_affine_linear(A):
    """Decompose 2x2 linear part A into (scale_x, scale_y, rotation_deg, shear, det_a)."""
    A = np.asarray(A, dtype=np.float64)
    if A.shape != (2, 2):
        raise ValueError(f'Expected 2x2 matrix, got {A.shape}')
    a00, a01 = float(A[0, 0]), float(A[0, 1])
    a10, a11 = float(A[1, 0]), float(A[1, 1])
    det_a = a00 * a11 - a01 * a10
    sx = math.hypot(a00, a10)
    rot_rad = math.atan2(a10, a00)
    if sx > 1e-12:
        # Project second column onto first column unit vector for shear
        u0, u1 = a00 / sx, a10 / sx
        shear_proj = a01 * u0 + a11 * u1
        # Orthogonal component gives scale_y (signed by det)
        ortho_x = a01 - shear_proj * u0
        ortho_y = a11 - shear_proj * u1
        sy = math.hypot(ortho_x, ortho_y)
        if det_a < 0:
            sy = -sy
        shear = shear_proj / sx
    else:
        sy = math.hypot(a01, a11)
        shear = 0.0
    return sx, sy, math.degrees(rot_rad), shear, det_a


def is_affine_well_conditioned(
    affine_matrix,
    min_det=0.25,
    max_det=4.0,
    min_sv=0.5,
    max_sv=2.0,
    max_cond=3.0,
):
    """Validate that a 2x3 affine matrix is finite, non-degenerate, and physically plausible."""
    if affine_matrix is None:
        return False, 'affine_matrix_none'
    M = np.asarray(affine_matrix, dtype=np.float64)
    if M.shape != (2, 3) or not np.all(np.isfinite(M)):
        return False, 'affine_non_finite'
    A = M[:, :2]
    det_a = float(np.linalg.det(A))
    if det_a <= min_det or det_a >= max_det:
        return False, 'degenerate_determinant'
    sv = np.linalg.svd(A, compute_uv=False)
    if sv[-1] < min_sv or sv[0] > max_sv:
        return False, 'extreme_scale_or_shear'
    cond = float(sv[0] / max(sv[-1], 1e-12))
    if cond > max_cond:
        return False, 'ill_conditioned_affine'
    return True, 'ok'


def compensate_affine_motion(affine_matrix, reference_center=DEFAULT_CENTER):
    """Compute center-compensated relative displacement from a full 2x3 affine matrix.

    Strictly computes:
        center_comp = c - A @ c
        bg_disp     = t - (c - A @ c) = A @ c + t - c
        rel_disp    = (c - A @ c) - t = c - (A @ c + t)

    For A = s * R, A includes the scale factor s, so center_comp = c - s * R @ c.

    Returns:
        dict with 'relative_displacement', 'background_displacement',
        'center_compensation', and linear decomposition fields.
    """
    M = np.asarray(affine_matrix, dtype=np.float64)
    if M.shape != (2, 3) or not np.all(np.isfinite(M)):
        raise ValueError('affine_matrix must be a finite 2x3 array')
    A = M[:, :2]
    t = M[:, 2]
    c = np.asarray(reference_center, dtype=np.float64).reshape(2)

    # Exact center compensation c - A @ c (preserves scale s in A = s * R)
    center_comp = c - (A @ c)
    bg_disp = t - center_comp
    rel_disp = center_comp - t

    sx, sy, rot_deg, shear, det_a = decompose_affine_linear(A)
    return {
        'relative_displacement': (float(rel_disp[0]), float(rel_disp[1])),
        'background_displacement': (float(bg_disp[0]), float(bg_disp[1])),
        'center_compensation': (float(center_comp[0]), float(center_comp[1])),
        'reference_center': (float(c[0]), float(c[1])),
        'scale_x': sx,
        'scale_y': sy,
        'rotation_deg': rot_deg,
        'shear': shear,
        'det_a': det_a,
        'coordinate_mode': 'relative_displacement',
    }


def predict_static_point(point_prev, affine_matrix):
    """Predict where a static background point in frame t-1 appears in frame t."""
    M = np.asarray(affine_matrix, dtype=np.float64)
    p = np.asarray(point_prev, dtype=np.float64).reshape(2)
    pred = (M[:, :2] @ p) + M[:, 2]
    return (float(pred[0]), float(pred[1]))


def compensate_point_motion(point_prev, point_curr, affine_matrix):
    """Return residual object displacement (p_curr - (A @ p_prev + t)) after camera compensation."""
    pred = predict_static_point(point_prev, affine_matrix)
    return (float(point_curr[0]) - pred[0], float(point_curr[1]) - pred[1])


def invert_affine_point(point_curr, affine_matrix, eps=1e-9):
    """Map a point from frame t back to frame t-1 coordinates using A^{-1}(p_t - t)."""
    M = np.asarray(affine_matrix, dtype=np.float64)
    A = M[:, :2]
    t = M[:, 2]
    if abs(float(np.linalg.det(A))) < eps:
        return None
    p = np.asarray(point_curr, dtype=np.float64).reshape(2)
    prev = np.linalg.solve(A, p - t)
    return (float(prev[0]), float(prev[1]))


def build_background_mask(shape=(INTERNAL_H, INTERNAL_W), exclude_center_box=(415, 175, 555, 440)):
    """Build a static-background feature mask excluding HUD and central player avatar."""
    mask = _hud_exclusion_mask(shape)
    if exclude_center_box is not None:
        x0, y0, x1, y1 = exclude_center_box
        mask[max(0, y0):min(shape[0], y1), max(0, x0):min(shape[1], x1)] = 0
    return mask


def _to_internal_gray(frame):
    if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
        return None
    if frame.ndim == 3:
        resized = cv2.resize(frame, (INTERNAL_W, INTERNAL_H), interpolation=cv2.INTER_AREA)
        return cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
    if frame.ndim == 2:
        return cv2.resize(frame, (INTERNAL_W, INTERNAL_H), interpolation=cv2.INTER_AREA)
    return None


def estimate_camera_motion(
    prev_frame,
    curr_frame,
    reference_center=DEFAULT_CENTER,
    mask=None,
    n_features=500,
    ratio_thresh=0.75,
    ransac_reproj_thresh=3.0,
    min_keypoints=12,
    min_matches=8,
    min_inliers=6,
    min_inlier_ratio=0.35,
    max_displacement=300.0,
    work_scale=0.5,
):
    """Estimate full 2x3 affine camera motion between two frames and return relative displacement.

    V3.3.1 性能优化：在 `work_scale`（默认 0.5，即 480x270）上提取 ORB 与估计完整 2x3 仿射矩阵，
    再按精确几何关系 `M_full = [A | t / work_scale]` 还原至 960x540 坐标系，严格保持完整仿射
    矩阵与 `c - A @ c` 中心补偿公式不变。

    Safe degradation:
    When frames are empty, textureless, keypoints/matches are insufficient, or
    RANSAC produces a degenerate/unreliable affine matrix, returns a degraded
    CameraMotionResult with relative_displacement=(0.0, 0.0), ok=False,
    degraded=True, and a descriptive `reason`.
    """
    ref_c = (float(reference_center[0]), float(reference_center[1]))
    g1 = _to_internal_gray(prev_frame)
    g2 = _to_internal_gray(curr_frame)
    if g1 is None or g2 is None:
        return CameraMotionResult(
            ok=False, degraded=True, reason='empty_frame', reference_center=ref_c
        )

    scale = float(work_scale) if (0.25 <= float(work_scale) <= 1.0) else 1.0
    if mask is None:
        bg_mask = _DEFAULT_BG_MASK_CACHE.get(scale)
        if bg_mask is None:
            full_mask = build_background_mask((INTERNAL_H, INTERNAL_W))
            if scale < 1.0:
                bg_mask = cv2.resize(
                    full_mask,
                    (int(round(INTERNAL_W * scale)), int(round(INTERNAL_H * scale))),
                    interpolation=cv2.INTER_NEAREST,
                )
            else:
                bg_mask = full_mask
            _DEFAULT_BG_MASK_CACHE[scale] = bg_mask
    else:
        bg_mask = (
            cv2.resize(
                mask,
                (int(round(INTERNAL_W * scale)), int(round(INTERNAL_H * scale))),
                interpolation=cv2.INTER_NEAREST,
            )
            if scale < 1.0 else mask
        )

    if scale < 1.0:
        w_s, h_s = int(round(INTERNAL_W * scale)), int(round(INTERNAL_H * scale))
        g1_w = cv2.resize(g1, (w_s, h_s), interpolation=cv2.INTER_AREA)
        g2_w = cv2.resize(g2, (w_s, h_s), interpolation=cv2.INTER_AREA)
    else:
        g1_w, g2_w = g1, g2

    orb = _get_orb(n_features)
    kp1, des1 = orb.detectAndCompute(g1_w, bg_mask)
    kp2, des2 = orb.detectAndCompute(g2_w, bg_mask)
    n_kp1 = len(kp1) if kp1 is not None else 0
    n_kp2 = len(kp2) if kp2 is not None else 0

    if des1 is None or des2 is None or n_kp1 < min_keypoints or n_kp2 < min_keypoints:
        return CameraMotionResult(
            ok=False,
            degraded=True,
            reason='insufficient_keypoints',
            reference_center=ref_c,
            num_keypoints_prev=n_kp1,
            num_keypoints_curr=n_kp2,
        )

    matcher = _get_bf_matcher()
    knn = matcher.knnMatch(des1, des2, k=2)
    good = []
    for pair in knn:
        if len(pair) == 2:
            m, n = pair
            if m.distance < ratio_thresh * n.distance:
                good.append(m)

    if len(good) < min_matches:
        return CameraMotionResult(
            ok=False,
            degraded=True,
            reason='insufficient_matches',
            reference_center=ref_c,
            num_keypoints_prev=n_kp1,
            num_keypoints_curr=n_kp2,
            num_matches=len(good),
        )

    pts1 = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    pts2 = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)

    # Check spatial spread of matched points to avoid collinear/point degeneracy
    if float(np.std(pts1[:, 0, 0])) < 2.0 * scale and float(np.std(pts1[:, 0, 1])) < 2.0 * scale:
        return CameraMotionResult(
            ok=False,
            degraded=True,
            reason='degenerate_keypoint_distribution',
            reference_center=ref_c,
            num_keypoints_prev=n_kp1,
            num_keypoints_curr=n_kp2,
            num_matches=len(good),
        )

    M, inliers = cv2.estimateAffine2D(
        pts1,
        pts2,
        method=cv2.RANSAC,
        ransacReprojThreshold=max(1.5, ransac_reproj_thresh * scale),
        maxIters=2000,
        confidence=0.99,
    )

    if M is None or inliers is None:
        return CameraMotionResult(
            ok=False,
            degraded=True,
            reason='affine_estimation_failed',
            reference_center=ref_c,
            num_keypoints_prev=n_kp1,
            num_keypoints_curr=n_kp2,
            num_matches=len(good),
        )

    # 精确还原平移项到 960x540 坐标系（线性矩阵 A 与缩放无关，t_full = t_scaled / scale）
    M = np.asarray(M, dtype=np.float64)
    if scale < 1.0:
        M[:, 2] /= scale

    num_inliers = int(np.count_nonzero(inliers))
    inlier_ratio = num_inliers / float(len(good))
    if num_inliers < min_inliers or inlier_ratio < min_inlier_ratio:
        return CameraMotionResult(
            ok=False,
            degraded=True,
            reason='low_inliers',
            reference_center=ref_c,
            num_keypoints_prev=n_kp1,
            num_keypoints_curr=n_kp2,
            num_matches=len(good),
            num_inliers=num_inliers,
            inlier_ratio=inlier_ratio,
        )

    well_cond, cond_reason = is_affine_well_conditioned(M)
    if not well_cond:
        return CameraMotionResult(
            ok=False,
            degraded=True,
            reason=cond_reason,
            reference_center=ref_c,
            num_keypoints_prev=n_kp1,
            num_keypoints_curr=n_kp2,
            num_matches=len(good),
            num_inliers=num_inliers,
            inlier_ratio=inlier_ratio,
        )

    comp = compensate_affine_motion(M, reference_center=ref_c)
    rel_dx, rel_dy = comp['relative_displacement']
    if math.hypot(rel_dx, rel_dy) > max_displacement:
        return CameraMotionResult(
            ok=False,
            degraded=True,
            reason='excessive_displacement',
            reference_center=ref_c,
            num_keypoints_prev=n_kp1,
            num_keypoints_curr=n_kp2,
            num_matches=len(good),
            num_inliers=num_inliers,
            inlier_ratio=inlier_ratio,
        )

    confidence = min(1.0, inlier_ratio * min(1.0, num_inliers / 25.0))
    return CameraMotionResult(
        ok=True,
        degraded=False,
        reason='ok',
        relative_displacement=comp['relative_displacement'],
        background_displacement=comp['background_displacement'],
        center_compensation=comp['center_compensation'],
        reference_center=comp['reference_center'],
        affine_matrix=np.asarray(M, dtype=np.float64),
        scale_x=comp['scale_x'],
        scale_y=comp['scale_y'],
        rotation_deg=comp['rotation_deg'],
        shear=comp['shear'],
        det_a=comp['det_a'],
        num_keypoints_prev=n_kp1,
        num_keypoints_curr=n_kp2,
        num_matches=len(good),
        num_inliers=num_inliers,
        inlier_ratio=inlier_ratio,
        confidence=confidence,
        coordinate_mode='relative_displacement',
    )


@dataclass
class RelativeMotionTracker:
    """Accumulates camera-motion-compensated relative displacements over a frame sequence.

    Note: Tracks cumulative **relative** displacement only (`relative_cumulative_displacement`),
    NOT world absolute coordinates.
    """

    reference_center: Tuple[float, float] = DEFAULT_CENTER
    cumulative_dx: float = 0.0
    cumulative_dy: float = 0.0
    frames_processed: int = 0
    degraded_steps: int = 0
    coordinate_mode: str = 'relative_cumulative_displacement'
    _prev_frame: Optional[np.ndarray] = field(default=None, repr=False)

    def reset(self):
        self.cumulative_dx = 0.0
        self.cumulative_dy = 0.0
        self.frames_processed = 0
        self.degraded_steps = 0
        self._prev_frame = None

    def update(self, frame, reference_center=None, **kwargs):
        """Process next frame and return CameraMotionResult for the step."""
        ref_c = reference_center if reference_center is not None else self.reference_center
        if self._prev_frame is None:
            self._prev_frame = frame
            self.frames_processed = 1
            return CameraMotionResult(
                ok=True,
                degraded=False,
                reason='initial_frame',
                reference_center=(float(ref_c[0]), float(ref_c[1])),
                affine_matrix=np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float64),
                confidence=1.0,
            )
        result = estimate_camera_motion(self._prev_frame, frame, reference_center=ref_c, **kwargs)
        self._prev_frame = frame
        self.frames_processed += 1
        if result.ok:
            self.cumulative_dx += result.relative_displacement[0]
            self.cumulative_dy += result.relative_displacement[1]
        else:
            self.degraded_steps += 1
        return result

    @property
    def cumulative_displacement(self):
        return (self.cumulative_dx, self.cumulative_dy)
