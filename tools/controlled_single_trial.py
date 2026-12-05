"""V3.3 第二步：单目标受控联调工具（硬编码安全熔断 + 全程日志/截图录制）。

安全约束（硬编码，不可绕过）：
1. 仅限单个孤立目标点联调，严禁加载或运行 routes/P1-P8.json。
2. 必须先完成第一步影子观测（tools/shadow_observe.py）并人工确认后，
   显式传入 `--confirm-shadow-passed` 才允许实机发键；默认 `--dry-run` 只演练不发键。
3. 强制启用 SafetyGuard：
   - 全局急停快捷键：F12 或 End，任意时刻按下立即释放全部按键并终止；
   - 窗口失焦熔断：游戏窗口不在前台立即释放按键并终止；
   - 单目标超时熔断：默认 15s（硬上限 25s）；
   - 连续退化熔断：默认 3 帧（硬上限 5 帧）；
   - 单步时长硬上限 1.0s，总步数硬上限 12 步。

用法：
    # 离线/演练模式（不发键鼠）
    python tools/controlled_single_trial.py --dry-run --offline-dir tests/images

    # 实机单点受控联调（需先完成影子模式且经 work/run_job.py 提权）
    python tools/controlled_single_trial.py --confirm-shadow-passed --timeout 15 --max-steps 10
"""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tasks.navigator import Navigator, PickupIsolationConfig  # noqa: E402
from tasks.safety_guard import (  # noqa: E402
    SafetyBreakerConfig,
    SafetyGuard,
    make_hwnd_foreground_probe,
)


class DryRunTaskAdapter:
    """只演练、不发送任何真实键鼠输入的受控任务适配器。"""

    width = 1920
    height = 1080

    def __init__(self, frame_provider):
        self._frame_provider = frame_provider
        self.events = []

    def focus(self):
        self.events.append({'op': 'focus', 't': time.monotonic()})

    def send_key_down(self, key, **kwargs):
        self.events.append({'op': 'down', 'key': key, 't': time.monotonic()})

    def send_key_up(self, key, **kwargs):
        self.events.append({'op': 'up', 'key': key, 't': time.monotonic()})

    def send_key(self, key, **kwargs):
        self.events.append({'op': 'key', 'key': key, 't': time.monotonic()})

    def sleep(self, seconds):
        self.events.append({'op': 'sleep', 'seconds': float(seconds), 't': time.monotonic()})

    def log_info(self, message, **kwargs):
        self.events.append({'op': 'log', 'message': message, 't': time.monotonic()})

    @property
    def executor(self):
        provider = self._frame_provider

        class _Exec:
            def next_frame(self):
                return provider()

        return _Exec()


class LiveControlledTaskAdapter:
    """受控实机单点联调适配器：通过 ok-script Pynput 发键，严禁 MoveWindow。"""

    width = 1920
    height = 1080

    def __init__(self, manager):
        self.manager = manager
        self.events = []

    def focus(self):
        # 只读检查，绝不调用 MoveWindow
        self.events.append({'op': 'focus_check', 't': time.monotonic()})

    def send_key_down(self, key, **kwargs):
        self.events.append({'op': 'down', 'key': key, 't': time.monotonic()})
        self.manager.interaction.send_key_down(key)

    def send_key_up(self, key, **kwargs):
        self.events.append({'op': 'up', 'key': key, 't': time.monotonic()})
        self.manager.interaction.send_key_up(key)

    def send_key(self, key, down_time=0.12, **kwargs):
        self.events.append({'op': 'key', 'key': key, 'down_time': down_time, 't': time.monotonic()})
        self.manager.interaction.send_key(key, down_time=down_time)

    def sleep(self, seconds):
        time.sleep(float(seconds))

    def log_info(self, message, **kwargs):
        print(f'[SingleTrial] {message}', flush=True)
        self.events.append({'op': 'log', 'message': message, 't': time.monotonic()})

    @property
    def executor(self):
        manager = self.manager

        class _Exec:
            def next_frame(self):
                from tools.capture_dataset import grab_once
                frame, _ = grab_once(manager, retries=3, delay=0.1)
                return frame

        return _Exec()


def run_controlled_trial(
    task,
    safety_guard: SafetyGuard,
    out_dir: Path,
    isolation_config: PickupIsolationConfig = None,
    detector=None,
    motion_estimator=None,
    dry_run: bool = False,
):
    """执行单目标受控联调并录制逐帧日志与关键帧截图。"""
    out_dir = Path(out_dir)
    frames_dir = out_dir / 'frames'
    frames_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / 'trial_log.jsonl'

    nav = Navigator(task)
    step_logs = []

    def _on_decision(step_idx, decision, frame):
        frame_file = frames_dir / f'step_{step_idx:03d}_{decision.state.value}.png'
        if frame is not None and hasattr(frame, 'shape'):
            cv2.imwrite(str(frame_file), frame)
        entry = {
            'step': step_idx + 1,
            'elapsed_s': round(safety_guard.elapsed_s(), 3),
            'state': decision.state.value,
            'action': decision.action,
            'side': round(decision.side, 2),
            'front': round(decision.front, 2),
            'duration': round(decision.duration, 3),
            'jump': decision.jump,
            'conservative': decision.conservative,
            'locked_target': list(decision.locked_target) if decision.locked_target else None,
            'dist_to_feet': None if decision.dist_to_feet is None else round(decision.dist_to_feet, 2),
            'motion_ok': decision.motion_ok,
            'motion_reason': decision.motion_reason,
            'relative_displacement': [round(decision.relative_displacement[0], 3),
                                      round(decision.relative_displacement[1], 3)],
            'reason': decision.reason,
            'frame_file': str(frame_file.name),
        }
        step_logs.append(entry)

    result = nav.pick_isolated_target(
        max_steps=safety_guard.config.max_steps,
        config=isolation_config,
        detector=detector,
        motion_estimator=motion_estimator,
        on_decision=_on_decision,
        safety_guard=safety_guard,
    )

    with open(log_path, 'w', encoding='utf-8') as f:
        for row in step_logs:
            f.write(json.dumps(row, ensure_ascii=False) + '\n')

    summary = {
        'dry_run': dry_run,
        'status': result['status'],
        'picked': result['picked'],
        'reason': result['reason'],
        'steps': result['steps'],
        'elapsed_s': round(safety_guard.elapsed_s(), 3),
        'coordinate_mode': result['coordinate_mode'],
        'cumulative_relative_displacement': [
            round(result['cumulative_relative_displacement'][0], 3),
            round(result['cumulative_relative_displacement'][1], 3),
        ],
        'safety': {
            'tripped': safety_guard.tripped,
            'trip_reason': safety_guard.trip_reason,
            'release_all_keys_calls': safety_guard.release_count,
            'timeout_s': safety_guard.config.timeout_s,
            'max_step_duration': safety_guard.config.max_step_duration,
            'max_steps': safety_guard.config.max_steps,
            'max_degraded_steps': safety_guard.config.max_degraded_steps,
        },
        'log_path': str(log_path),
        'frames_dir': str(frames_dir),
    }
    (out_dir / 'trial_summary.json').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8'
    )
    return summary


def main():
    ap = argparse.ArgumentParser(description='V3.3 单目标受控联调（强制安全熔断）')
    ap.add_argument('--confirm-shadow-passed', action='store_true',
                    help='人工确认第一步影子观测已达标，允许实机发送受控单点输入')
    ap.add_argument('--dry-run', action='store_true', help='仅演练决策与熔断，不发送真实键鼠')
    ap.add_argument('--offline-dir', default=None, help='离线图片目录（隐含 --dry-run）')
    ap.add_argument('--timeout', type=float, default=15.0, help='单目标超时熔断秒数（硬上限 25s）')
    ap.add_argument('--max-steps', type=int, default=10, help='最大步数（硬上限 12）')
    ap.add_argument('--max-step-duration', type=float, default=0.35, help='单步最长按键秒数（默认 0.35s 防过冲，硬上限 1.0s）')
    ap.add_argument('--max-degraded', type=int, default=3, help='连续退化熔断帧数（硬上限 5）')
    ap.add_argument('--out', default=None, help='输出目录（默认 logs/trial/<时间戳>）')
    ap.add_argument('--bring-to-front', action='store_true', help='挂载后将游戏置前（仅 SetForegroundWindow，不移动窗口）')
    args = ap.parse_args()

    dry_run = bool(args.dry_run or args.offline_dir)
    if not dry_run and not args.confirm_shadow_passed:
        print('拒绝执行实机输入：必须先完成第一步影子观测（tools/shadow_observe.py）并显式传入 --confirm-shadow-passed。')
        print('如需离线/无键鼠演练，请加 --dry-run 或 --offline-dir <目录>。')
        return 2

    out_dir = Path(args.out) if args.out else (
        ROOT / 'logs' / 'trial' / datetime.now().strftime('%Y%m%d_%H%M%S')
    )
    breaker_cfg = SafetyBreakerConfig(
        timeout_s=args.timeout,
        max_step_duration=args.max_step_duration,
        max_steps=args.max_steps,
        max_degraded_steps=args.max_degraded,
    )

    if args.offline_dir:
        folder = Path(args.offline_dir)
        if not folder.is_absolute():
            folder = ROOT / folder
        imgs = [cv2.imread(str(p)) for p in sorted(folder.glob('*.png'))]
        imgs = [im for im in imgs if im is not None]
        it = iter(imgs)
        task = DryRunTaskAdapter(lambda: next(it, None))
        guard = SafetyGuard(config=breaker_cfg, hotkey_probe=lambda: False, foreground_probe=lambda: True)
    else:
        from tools.capture_dataset import attach_window, build_runtime, grab_once

        runtime = build_runtime()
        hwnd, pid = attach_window(runtime)
        if args.bring_to_front:
            try:
                import ctypes
                ctypes.windll.user32.SetForegroundWindow(int(hwnd))
                time.sleep(0.3)
            except Exception:
                pass
        print(f'[SingleTrial] 已挂载游戏窗口 hwnd={hwnd} pid={pid}，全局急停热键=F12/End', flush=True)
        manager = runtime.device_manager
        if dry_run:
            task = DryRunTaskAdapter(lambda: grab_once(manager, retries=3, delay=0.1)[0])
        else:
            task = LiveControlledTaskAdapter(manager)
        guard = SafetyGuard(
            config=breaker_cfg,
            foreground_probe=make_hwnd_foreground_probe(hwnd),
        )

    summary = run_controlled_trial(task, guard, out_dir=out_dir, dry_run=dry_run)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    if not args.offline_dir:
        # ok-script 的后台监听线程为非守护线程，主动退出避免终端无法返回提示符
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)
    return 0


if __name__ == '__main__':
    sys.exit(main())
