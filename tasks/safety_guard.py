"""V3.3 单点受控联调硬编码安全熔断模块。

强制安全熔断（不可绕过）：
1. 全局急停快捷键：任意时刻按下 F12 或 End，立即释放所有移动按键并终止任务。
2. 窗口失焦熔断：游戏窗口不在前台时立即停止一切输入并释放按键。
3. 单目标超时熔断：超过预设时长（硬上限 25.0s，默认 15.0s）立即安全停车退出。
4. 连续退化熔断与步数/步长硬上限：单步最长 1.0s，总步数最多 12 步。
"""
import ctypes
from dataclasses import dataclass, field
from datetime import datetime
import json
from pathlib import Path
import time
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

# Windows Virtual-Key codes: F12 (0x7B), End (0x23)
VK_F12 = 0x7B
VK_END = 0x23

# 硬编码安全上限（禁止外部参数突破）
HARD_MAX_STEP_DURATION = 1.0
HARD_MAX_STEPS = 12
HARD_MAX_TARGET_TIMEOUT_S = 25.0
HARD_MAX_DEGRADED_STEPS = 5
HARD_MAX_WAYPOINT_TIMEOUT_S = 45.0
HARD_MAX_ROUTE_TIMEOUT_S = 300.0

MOVEMENT_KEYS = ('w', 'a', 's', 'd', 'space')
DEFAULT_V34_PARAMS_PATH = Path(__file__).resolve().parents[1] / 'configs' / 'v34_nav_params.json'
DEFAULT_EMERGENCY_STOP_FILE = Path(__file__).resolve().parents[1] / 'logs' / 'control' / 'emergency_stop.json'
DEFAULT_V3_RUNTIME_STATE_FILE = Path(__file__).resolve().parents[1] / 'logs' / 'control' / 'v3_runtime_state.json'

# Windows Virtual-Key codes for direct OS-level key release on emergency stop
_MOVEMENT_VK_MAP = {
    'w': 0x57,
    'a': 0x41,
    's': 0x53,
    'd': 0x44,
    'space': 0x20,
}


class SafetyTripError(RuntimeError):
    """全局硬熔断异常（急停/失焦/路线总超时）：必须立即终止整条路线且禁止自动重启。"""

    def __init__(self, reason: str, message: str = ''):
        self.reason = reason
        super().__init__(message or f'触发全局安全熔断: {reason}')


class WaypointFailedError(RuntimeError):
    """单路点失败异常（单路点超时/卡死/无法到达）：可由路线级状态机隔离跳过。"""

    def __init__(self, reason: str, message: str = ''):
        self.reason = reason
        super().__init__(message or f'单路点执行失败: {reason}')


@dataclass
class V34NavParams:
    """V3.4 实机参数定型集中配置（来源于 V3.1-V3.3.1 实机与离线标定）。"""

    # 转向与步进节拍
    side_gain: float = 0.68
    px_per_sec: float = 89.0               # V3.3.1 实机 20261206_001342 标定（原 110.0）
    max_step_duration: float = 0.35        # 近距离单目标拾取防过冲定型（原 1.0/1.4）
    max_nav_step_duration: float = 2.5     # 大世界路点赶路单步上限（V3.4 P1 实机分层定型，原混用 0.35）
    min_step_duration: float = 0.18
    idle_poll_sleep: float = 0.06          # V3.3.1 提速（原 0.18）
    conservative_duration_scale: float = 0.40
    conservative_max_duration: float = 0.35
    conservative_side_limit: float = 60.0
    # 单目标拾取隔离
    min_isolation_dist: float = 45.0
    min_stable_frames: int = 3
    assoc_radius: float = 32.0             # 适配 0.35s 步幅 ~31px（原 28.0）
    approach_radius: float = 95.0
    pickup_approach_dist: float = 75.0
    confirm_disappear_frames: int = 2
    max_pickup_rotation_deg: float = 12.0
    max_pickup_displacement: float = 85.0
    fov_margin: float = 35.0
    max_pickup_steps: int = 12
    # 路线级安全与熔断
    waypoint_timeout_s: float = 35.0       # V3.4 P1 实机定型（原 25.0，给 40-50 单位路点留余量）
    route_timeout_s: float = 180.0
    max_degraded_steps: int = 3
    max_stalled_steps: int = 3
    max_waypoint_stalled_steps: int = 4
    max_detour_attempts: int = 1
    skip_on_waypoint_failure: bool = True
    poll_interval_s: float = 0.05

    def __post_init__(self):
        self.max_step_duration = max(0.15, min(float(self.max_step_duration), HARD_MAX_STEP_DURATION))
        self.max_nav_step_duration = max(self.max_step_duration, min(float(self.max_nav_step_duration), 3.5))
        self.min_step_duration = max(0.10, min(float(self.min_step_duration), self.max_step_duration))
        self.px_per_sec = max(20.0, float(self.px_per_sec))
        self.max_pickup_steps = max(1, min(int(self.max_pickup_steps), HARD_MAX_STEPS))
        self.max_degraded_steps = max(1, min(int(self.max_degraded_steps), HARD_MAX_DEGRADED_STEPS))
        self.waypoint_timeout_s = max(3.0, min(float(self.waypoint_timeout_s), HARD_MAX_WAYPOINT_TIMEOUT_S))
        self.route_timeout_s = max(10.0, min(float(self.route_timeout_s), HARD_MAX_ROUTE_TIMEOUT_S))

    @classmethod
    def from_json(cls, path: Optional[Path] = None) -> 'V34NavParams':
        cfg_path = Path(path) if path is not None else DEFAULT_V34_PARAMS_PATH
        if not cfg_path.is_file():
            return cls()
        raw = json.loads(cfg_path.read_text(encoding='utf-8'))
        flat: Dict[str, Any] = {}
        for section in ('steering', 'pickup_isolation', 'safety_and_route'):
            if isinstance(raw.get(section), dict):
                flat.update(raw[section])
        valid = {k: v for k, v in flat.items() if k in cls.__dataclass_fields__}
        return cls(**valid)

    def to_dict(self) -> Dict[str, Any]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


def default_hotkey_probe(vk_codes: Sequence[int] = (VK_F12, VK_END)) -> bool:
    """使用 Windows GetAsyncKeyState 轮询全局急停热键（无需管理员钩子）。"""
    try:
        user32 = ctypes.windll.user32
        for vk in vk_codes:
            if user32.GetAsyncKeyState(int(vk)) & 0x8000:
                return True
    except Exception:
        return False
    return False


def make_hwnd_foreground_probe(hwnd: int) -> Callable[[], bool]:
    """返回检查指定窗口句柄是否处于前台的只读探针。"""
    def _probe() -> bool:
        try:
            return int(ctypes.windll.user32.GetForegroundWindow()) == int(hwnd)
        except Exception:
            return False
    return _probe


def release_os_input_keys(extra_vks: Sequence[int] = ()) -> int:
    """直接通过 Windows user32 发送移动键与鼠标左右键抬起事件，防止急停或进程终止后卡键。"""
    released = 0
    try:
        user32 = ctypes.windll.user32
        keyeventf_keyup = 0x0002
        vks = list(_MOVEMENT_VK_MAP.values()) + [int(v) for v in extra_vks]
        for vk in vks:
            user32.keybd_event(int(vk), 0, keyeventf_keyup, 0)
            released += 1
        # 释放鼠标左/右键（MOUSEEVENTF_LEFTUP=0x0004, MOUSEEVENTF_RIGHTUP=0x0010）
        user32.mouse_event(0x0004, 0, 0, 0, 0)
        user32.mouse_event(0x0010, 0, 0, 0, 0)
        released += 2
    except Exception:
        pass
    return released


def is_console_emergency_stop_active(
    signal_file: Optional[Path] = None,
) -> Tuple[bool, Optional[Dict[str, Any]]]:
    """检查控制台共享急停信号文件是否处于激活状态。"""
    path = Path(signal_file) if signal_file is not None else DEFAULT_EMERGENCY_STOP_FILE
    if not path.is_file():
        return False, None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if isinstance(data, dict) and bool(data.get('active')):
            return True, data
    except Exception:
        return False, None
    return False, None


def default_console_stop_probe(signal_file: Optional[Path] = None) -> bool:
    """轮询控制台急停信号，与 F12/End 快捷键具有同等熔断优先级。"""
    active, _ = is_console_emergency_stop_active(signal_file=signal_file)
    return active


def trigger_console_emergency_stop(
    reason: str = 'console_emergency_stop',
    source: str = 'console',
    signal_file: Optional[Path] = None,
    release_os_keys: bool = True,
) -> Dict[str, Any]:
    """触发控制台急停：落盘共享急停信号并立即释放全部键鼠输入。"""
    path = Path(signal_file) if signal_file is not None else DEFAULT_EMERGENCY_STOP_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    os_released = release_os_input_keys() if release_os_keys else 0
    payload = {
        'active': True,
        'reason': str(reason or 'console_emergency_stop'),
        'source': str(source or 'console'),
        'triggered_at': datetime.now().isoformat(timespec='seconds'),
        'os_inputs_released': os_released,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    return payload


def clear_console_emergency_stop(signal_file: Optional[Path] = None) -> bool:
    """解除控制台急停锁定（仅允许由人工显式触发，禁止路线自动重启清除）。"""
    path = Path(signal_file) if signal_file is not None else DEFAULT_EMERGENCY_STOP_FILE
    if not path.exists():
        return False
    try:
        path.unlink()
        return True
    except Exception:
        payload = {
            'active': False,
            'cleared_at': datetime.now().isoformat(timespec='seconds'),
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        return True


@dataclass
class SafetyBreakerConfig:
    """单点受控联调安全熔断配置（自动钳位到硬编码安全上限以内）。"""

    timeout_s: float = 15.0
    max_step_duration: float = 1.0
    max_steps: int = 10
    max_degraded_steps: int = 3
    poll_interval_s: float = 0.05
    emergency_vk_codes: Tuple[int, ...] = (VK_F12, VK_END)

    def __post_init__(self):
        self.timeout_s = max(1.0, min(float(self.timeout_s), HARD_MAX_TARGET_TIMEOUT_S))
        self.max_step_duration = max(0.15, min(float(self.max_step_duration), HARD_MAX_STEP_DURATION))
        self.max_steps = max(1, min(int(self.max_steps), HARD_MAX_STEPS))
        self.max_degraded_steps = max(1, min(int(self.max_degraded_steps), HARD_MAX_DEGRADED_STEPS))
        self.poll_interval_s = max(0.01, min(float(self.poll_interval_s), 0.1))


@dataclass
class SafetyGuard:
    """受控实机单点联调安全熔断器。"""

    config: SafetyBreakerConfig = field(default_factory=SafetyBreakerConfig)
    hotkey_probe: Optional[Callable[[], bool]] = None
    console_stop_probe: Optional[Callable[[], bool]] = None
    foreground_probe: Optional[Callable[[], bool]] = None
    clock: Callable[[], float] = time.monotonic
    start_time: float = field(init=False)
    tripped: bool = False
    trip_reason: Optional[str] = None
    release_count: int = 0

    def __post_init__(self):
        if self.hotkey_probe is None:
            vks = self.config.emergency_vk_codes
            self.hotkey_probe = lambda: default_hotkey_probe(vks)
        if self.console_stop_probe is None:
            self.console_stop_probe = default_console_stop_probe
        self.start_time = self.clock()

    def reset_timer(self):
        self.start_time = self.clock()
        self.tripped = False
        self.trip_reason = None

    def elapsed_s(self) -> float:
        return max(0.0, self.clock() - self.start_time)

    def check(self) -> Tuple[bool, Optional[str]]:
        """检查全部硬熔断条件。返回 (安全通过, 熔断原因|None)。"""
        if self.tripped:
            return False, self.trip_reason
        if self.hotkey_probe is not None and self.hotkey_probe():
            self.tripped = True
            self.trip_reason = 'emergency_stop'
            return False, self.trip_reason
        if self.console_stop_probe is not None and self.console_stop_probe():
            self.tripped = True
            self.trip_reason = 'console_emergency_stop'
            return False, self.trip_reason
        if self.foreground_probe is not None and not self.foreground_probe():
            self.tripped = True
            self.trip_reason = 'window_focus_lost'
            return False, self.trip_reason
        if self.elapsed_s() >= self.config.timeout_s:
            self.tripped = True
            self.trip_reason = 'target_timeout'
            return False, self.trip_reason
        return True, None

    def clamp_duration(self, duration: float) -> float:
        return max(0.0, min(float(duration), self.config.max_step_duration))

    def release_all_keys(self, task, extra_keys: Sequence[str] = ()):
        """强制释放全部移动键、鼠标键与指定附加键，防止任何异常或熔断导致卡键。"""
        seen = set()
        for key in list(extra_keys) + list(MOVEMENT_KEYS):
            if key in seen:
                continue
            seen.add(key)
            try:
                if task is not None and hasattr(task, 'send_key_up'):
                    task.send_key_up(key)
            except Exception:
                pass
        if task is not None:
            for mouse_fn in ('mouse_up', 'send_mouse_up'):
                fn = getattr(task, mouse_fn, None)
                if callable(fn):
                    for btn in ('left', 'right'):
                        try:
                            fn(btn)
                        except Exception:
                            pass
        self.release_count += 1


GLOBAL_TRIP_REASONS = ('emergency_stop', 'console_emergency_stop', 'window_focus_lost', 'route_timeout')


@dataclass
class RouteSafetyGuard(SafetyGuard):
    """V3.4 单条路线级安全熔断器：在单点熔断基础上增加路线总超时、单路点超时与故障快照。"""

    route_timeout_s: float = 180.0
    waypoint_timeout_s: float = 25.0
    route_start_time: float = field(init=False)
    waypoint_start_time: float = field(init=False)
    last_snapshot_path: Optional[str] = None

    def __post_init__(self):
        super().__post_init__()
        self.route_timeout_s = max(10.0, min(float(self.route_timeout_s), HARD_MAX_ROUTE_TIMEOUT_S))
        self.waypoint_timeout_s = max(3.0, min(float(self.waypoint_timeout_s), HARD_MAX_WAYPOINT_TIMEOUT_S))
        now = self.clock()
        self.route_start_time = now
        self.waypoint_start_time = now

    def reset_waypoint_timer(self):
        """切换至下一路点时重置单路点计时器（若全局已熔断则绝不清除熔断标志）。"""
        if self.is_global_trip():
            return
        self.waypoint_start_time = self.clock()
        if self.trip_reason in ('waypoint_timeout', 'target_timeout'):
            self.tripped = False
            self.trip_reason = None

    def reset_for_next_route(self):
        """多路线切换前重置单路线与单路点计时器；若已触发全局熔断则拒绝重置并抛出异常。"""
        if self.is_global_trip():
            raise SafetyTripError(self.trip_reason or 'safety_tripped')
        now = self.clock()
        self.start_time = now
        self.route_start_time = now
        self.waypoint_start_time = now
        self.tripped = False
        self.trip_reason = None
        self.last_snapshot_path = None

    def route_elapsed_s(self) -> float:
        return max(0.0, self.clock() - self.route_start_time)

    def waypoint_elapsed_s(self) -> float:
        return max(0.0, self.clock() - self.waypoint_start_time)

    def is_global_trip(self) -> bool:
        return bool(self.tripped and self.trip_reason in GLOBAL_TRIP_REASONS)

    def check(self) -> Tuple[bool, Optional[str]]:
        """检查全部路线级与单路点级熔断条件（全局硬熔断优先，控制台急停与 F12/End 同级）。"""
        if self.tripped:
            return False, self.trip_reason
        if self.hotkey_probe is not None and self.hotkey_probe():
            self.tripped = True
            self.trip_reason = 'emergency_stop'
            return False, self.trip_reason
        if self.console_stop_probe is not None and self.console_stop_probe():
            self.tripped = True
            self.trip_reason = 'console_emergency_stop'
            return False, self.trip_reason
        if self.foreground_probe is not None and not self.foreground_probe():
            self.tripped = True
            self.trip_reason = 'window_focus_lost'
            return False, self.trip_reason
        if self.route_elapsed_s() >= self.route_timeout_s:
            self.tripped = True
            self.trip_reason = 'route_timeout'
            return False, self.trip_reason
        if self.waypoint_elapsed_s() >= self.waypoint_timeout_s:
            self.tripped = True
            self.trip_reason = 'waypoint_timeout'
            return False, self.trip_reason
        return True, None

    def save_fault_snapshot(self, out_dir: Path, context: Dict[str, Any], frame=None) -> Path:
        """熔断发生时写入结构化故障快照（当前路点、目标状态、最近帧与补偿日志）。"""
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        frame_name = None
        if frame is not None and hasattr(frame, 'shape'):
            try:
                import cv2
                frame_name = 'fault_frame.png'
                cv2.imwrite(str(out_dir / frame_name), frame)
            except Exception:
                frame_name = None
        payload = {
            'timestamp': datetime.now().isoformat(timespec='seconds'),
            'trip_reason': self.trip_reason,
            'is_global_trip': self.is_global_trip(),
            'route_elapsed_s': round(self.route_elapsed_s(), 3),
            'waypoint_elapsed_s': round(self.waypoint_elapsed_s(), 3),
            'release_all_keys_calls': self.release_count,
            'fault_frame': frame_name,
            'auto_restart_allowed': False,
            'context': context,
        }
        snap_path = out_dir / 'fault_snapshot.json'
        snap_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        self.last_snapshot_path = str(snap_path)
        return snap_path
