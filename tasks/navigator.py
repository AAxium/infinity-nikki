"""通用跑图导航：先传送，再用小地图朝向闭环走路，每一步都用地图读数验收。

V3.2 升级：
- 接入 `tasks/dust_vision.py`（960×540 检测与脚底定位）与 `tasks/camera_motion.py`
  （完整 2×3 仿射相机运动补偿，严格保持「相对位移」口径，不声明世界绝对坐标）。
- 新增单目标拾取隔离状态机（`SingleTargetPickupTracker`）：
  1. 空间隔离：锁定目标与最近邻候选目标保持最小安全间距，防止双目标串扰。
  2. 时序稳定性：经相机运动补偿对齐后连续多帧稳定存在，过滤单帧闪烁。
  3. 消失归因校验：结合相机旋转/相对位移、视野边界与角色遮挡框，区分「真拾取」与
     「移出视野 / 镜头剧烈旋转 / 被角色遮挡」。
  4. 安全降级：相机退化自动切入保守小步策略并限制连续退化次数；卡死先保守脱困，
     仍无进展则安全放弃，杜绝死循环。
"""
from dataclasses import dataclass, field
from enum import Enum
import json
import math
from pathlib import Path
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from tasks.camera_motion import (
    CameraMotionResult,
    estimate_camera_motion,
    predict_static_point,
)
from tasks.dust_vision import (
    INTERNAL_H,
    INTERNAL_W,
    _hud_exclusion_mask,
    detect_ground_targets,
    estimate_player_feet,
    minimap_heading,
    movement_direction,
)

# 兼容离线无 ok-script 环境：优先从 stardust_route 导入，缺失时保留内置常量
try:
    from tasks.stardust_route import player_arrow, STATIONS
except ImportError:  # pragma: no cover - 仅在无 ok 依赖的纯离线精简环境触发
    STATIONS = {
        '海滩': (225, 104), '主岛': (145, 2), '晶簇之谷': (-151, -208),
        '繁星之滨': (62, -181), '无界枢纽': (-283, 24),
    }

    def player_arrow(frame):  # type: ignore[misc]
        raise RuntimeError('当前环境缺少 ok-script，无法调用 stardust_route.player_arrow')

MAP = dict(x=0, y=0, to_x=.2, to_y=.10)
CARD = dict(x=.08, y=.71, to_x=.49, to_y=.80)
ZOOM_OUT = (.033, .962)
DEFAULT_NAV_PARAMS_PATH = Path(__file__).resolve().parents[1] / 'configs' / 'v34_nav_params.json'

MAP_OPEN_REASON_LABELS: Dict[str, str] = {
    'arrival_confirm': '到达确认',
    'motion_degraded': '退化兜底',
    'blind_limit': '盲走上限',
    'anomaly_recovery': '异常恢复',
}


@dataclass
class MapOpenPolicyConfig:
    """V3.4.1 跑图低频开地图策略配置（事件驱动 + 冷却节拍 + 相对位移航位推算）。"""

    enabled: bool = True
    min_cooldown_s: float = 6.0
    min_verify_disp_map_px: float = 10.0
    arrival_verify_radius_map_px: float = 9.0
    max_blind_steps: int = 4
    max_blind_distance_map_px: float = 42.0
    max_motion_degraded_streak: int = 2
    yaw_drift_warn_deg: float = 48.0
    map_px_per_walk_sec: float = 4.5
    screen_to_map_scale: float = 0.052
    screen_motion_blend: float = 0.35

    @classmethod
    def from_json(cls, path: Optional[Path] = None) -> 'MapOpenPolicyConfig':
        cfg_path = Path(path) if path is not None else DEFAULT_NAV_PARAMS_PATH
        if not cfg_path.is_file():
            return cls()
        try:
            raw = json.loads(cfg_path.read_text(encoding='utf-8'))
            sec = raw.get('map_open_policy')
            if isinstance(sec, dict):
                valid = {k: v for k, v in sec.items() if k in cls.__dataclass_fields__}
                return cls(**valid)
        except Exception:
            pass
        return cls()

    def to_dict(self) -> Dict[str, Any]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


@dataclass
class MapOpenTelemetry:
    """单条路线开地图次数、间隔与四分类原因观测器。"""

    events: List[Dict[str, Any]] = field(default_factory=list)
    teleport_opens: int = 0

    def reset(self):
        self.events.clear()
        self.teleport_opens = 0

    def record_open(self, reason: str, timestamp: float, is_teleport: bool = False):
        if is_teleport:
            self.teleport_opens += 1
            return
        norm_reason = reason if reason in MAP_OPEN_REASON_LABELS else 'anomaly_recovery'
        self.events.append({
            'timestamp': float(timestamp),
            'reason': norm_reason,
            'reason_zh': MAP_OPEN_REASON_LABELS[norm_reason],
        })

    def last_open_timestamp(self) -> Optional[float]:
        return self.events[-1]['timestamp'] if self.events else None

    def summary(self, total_elapsed_s: Optional[float] = None) -> Dict[str, Any]:
        counts = {k: 0 for k in MAP_OPEN_REASON_LABELS}
        for ev in self.events:
            counts[ev['reason']] = counts.get(ev['reason'], 0) + 1
        counts_zh = {MAP_OPEN_REASON_LABELS[k]: counts[k] for k in MAP_OPEN_REASON_LABELS}
        n = len(self.events)
        intervals: List[float] = []
        for a, b in zip(self.events, self.events[1:]):
            intervals.append(max(0.0, b['timestamp'] - a['timestamp']))
        if intervals:
            avg_interval = round(sum(intervals) / len(intervals), 3)
        elif n == 1 and total_elapsed_s is not None and total_elapsed_s > 0:
            avg_interval = round(float(total_elapsed_s), 3)
        else:
            avg_interval = None
        return {
            'total_map_opens': n,
            'teleport_map_opens': self.teleport_opens,
            'total_map_opens_including_teleport': n + self.teleport_opens,
            'avg_open_interval_s': avg_interval,
            'reasons': counts,
            'reasons_zh': counts_zh,
            'events': list(self.events),
        }


def evaluate_map_open_decision(
    policy: MapOpenPolicyConfig,
    *,
    has_known_pos: bool,
    pos_is_exact: bool,
    est_distance: float,
    tolerance: float,
    blind_steps: int,
    blind_disp_map_px: float,
    elapsed_since_open_s: float,
    motion_degraded_streak: int,
    anomaly_detected: bool = False,
) -> Tuple[bool, Optional[str]]:
    """根据 V3.4.1 事件驱动 + 冷却节拍规则决定当前步是否需要打开大地图校核。"""
    if not policy.enabled:
        return True, 'anomaly_recovery'
    if not has_known_pos:
        return True, 'anomaly_recovery'

    # 已知精确坐标且已在容差内：无需再开地图即可直接判定到达
    if pos_is_exact and est_distance <= float(tolerance):
        return False, None

    # 条件 1：航位推算距离接近当前路点 -> 开地图做精确到达确认
    verify_r = max(float(tolerance), float(policy.arrival_verify_radius_map_px))
    if not pos_is_exact and est_distance <= verify_r:
        return True, 'arrival_confirm'

    # 条件 3b：触发卡死、朝向丢失或显著偏航告警 -> 异常恢复开图校核
    if anomaly_detected:
        return True, 'anomaly_recovery'

    # 冷却节拍与最小累计位移门控：未达阈值禁止重复周期性开图
    if elapsed_since_open_s < policy.min_cooldown_s or blind_disp_map_px < policy.min_verify_disp_map_px:
        return False, None

    # 条件 2：camera_motion 连续退化超过阈值 -> 退化兜底开图校核
    if motion_degraded_streak >= policy.max_motion_degraded_streak:
        return True, 'motion_degraded'

    # 条件 3a：长距离直行达到最大盲走步数或最大盲走距离上限 -> 盲走上限开图校核
    if blind_steps >= policy.max_blind_steps or blind_disp_map_px >= policy.max_blind_distance_map_px:
        return True, 'blind_limit'

    return False, None


def quantized_map_unit_vector(side: float, front: float, heading) -> Tuple[float, float]:
    """由 WASD 8 向按键量化规则与小地图朝向角还原地图坐标系单位行进方向。"""
    mag = max(abs(front), abs(side), 0.01)
    kf = (1.0 if front > 0 else -1.0) if abs(front) >= mag * 0.42 else 0.0
    ks = (1.0 if side > 0 else -1.0) if abs(side) >= mag * 0.42 else 0.0
    kn = math.hypot(ks, kf)
    if kn < 1e-6:
        return 0.0, 0.0
    ks /= kn
    kf /= kn
    hx, hy = float(heading[0]), float(heading[1])
    hn = max(1e-6, math.hypot(hx, hy))
    hx /= hn
    hy /= hn
    return kf * hx - ks * hy, kf * hy + ks * hx


class PickupState(str, Enum):
    """单目标拾取隔离状态机状态。"""

    IDLE = 'IDLE'
    ACQUIRING = 'ACQUIRING'
    LOCKED = 'LOCKED'
    APPROACHING = 'APPROACHING'
    VERIFYING_PICKUP = 'VERIFYING_PICKUP'
    PICKED = 'PICKED'
    ABORTED = 'ABORTED'


@dataclass
class PickupIsolationConfig:
    """单目标拾取隔离与退化保护参数（全部采用 960×540 内部坐标像素）。"""

    # 1. 空间隔离：锁定目标与最近邻其他候选目标的最小间距
    min_isolation_dist: float = 45.0
    # 2. 时序稳定性：连续稳定观测帧数与帧间补偿后最大关联半径
    min_stable_frames: int = 3
    assoc_radius: float = 28.0
    # 3. 逼近与拾取消失归因校验（严禁仅凭单一距离阈值判拾取）
    approach_radius: float = 95.0
    pickup_approach_dist: float = 75.0
    confirm_disappear_frames: int = 2
    max_pickup_rotation_deg: float = 12.0
    max_pickup_displacement: float = 85.0
    fov_margin: float = 35.0
    avatar_pad: float = 6.0
    # 4. 退化与卡死安全降级
    max_degraded_steps: int = 3
    max_lost_frames: int = 3
    max_occluded_frames: int = 2
    max_stalled_steps: int = 3
    min_progress_px: float = 4.0
    min_motion_px: float = 2.5
    max_detour_attempts: int = 1
    conservative_duration_scale: float = 0.40
    conservative_max_duration: float = 0.45
    conservative_side_limit: float = 60.0
    normal_max_duration: float = 1.40
    normal_min_duration: float = 0.22
    side_gain: float = 0.68
    px_per_sec: float = 110.0

    @classmethod
    def from_nav_params(cls, params) -> 'PickupIsolationConfig':
        """从 V3.4 定型参数集构建隔离配置（避免参数散落硬编码）。"""
        return cls(
            min_isolation_dist=params.min_isolation_dist,
            min_stable_frames=params.min_stable_frames,
            assoc_radius=params.assoc_radius,
            approach_radius=params.approach_radius,
            pickup_approach_dist=params.pickup_approach_dist,
            confirm_disappear_frames=params.confirm_disappear_frames,
            max_pickup_rotation_deg=params.max_pickup_rotation_deg,
            max_pickup_displacement=params.max_pickup_displacement,
            fov_margin=params.fov_margin,
            max_degraded_steps=params.max_degraded_steps,
            max_stalled_steps=params.max_stalled_steps,
            max_detour_attempts=params.max_detour_attempts,
            conservative_duration_scale=params.conservative_duration_scale,
            conservative_max_duration=params.conservative_max_duration,
            conservative_side_limit=params.conservative_side_limit,
            normal_max_duration=params.max_step_duration,
            normal_min_duration=params.min_step_duration,
            side_gain=params.side_gain,
            px_per_sec=params.px_per_sec,
        )


@dataclass
class NavigationStepDecision:
    """单步导航/拾取隔离决策结果（仅使用相对位移口径）。"""

    state: PickupState
    action: str  # 'none' | 'walk' | 'detour' | 'done' | 'abort'
    side: float = 0.0
    front: float = 0.0
    duration: float = 0.0
    jump: bool = False
    conservative: bool = False
    locked_target: Optional[Tuple[float, float]] = None
    predicted_target: Optional[Tuple[float, float]] = None
    nearest_neighbor_dist: Optional[float] = None
    dist_to_feet: Optional[float] = None
    stable_frames: int = 0
    reason: str = ''
    motion_ok: bool = True
    motion_reason: str = 'initial_frame'
    relative_displacement: Tuple[float, float] = (0.0, 0.0)
    coordinate_mode: str = 'relative_displacement'


def is_in_safe_fov(point_xy, margin=35.0, hud_mask=None):
    """判断 960×540 坐标点是否处于有效可见视野内部（远离边界且非 HUD 遮挡区）。"""
    x, y = float(point_xy[0]), float(point_xy[1])
    if not (margin <= x <= INTERNAL_W - margin and max(78.0 + 4.0, margin) <= y <= min(455.0 - 4.0, INTERNAL_H - margin)):
        return False
    mask = hud_mask if hud_mask is not None else _hud_exclusion_mask((INTERNAL_H, INTERNAL_W))
    ix = max(0, min(INTERNAL_W - 1, int(round(x))))
    iy = max(0, min(INTERNAL_H - 1, int(round(y))))
    return bool(mask[iy, ix] > 0)


def is_point_occluded_by_avatar(point_xy, avatar_bbox, pad=6.0):
    """判断预测目标点是否落入角色身体/裙摆遮挡框内。"""
    if avatar_bbox is None:
        return False
    ax, ay, aw, ah = avatar_bbox
    x, y = float(point_xy[0]), float(point_xy[1])
    return (ax - pad <= x <= ax + aw + pad) and (ay - pad <= y <= ay + ah + pad)


def nearest_neighbor_distance(target_xy, candidates, skip_index=None):
    """计算目标点到其他候选目标的最小欧氏距离；无其他候选时返回 inf。"""
    best = math.inf
    for idx, cand in enumerate(candidates):
        if skip_index is not None and idx == skip_index:
            continue
        d = math.dist(target_xy, cand)
        if d < best:
            best = d
    return best


def compute_walk_command(target_xy, feet_xy, cfg: PickupIsolationConfig, conservative=False):
    """由目标与脚底的相对向量计算 (side, front, duration) 行走指令。"""
    raw_side = (float(target_xy[0]) - float(feet_xy[0])) * cfg.side_gain
    raw_front = float(feet_xy[1]) - float(target_xy[1])
    speed = max(20.0, float(cfg.px_per_sec))
    if conservative:
        side = max(-cfg.conservative_side_limit, min(cfg.conservative_side_limit, raw_side * 0.6))
        front = max(-80.0, min(80.0, raw_front * 0.6))
        base_dur = math.hypot(side, front) / speed
        duration = min(cfg.conservative_max_duration, max(0.18, base_dur * cfg.conservative_duration_scale))
        return side, front, duration
    base_dur = math.hypot(raw_side, raw_front) / speed
    duration = min(cfg.normal_max_duration, max(cfg.normal_min_duration, base_dur))
    return raw_side, raw_front, duration


class SingleTargetPickupTracker:
    """基于相机运动补偿（相对位移）的单目标拾取隔离状态机。

    核心原则：
    - 严禁仅靠单一像素距离阈值（如 60px）判定拾取；
    - 必须同时满足：空间隔离 + 时序稳定 + 近身前提 + 消失归因校验（未退化、未剧烈旋转、
      预期位置在安全视野内、未被角色遮挡）；
    - 相机退化时自动切入保守降级策略，连续退化/卡死/丢失达到上限即安全放弃。
    """

    def __init__(self, config: Optional[PickupIsolationConfig] = None):
        self.cfg = config or PickupIsolationConfig()
        self._hud_mask = _hud_exclusion_mask((INTERNAL_H, INTERNAL_W))
        self.reset()

    def reset(self):
        self.state = PickupState.IDLE
        self.locked_pos: Optional[Tuple[float, float]] = None
        self.stable_frames: int = 0
        self.ever_approached: bool = False
        self.min_dist_to_feet: float = math.inf
        self.last_dist_to_feet: Optional[float] = None
        self.disappear_streak: int = 0
        self.lost_streak: int = 0
        self.occluded_streak: int = 0
        self.consecutive_degraded: int = 0
        self.stalled_streak: int = 0
        self.detour_count: int = 0
        self.cumulative_rel_disp: Tuple[float, float] = (0.0, 0.0)
        self.coordinate_mode: str = 'relative_displacement'
        self.history: List[NavigationStepDecision] = []

    def _finish(self, state: PickupState, action: str, reason: str, motion: Optional[CameraMotionResult],
                predicted: Optional[Tuple[float, float]] = None,
                nn_dist: Optional[float] = None,
                dist_feet: Optional[float] = None) -> NavigationStepDecision:
        self.state = state
        rel = motion.relative_displacement if motion is not None else (0.0, 0.0)
        dec = NavigationStepDecision(
            state=state,
            action=action,
            locked_target=self.locked_pos,
            predicted_target=predicted,
            nearest_neighbor_dist=nn_dist,
            dist_to_feet=dist_feet,
            stable_frames=self.stable_frames,
            reason=reason,
            motion_ok=(motion.ok if motion is not None else True),
            motion_reason=(motion.reason if motion is not None else 'initial_frame'),
            relative_displacement=rel,
            coordinate_mode='relative_displacement',
        )
        self.history.append(dec)
        return dec

    def _select_isolated_candidate(
        self,
        candidates: Sequence[Tuple[float, float]],
        feet_xy: Tuple[float, float],
    ) -> Tuple[Optional[int], float]:
        """按距脚底由近到远，选出满足空间隔离条件的最佳候选目标。"""
        if not candidates:
            return None, math.inf
        order = sorted(
            range(len(candidates)),
            key=lambda i: math.hypot((candidates[i][0] - feet_xy[0]) * 0.70, candidates[i][1] - feet_xy[1]),
        )
        best_nn = math.inf
        for idx in order:
            nn = nearest_neighbor_distance(candidates[idx], candidates, skip_index=idx)
            if idx == order[0]:
                best_nn = nn
            if nn >= self.cfg.min_isolation_dist:
                return idx, nn
        return None, best_nn

    def _associate_locked(
        self,
        predicted_xy: Tuple[float, float],
        candidates: Sequence[Tuple[float, float]],
        search_radius: float,
    ) -> Tuple[Optional[int], float]:
        """在相机补偿预测位置邻域内关联锁定目标。"""
        best_idx = None
        best_d = math.inf
        for idx, pt in enumerate(candidates):
            d = math.dist(predicted_xy, pt)
            if d <= search_radius and d < best_d:
                best_d = d
                best_idx = idx
        return best_idx, best_d

    def step(
        self,
        feet_xy: Tuple[float, float],
        candidates: Sequence[Tuple[float, float]],
        motion: Optional[CameraMotionResult] = None,
        avatar_bbox: Optional[Tuple[int, int, int, int]] = None,
    ) -> NavigationStepDecision:
        """推进单步状态机并返回导航/拾取决策。"""
        if self.state in (PickupState.PICKED, PickupState.ABORTED):
            return self._finish(self.state, 'done' if self.state == PickupState.PICKED else 'abort',
                                'already_terminal', motion)

        cands = [(float(p[0]), float(p[1])) for p in candidates]
        feet = (float(feet_xy[0]), float(feet_xy[1]))

        # 1. 相机运动补偿状态检查与相对位移累计
        motion_ok = True if motion is None else bool(motion.ok and not motion.degraded)
        rel_disp = (0.0, 0.0)
        if motion is not None:
            if motion_ok:
                self.consecutive_degraded = 0
                rel_disp = motion.relative_displacement
                self.cumulative_rel_disp = (
                    self.cumulative_rel_disp[0] + rel_disp[0],
                    self.cumulative_rel_disp[1] + rel_disp[1],
                )
            else:
                self.consecutive_degraded += 1
                if self.consecutive_degraded >= self.cfg.max_degraded_steps:
                    return self._finish(
                        PickupState.ABORTED, 'abort', 'camera_degraded_limit', motion
                    )

        conservative = not motion_ok

        # 2. IDLE 状态：寻找满足空间隔离的初始候选目标
        if self.state == PickupState.IDLE:
            if not cands:
                return self._finish(PickupState.IDLE, 'none', 'no_candidates', motion)
            idx, nn_dist = self._select_isolated_candidate(cands, feet)
            if idx is None:
                return self._finish(
                    PickupState.ABORTED, 'abort', 'isolation_violated', motion, nn_dist=nn_dist
                )
            self.locked_pos = cands[idx]
            self.stable_frames = 1
            self.last_dist_to_feet = math.dist(self.locked_pos, feet)
            self.min_dist_to_feet = min(self.min_dist_to_feet, self.last_dist_to_feet)
            if self.last_dist_to_feet <= self.cfg.pickup_approach_dist:
                self.ever_approached = True
            self.state = (
                PickupState.LOCKED if self.stable_frames >= self.cfg.min_stable_frames
                else PickupState.ACQUIRING
            )
            dec = NavigationStepDecision(
                state=self.state,
                action='none' if self.state == PickupState.ACQUIRING else 'walk',
                locked_target=self.locked_pos,
                predicted_target=self.locked_pos,
                nearest_neighbor_dist=nn_dist,
                dist_to_feet=self.last_dist_to_feet,
                stable_frames=self.stable_frames,
                conservative=conservative,
                reason='acquiring_target' if self.state == PickupState.ACQUIRING else 'locked',
                motion_ok=motion_ok,
                motion_reason=(motion.reason if motion is not None else 'initial_frame'),
                relative_displacement=rel_disp,
            )
            if dec.action == 'walk':
                dec.side, dec.front, dec.duration = compute_walk_command(
                    self.locked_pos, feet, self.cfg, conservative=conservative
                )
            self.history.append(dec)
            return dec

        # 3. 已有锁定目标：使用完整仿射矩阵预测其在当前帧的预期位置
        assert self.locked_pos is not None
        if motion is not None and motion_ok and motion.affine_matrix is not None:
            predicted = predict_static_point(self.locked_pos, motion.affine_matrix)
        else:
            predicted = self.locked_pos

        assoc_r = self.cfg.assoc_radius * (1.25 if conservative else 1.0)
        matched_idx, _ = self._associate_locked(predicted, cands, assoc_r)

        # 4. 目标在当前帧成功关联
        if matched_idx is not None:
            matched_pos = cands[matched_idx]
            nn_dist = nearest_neighbor_distance(matched_pos, cands, skip_index=matched_idx)
            # 空间隔离持续校验：若邻近目标闯入隔离区导致串扰，立即安全中止
            if nn_dist < self.cfg.min_isolation_dist:
                return self._finish(
                    PickupState.ABORTED, 'abort', 'isolation_violated_during_track',
                    motion, predicted=predicted, nn_dist=nn_dist,
                    dist_feet=math.dist(matched_pos, feet),
                )

            self.disappear_streak = 0
            self.lost_streak = 0
            self.occluded_streak = 0
            self.locked_pos = matched_pos
            self.stable_frames += 1

            dist_feet = math.dist(matched_pos, feet)
            self.min_dist_to_feet = min(self.min_dist_to_feet, dist_feet)
            if dist_feet <= self.cfg.pickup_approach_dist:
                self.ever_approached = True

            # 卡死检测：仅在已锁定开始行走后，结合距离收敛 + 补偿后相对位移模长判定
            if self.state in (PickupState.LOCKED, PickupState.APPROACHING) and self.last_dist_to_feet is not None:
                dist_progress = self.last_dist_to_feet - dist_feet
                motion_mag = math.hypot(*rel_disp) if motion_ok else math.inf
                if dist_progress < self.cfg.min_progress_px and motion_mag < self.cfg.min_motion_px:
                    self.stalled_streak += 1
                else:
                    self.stalled_streak = 0
            self.last_dist_to_feet = dist_feet

            # 触发卡死脱困或安全放弃
            if self.stalled_streak >= self.cfg.max_stalled_steps:
                if self.detour_count < self.cfg.max_detour_attempts:
                    self.detour_count += 1
                    self.stalled_streak = 0
                    side_dir = 45.0 if (self.detour_count % 2 == 1) else -45.0
                    dec = NavigationStepDecision(
                        state=self.state,
                        action='detour',
                        side=side_dir,
                        front=30.0,
                        duration=0.45 if conservative else 0.65,
                        jump=True,
                        conservative=conservative,
                        locked_target=self.locked_pos,
                        predicted_target=predicted,
                        nearest_neighbor_dist=nn_dist,
                        dist_to_feet=dist_feet,
                        stable_frames=self.stable_frames,
                        reason='stalled_detour',
                        motion_ok=motion_ok,
                        motion_reason=(motion.reason if motion is not None else 'ok'),
                        relative_displacement=rel_disp,
                    )
                    self.history.append(dec)
                    return dec
                return self._finish(
                    PickupState.ABORTED, 'abort', 'stalled', motion,
                    predicted=predicted, nn_dist=nn_dist, dist_feet=dist_feet,
                )

            # 更新状态并计算控制向量
            if self.stable_frames < self.cfg.min_stable_frames:
                self.state = PickupState.ACQUIRING
                action = 'none'
                side = front = duration = 0.0
                reason = 'acquiring_stability'
            else:
                self.state = (
                    PickupState.APPROACHING if dist_feet <= self.cfg.approach_radius
                    else PickupState.LOCKED
                )
                action = 'walk'
                side, front, duration = compute_walk_command(
                    self.locked_pos, feet, self.cfg, conservative=conservative
                )
                reason = 'conservative_approach' if conservative else 'tracking_approach'

            dec = NavigationStepDecision(
                state=self.state,
                action=action,
                side=side,
                front=front,
                duration=duration,
                conservative=conservative,
                locked_target=self.locked_pos,
                predicted_target=predicted,
                nearest_neighbor_dist=nn_dist,
                dist_to_feet=dist_feet,
                stable_frames=self.stable_frames,
                reason=reason,
                motion_ok=motion_ok,
                motion_reason=(motion.reason if motion is not None else 'ok'),
                relative_displacement=rel_disp,
            )
            self.history.append(dec)
            return dec

        # 5. 目标在当前帧未匹配到：执行严格的消失归因校验
        # (a) 尚未通过时序稳定性校验就消失 -> 单帧/偶发闪烁误检，直接放弃
        if self.stable_frames < self.cfg.min_stable_frames:
            return self._finish(
                PickupState.ABORTED, 'abort', 'unstable_target_flicker',
                motion, predicted=predicted,
            )

        # (b) 相机退化期间禁止判定已拾取 -> 保守等待或放弃
        if not motion_ok:
            self.lost_streak += 1
            if self.lost_streak >= self.cfg.max_lost_frames:
                return self._finish(
                    PickupState.ABORTED, 'abort', 'target_lost_during_degradation',
                    motion, predicted=predicted,
                )
            dec = NavigationStepDecision(
                state=self.state,
                action='none',
                conservative=True,
                locked_target=self.locked_pos,
                predicted_target=predicted,
                dist_to_feet=self.last_dist_to_feet,
                stable_frames=self.stable_frames,
                reason='wait_camera_recovery',
                motion_ok=False,
                motion_reason=(motion.reason if motion is not None else 'degraded'),
                relative_displacement=rel_disp,
            )
            self.history.append(dec)
            return dec

        # (c) 镜头剧烈旋转或大幅平移 -> 严禁误判拾取
        if motion is not None:
            if abs(motion.rotation_deg) > self.cfg.max_pickup_rotation_deg:
                return self._finish(
                    PickupState.ABORTED, 'abort', 'camera_rotation_too_large',
                    motion, predicted=predicted,
                )
            if math.hypot(*motion.relative_displacement) > self.cfg.max_pickup_displacement:
                return self._finish(
                    PickupState.ABORTED, 'abort', 'camera_displacement_too_large',
                    motion, predicted=predicted,
                )

        # (d) 预期位置移出有效视野或落入 HUD 遮挡区 -> 归因于移出视野，严禁判拾取
        if not is_in_safe_fov(predicted, margin=self.cfg.fov_margin, hud_mask=self._hud_mask):
            return self._finish(
                PickupState.ABORTED, 'abort', 'exited_fov',
                motion, predicted=predicted,
            )

        # (e) 预期位置落入角色身体/裙摆遮挡框 -> 归因于角色遮挡，严禁直接判拾取
        if is_point_occluded_by_avatar(predicted, avatar_bbox, pad=self.cfg.avatar_pad):
            self.occluded_streak += 1
            if self.occluded_streak >= self.cfg.max_occluded_frames:
                return self._finish(
                    PickupState.ABORTED, 'abort', 'occluded_by_avatar',
                    motion, predicted=predicted,
                )
            dec = NavigationStepDecision(
                state=self.state,
                action='none',
                conservative=True,
                locked_target=self.locked_pos,
                predicted_target=predicted,
                dist_to_feet=self.last_dist_to_feet,
                stable_frames=self.stable_frames,
                reason='occluded_wait',
                motion_ok=True,
                motion_reason=(motion.reason if motion is not None else 'ok'),
                relative_displacement=rel_disp,
            )
            self.history.append(dec)
            return dec

        # (f) 角色从未真正接近过目标就突然消失 -> 目标丢失/闪烁，严禁判拾取
        if not self.ever_approached:
            self.lost_streak += 1
            if self.lost_streak >= self.cfg.max_lost_frames:
                return self._finish(
                    PickupState.ABORTED, 'abort', 'target_lost_before_approach',
                    motion, predicted=predicted,
                )
            dec = NavigationStepDecision(
                state=self.state,
                action='none',
                locked_target=self.locked_pos,
                predicted_target=predicted,
                dist_to_feet=self.last_dist_to_feet,
                stable_frames=self.stable_frames,
                reason='target_temporarily_missing',
                motion_ok=True,
                motion_reason=(motion.reason if motion is not None else 'ok'),
                relative_displacement=rel_disp,
            )
            self.history.append(dec)
            return dec

        # (g) 全部隔离与归因条件均满足 -> 进入 VERIFYING_PICKUP，连续确认消失后判定 PICKED
        self.locked_pos = predicted
        self.disappear_streak += 1
        if self.disappear_streak >= self.cfg.confirm_disappear_frames:
            return self._finish(
                PickupState.PICKED, 'done', 'verified_isolated_pickup',
                motion, predicted=predicted, dist_feet=self.min_dist_to_feet,
            )
        self.state = PickupState.VERIFYING_PICKUP
        dec = NavigationStepDecision(
            state=self.state,
            action='none',
            locked_target=self.locked_pos,
            predicted_target=predicted,
            dist_to_feet=self.min_dist_to_feet,
            stable_frames=self.stable_frames,
            reason='verifying_pickup_disappearance',
            motion_ok=True,
            motion_reason=(motion.reason if motion is not None else 'ok'),
            relative_displacement=rel_disp,
        )
        self.history.append(dec)
        return dec


class Navigator:
    """把"地图传送 + 小地图朝向闭环"抽成可复用对象，供任意跑图任务调用。"""

    def __init__(self, task, region='星海', anchors=None,
                 map_policy: Optional[MapOpenPolicyConfig] = None,
                 clock: Callable[[], float] = time.monotonic):
        self.task = task
        self.region = region
        # anchors: {锚点名: (相对地名标签的 dx, dy)}，坐标系为 960x540 地图像素
        self.anchors = dict(anchors if anchors is not None else STATIONS)
        self.map_policy = map_policy or MapOpenPolicyConfig.from_json()
        self._clock = clock
        self.map_telemetry = MapOpenTelemetry()
        self._map_is_open: bool = False
        self._last_known_pos: Optional[Tuple[float, float]] = None
        self._pos_is_exact: bool = False
        self._last_open_ts: Optional[float] = None

    def reset_navigation_state(self):
        self.map_telemetry.reset()
        self._map_is_open = False
        self._last_known_pos = None
        self._pos_is_exact = False
        self._last_open_ts = None

    # ---------------- 地图读数 ----------------

    def open_map(self, reason: str = 'anomaly_recovery', is_teleport: bool = False):
        t = self.task
        already_open = self._map_is_open
        for _ in range(4):
            if t.read('^地图$', **MAP):
                if not already_open:
                    now = float(self._clock())
                    self._last_open_ts = now
                    self.map_telemetry.record_open(reason, now, is_teleport=is_teleport)
                self._map_is_open = True
                return
            if t.world_visible():
                already_open = False
                t.key('m', wait=1)
            else:
                t.sleep(.6)
        t.await_text('^地图$', timeout=5, **MAP)
        if not already_open:
            now = float(self._clock())
            self._last_open_ts = now
            self.map_telemetry.record_open(reason, now, is_teleport=is_teleport)
        self._map_is_open = True

    def close_map(self):
        t = self.task
        t.key('esc', wait=.8)
        self.await_world(15)
        self._map_is_open = False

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
        self._map_is_open = False
        if name in self.anchors:
            ax, ay = self.anchors[name]
            self._last_known_pos = (float(ax), float(ay))
            self._pos_is_exact = False
            if self._last_open_ts is None:
                self._last_open_ts = float(self._clock())

    # ---------------- 走路 ----------------

    def walk(self, sideways, forward, duration, jump=False, safety_guard=None, max_duration=None):
        """按住 WASD 走 duration 秒；sideways/forward 是相对朝向的分量。

        传入 `safety_guard` 时：
        - 发键前检查急停/失焦/超时；
        - 未传 `max_duration` 时强制钳位到 `safety_guard.clamp_duration(duration)`（近距拾取）；
          传入 `max_duration` 时按大世界赶路硬上限（<=3.5s）钳位；
        - 按键持续期间按 `poll_interval_s` 切片轮询熔断，一旦触发立即松键中止；
        - `finally` 保证全部移动键释放。
        """
        t = self.task
        if safety_guard is not None:
            ok, _ = safety_guard.check()
            if not ok:
                safety_guard.release_all_keys(t)
                return False
            if max_duration is None:
                duration = safety_guard.clamp_duration(duration)
            else:
                cap = max(0.1, min(float(max_duration), 3.5))
                duration = max(0.0, min(float(duration), cap))
        magnitude = max(abs(forward), abs(sideways), .01)
        keys = []
        if abs(forward) >= magnitude * .42:
            keys.append('w' if forward > 0 else 's')
        if abs(sideways) >= magnitude * .42:
            keys.append('d' if sideways > 0 else 'a')
        t.focus()
        held = []
        completed = True
        try:
            for key in keys:
                t.send_key_down(key)
                held.append(key)
            if jump:
                t.send_key('space', down_time=.12)
            if safety_guard is None:
                t.sleep(duration)
            else:
                remaining = float(duration)
                step_dt = safety_guard.config.poll_interval_s
                while remaining > 1e-6:
                    ok, _ = safety_guard.check()
                    if not ok:
                        completed = False
                        break
                    chunk = min(step_dt, remaining)
                    t.sleep(chunk)
                    remaining -= chunk
        finally:
            for key in reversed(held):
                try:
                    t.send_key_up(key)
                except Exception:
                    pass
            if safety_guard is not None and (not completed or safety_guard.tripped):
                safety_guard.release_all_keys(t, extra_keys=held)
        if completed:
            t.sleep(.22)
        return completed

    def approach(self, vector, jump=False, safety_guard=None, max_duration=None):
        """把地图向量换算成相对当前朝向的 WASD 位移并走一步。返回是否拿到朝向。"""
        res = self._approach_with_dead_reckoning(
            vector, jump=jump, safety_guard=safety_guard, max_duration=max_duration
        )
        return bool(res['moved'])

    def _approach_with_dead_reckoning(
        self,
        vector,
        jump=False,
        safety_guard=None,
        max_duration=None,
        policy: Optional[MapOpenPolicyConfig] = None,
        motion_estimator=None,
    ) -> Dict[str, Any]:
        """执行单步大世界行走并返回相对位移航位推算增量（不覆盖全局地图真值）。"""
        pol = policy or self.map_policy
        motion_fn = motion_estimator or estimate_camera_motion
        t = self.task
        frame_before = t.executor.next_frame()
        if frame_before is None:
            return dict(moved=False, delta_map=(0.0, 0.0), motion_ok=False,
                        yaw_drift_deg=0.0, visual_stalled=False, reason='empty_frame')
        heading_before = minimap_heading(frame_before)
        if heading_before is None:
            return dict(moved=False, delta_map=(0.0, 0.0), motion_ok=False,
                        yaw_drift_deg=0.0, visual_stalled=False, reason='heading_missing')

        side, front = movement_direction(vector, heading_before)
        raw_dur = min(4.5, max(0.45, math.hypot(*vector) / max(1.0, pol.map_px_per_walk_sec)))
        eff_dur = raw_dur
        if safety_guard is not None:
            cap = safety_guard.clamp_duration(raw_dur) if max_duration is None else max(0.1, min(float(max_duration), 3.5))
            eff_dur = max(0.0, min(float(raw_dur), cap))

        walk_ok = bool(self.walk(side, front, raw_dur, jump=jump,
                                 safety_guard=safety_guard, max_duration=max_duration))
        if not walk_ok:
            return dict(moved=False, delta_map=(0.0, 0.0), motion_ok=False,
                        yaw_drift_deg=0.0, visual_stalled=False, reason='walk_aborted')

        frame_after = t.executor.next_frame()
        ux, uy = quantized_map_unit_vector(side, front, heading_before)
        kin_step = eff_dur * pol.map_px_per_walk_sec

        motion_ok = False
        visual_stalled = False
        yaw_drift_deg = 0.0
        step_map = kin_step * 0.78

        if frame_after is not None and hasattr(frame_before, 'shape') and hasattr(frame_after, 'shape'):
            feet_ref, _ = estimate_player_feet(frame_before)
            motion = motion_fn(frame_before, frame_after, reference_center=feet_ref)
            motion_ok = bool(motion.ok)
            if motion_ok:
                screen_disp = math.hypot(*motion.relative_displacement)
                vis_step = screen_disp * pol.screen_to_map_scale
                if eff_dur >= 0.55 and screen_disp < 3.0:
                    visual_stalled = True
                    step_map = kin_step * 0.10
                else:
                    w = max(0.0, min(1.0, pol.screen_motion_blend))
                    step_map = (1.0 - w) * kin_step + w * min(kin_step * 1.6, vis_step)

            heading_after = minimap_heading(frame_after)
            if heading_after is not None:
                dot = max(-1.0, min(1.0, float(heading_before[0] * heading_after[0] + heading_before[1] * heading_after[1])))
                yaw_drift_deg = math.degrees(math.acos(dot))

        return dict(
            moved=True,
            delta_map=(ux * step_map, uy * step_map),
            step_map_px=step_map,
            motion_ok=motion_ok,
            yaw_drift_deg=yaw_drift_deg,
            visual_stalled=visual_stalled,
            reason='ok',
        )

    def goto(self, target, tolerance=5, max_steps=40, jump=False, on_step=None,
             safety_guard=None, max_stalled_steps=4, max_nav_step_duration=2.5,
             map_policy: Optional[MapOpenPolicyConfig] = None,
             motion_estimator=None):
        """V3.4.1 低频开地图闭环导航：结合相对位移航位推算与事件驱动/冷却节拍开图校核。"""
        from tasks.safety_guard import GLOBAL_TRIP_REASONS, SafetyTripError, WaypointFailedError

        pol = map_policy or self.map_policy
        t = self.task
        prev_verified_distance = None
        stalled = 0
        blind_steps = 0
        blind_disp = 0.0
        degraded_streak = 0
        visual_stall_streak = 0
        missed_heading_streak = 0
        anomaly_pending = False

        for step in range(max_steps):
            if safety_guard is not None:
                ok, reason = safety_guard.check()
                if not ok:
                    safety_guard.release_all_keys(t)
                    if reason in GLOBAL_TRIP_REASONS:
                        raise SafetyTripError(reason)
                    raise WaypointFailedError(reason or 'waypoint_timeout')

            est_pos = self._last_known_pos
            est_dist = math.hypot(target[0] - est_pos[0], target[1] - est_pos[1]) if est_pos is not None else math.inf
            now = float(self._clock())
            elapsed_open = (now - self._last_open_ts) if self._last_open_ts is not None else math.inf

            need_open, open_reason = evaluate_map_open_decision(
                pol,
                has_known_pos=(est_pos is not None),
                pos_is_exact=self._pos_is_exact,
                est_distance=est_dist,
                tolerance=tolerance,
                blind_steps=blind_steps,
                blind_disp_map_px=blind_disp,
                elapsed_since_open_s=elapsed_open,
                motion_degraded_streak=degraded_streak,
                anomaly_detected=anomaly_pending,
            )

            if need_open:
                self.open_map(reason=open_reason or 'anomaly_recovery')
                position = self.position()
                self._last_known_pos = (float(position[0]), float(position[1]))
                self._pos_is_exact = True
                blind_steps = 0
                blind_disp = 0.0
                degraded_streak = 0
                visual_stall_streak = 0
                anomaly_pending = False

                vector = (target[0] - position[0], target[1] - position[1])
                distance = math.hypot(*vector)
                t.log_info(
                    f'导航 第{step + 1}步 [开图:{open_reason}] 位置{position} 距离{distance:.1f}'
                )
                if on_step is not None:
                    on_step(step, position, distance)
                if distance <= tolerance:
                    return position

                if prev_verified_distance is not None and (prev_verified_distance - distance) < 1.0:
                    stalled += 1
                else:
                    stalled = 0
                prev_verified_distance = distance
                if safety_guard is not None and stalled >= max_stalled_steps:
                    raise WaypointFailedError('waypoint_stalled', f'路点 {target} 连续 {stalled} 次校核无进展')
            else:
                position = self._last_known_pos
                vector = (target[0] - position[0], target[1] - position[1])
                distance = math.hypot(*vector)
                if self._pos_is_exact and distance <= tolerance:
                    t.log_info(f'导航 第{step + 1}步 [复用精确坐标] 位置{position} 距离{distance:.1f}')
                    if on_step is not None:
                        on_step(step, position, distance)
                    return position
                t.log_info(
                    f'导航 第{step + 1}步 [航位推算] 估计位置({position[0]:.1f},{position[1]:.1f}) 估计距离{distance:.1f}'
                )
                if on_step is not None:
                    on_step(step, position, distance)

            if self._map_is_open:
                self.close_map()

            dr = self._approach_with_dead_reckoning(
                vector,
                jump=jump,
                safety_guard=safety_guard,
                max_duration=max_nav_step_duration,
                policy=pol,
                motion_estimator=motion_estimator,
            )
            if safety_guard is not None and safety_guard.tripped:
                safety_guard.release_all_keys(t)
                reason = safety_guard.trip_reason or 'safety_tripped'
                if reason in GLOBAL_TRIP_REASONS:
                    raise SafetyTripError(reason)
                raise WaypointFailedError(reason)

            if not dr['moved']:
                missed_heading_streak += 1
                if missed_heading_streak >= 2:
                    anomaly_pending = True
                t.sleep(.4)
                continue

            missed_heading_streak = 0
            dx_m, dy_m = dr['delta_map']
            self._last_known_pos = (position[0] + dx_m, position[1] + dy_m)
            self._pos_is_exact = False
            blind_steps += 1
            blind_disp += float(dr.get('step_map_px', math.hypot(dx_m, dy_m)))

            if dr['motion_ok']:
                degraded_streak = 0
            else:
                degraded_streak += 1

            if dr['visual_stalled']:
                visual_stall_streak += 1
            else:
                visual_stall_streak = 0

            if visual_stall_streak >= 2 or dr['yaw_drift_deg'] >= pol.yaw_drift_warn_deg:
                anomaly_pending = True

        if safety_guard is not None:
            raise WaypointFailedError('waypoint_max_steps', f'导航未能在 {max_steps} 步内到达 {target}')
        raise RuntimeError(f'导航未能在 {max_steps} 步内到达 {target}')

    def goto_world_point(self, target, station=None, **kwargs):
        """先传送到最近的已知锚点，再走过去。station 为 None 时按地图距离自动选。"""
        if station is None:
            station = min(self.anchors, key=lambda n: math.dist(self.anchors[n], target))
        self.teleport(station)
        return self.goto(target, **kwargs)

    def pick_isolated_target(
        self,
        max_steps=16,
        config: Optional[PickupIsolationConfig] = None,
        detector=None,
        motion_estimator=None,
        on_decision=None,
        safety_guard=None,
    ):
        """V3.2/V3.3 单目标隔离拾取闭环（支持硬编码安全熔断 `safety_guard`）。

        支持注入离线 `detector`、`motion_estimator` 与 `safety_guard` 进行离线仿真与实机单点联调；
        返回 dict(status, picked, reason, steps, coordinate_mode, cumulative_relative_displacement, history)。
        """
        t = self.task
        cfg = config or PickupIsolationConfig()
        if safety_guard is not None:
            max_steps = min(int(max_steps), safety_guard.config.max_steps)
            cfg.max_degraded_steps = min(cfg.max_degraded_steps, safety_guard.config.max_degraded_steps)
            cfg.normal_max_duration = min(cfg.normal_max_duration, safety_guard.config.max_step_duration)
        tracker = SingleTargetPickupTracker(config=cfg)
        detect_fn = detector or detect_ground_targets
        motion_fn = motion_estimator or estimate_camera_motion
        prev_frame = None
        last_decision = None

        try:
            for step_idx in range(max_steps):
                if safety_guard is not None:
                    ok, trip_reason = safety_guard.check()
                    if not ok:
                        safety_guard.release_all_keys(t)
                        last_decision = tracker._finish(
                            PickupState.ABORTED, 'abort', trip_reason or 'safety_tripped', None
                        )
                        return {
                            'status': 'aborted',
                            'picked': False,
                            'reason': last_decision.reason,
                            'steps': step_idx,
                            'coordinate_mode': 'relative_displacement',
                            'cumulative_relative_displacement': tracker.cumulative_rel_disp,
                            'history': tracker.history,
                        }

                frame = t.executor.next_frame()
                if frame is None:
                    last_decision = tracker._finish(
                        PickupState.ABORTED, 'abort', 'empty_frame', None
                    )
                    break

                motion = None
                if prev_frame is not None:
                    motion = motion_fn(prev_frame, frame)

                if detector is None:
                    feet, dets = detect_ground_targets(frame, prev_frame=prev_frame, motion=motion)
                else:
                    feet, dets = detect_fn(frame)
                if prev_frame is not None:
                    motion = motion_fn(prev_frame, frame, reference_center=feet)

                candidates = [
                    d['center'] if isinstance(d, dict) else (float(d[0]), float(d[1]))
                    for d in dets
                ]
                avatar_bbox = None
                if hasattr(frame, 'shape'):
                    _, avatar_bbox = estimate_player_feet(frame, prev_frame=prev_frame, motion=motion)
                prev_frame = frame

                decision = tracker.step(feet, candidates, motion=motion, avatar_bbox=avatar_bbox)
                last_decision = decision
                t.log_info(
                    f'单目标拾取 第{step_idx + 1}步 state={decision.state.value} '
                    f'action={decision.action} reason={decision.reason} '
                    f'rel_disp=({decision.relative_displacement[0]:+.1f},{decision.relative_displacement[1]:+.1f})'
                )
                if on_decision is not None:
                    on_decision(step_idx, decision, frame)

                if decision.state == PickupState.PICKED:
                    return {
                        'status': 'picked',
                        'picked': True,
                        'reason': decision.reason,
                        'steps': step_idx + 1,
                        'coordinate_mode': 'relative_displacement',
                        'cumulative_relative_displacement': tracker.cumulative_rel_disp,
                        'history': tracker.history,
                    }
                if decision.state == PickupState.ABORTED:
                    return {
                        'status': 'aborted',
                        'picked': False,
                        'reason': decision.reason,
                        'steps': step_idx + 1,
                        'coordinate_mode': 'relative_displacement',
                        'cumulative_relative_displacement': tracker.cumulative_rel_disp,
                        'history': tracker.history,
                    }
                if decision.action in ('walk', 'detour'):
                    walked = self.walk(
                        decision.side, decision.front, decision.duration,
                        jump=decision.jump, safety_guard=safety_guard,
                    )
                    if safety_guard is not None and (not walked or safety_guard.tripped):
                        safety_guard.release_all_keys(t)
                        reason = safety_guard.trip_reason or 'safety_tripped'
                        last_decision = tracker._finish(
                            PickupState.ABORTED, 'abort', reason, motion
                        )
                        return {
                            'status': 'aborted',
                            'picked': False,
                            'reason': reason,
                            'steps': step_idx + 1,
                            'coordinate_mode': 'relative_displacement',
                            'cumulative_relative_displacement': tracker.cumulative_rel_disp,
                            'history': tracker.history,
                        }
                else:
                    t.sleep(.06)
        finally:
            if safety_guard is not None:
                safety_guard.release_all_keys(t)

        return {
            'status': 'aborted',
            'picked': False,
            'reason': last_decision.reason if last_decision else 'max_steps_exceeded',
            'steps': max_steps,
            'coordinate_mode': 'relative_displacement',
            'cumulative_relative_displacement': tracker.cumulative_rel_disp,
            'history': tracker.history,
        }
