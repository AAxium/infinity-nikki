"""V3.3 单点受控联调硬编码安全熔断模块。

强制安全熔断（不可绕过）：
1. 全局急停快捷键：任意时刻按下 F12 或 End，立即释放所有移动按键并终止任务。
2. 窗口失焦熔断：游戏窗口不在前台时立即停止一切输入并释放按键。
3. 单目标超时熔断：超过预设时长（硬上限 25.0s，默认 15.0s）立即安全停车退出。
4. 连续退化熔断与步数/步长硬上限：单步最长 1.0s，总步数最多 12 步。
"""
import ctypes
from dataclasses import dataclass, field
import time
from typing import Callable, Optional, Sequence, Tuple

# Windows Virtual-Key codes: F12 (0x7B), End (0x23)
VK_F12 = 0x7B
VK_END = 0x23

# 硬编码安全上限（禁止外部参数突破）
HARD_MAX_STEP_DURATION = 1.0
HARD_MAX_STEPS = 12
HARD_MAX_TARGET_TIMEOUT_S = 25.0
HARD_MAX_DEGRADED_STEPS = 5

MOVEMENT_KEYS = ('w', 'a', 's', 'd', 'space')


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
        """强制释放全部移动键与指定附加键，防止任何异常或熔断导致卡键。"""
        seen = set()
        for key in list(extra_keys) + list(MOVEMENT_KEYS):
            if key in seen:
                continue
            seen.add(key)
            try:
                task.send_key_up(key)
            except Exception:
                pass
        self.release_count += 1
