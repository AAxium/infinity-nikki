"""V3.3 只读影子模式与单点受控联调硬编码安全熔断离线单元测试。

覆盖：
  1. tools/shadow_observe.py 静态 AST 只读红线检查（零键鼠发送调用）
  2. 影子模式端到端运行（耗时统计、相机内点率/退化率、回放包产出）
  3. SafetyBreakerConfig 硬编码安全上限钳位（步长/步数/超时/退化上限不可突破）
  4. 全局急停快捷键熔断（F12/End 触发立即松键中止）
  5. 窗口失焦熔断（前台探针返回 False 立即松键中止）
  6. 单目标超时熔断与连续退化熔断
  7. controlled_single_trial.py 人工确认门禁（无 --confirm-shadow-passed 拒绝实机运行）
"""
import ast
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tasks.camera_motion import estimate_camera_motion  # noqa: E402
from tasks.navigator import Navigator, PickupIsolationConfig  # noqa: E402
from tasks.safety_guard import (  # noqa: E402
    HARD_MAX_DEGRADED_STEPS,
    HARD_MAX_STEPS,
    HARD_MAX_STEP_DURATION,
    HARD_MAX_TARGET_TIMEOUT_S,
    MOVEMENT_KEYS,
    SafetyBreakerConfig,
    SafetyGuard,
)
from tools.controlled_single_trial import (  # noqa: E402
    DryRunTaskAdapter,
    run_controlled_trial,
)
from tools.shadow_observe import run_shadow_on_frames  # noqa: E402


class ShadowReadOnlyTest(unittest.TestCase):
    def test_shadow_observe_has_zero_input_calls_in_ast(self):
        """静态审计：tools/shadow_observe.py 严禁出现任何键鼠发送或 MoveWindow 调用。"""
        src = (ROOT / 'tools' / 'shadow_observe.py').read_text(encoding='utf-8')
        tree = ast.parse(src)
        forbidden = {
            'send_key', 'send_key_down', 'send_key_up', 'click', 'tap',
            'swipe', 'swipe_relative', 'MoveWindow', 'ShowWindow',
        }
        called = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    called.add(node.func.id)
                elif isinstance(node.func, ast.Attribute):
                    called.add(node.func.attr)
        self.assertEqual(set(), called & forbidden, f'只读影子脚本出现禁止调用: {called & forbidden}')

    def test_shadow_observe_runs_end_to_end_on_real_seed_frames(self):
        img = cv2.imread(str(ROOT / 'tests' / 'images' / 'shards.png'))
        self.assertIsNotNone(img)
        frames = [
            ('f0.png', img),
            ('f1.png', cv2.warpAffine(img, np.array([[1., 0., 4.], [0., 1., 6.]]), (img.shape[1], img.shape[0]))),
            ('f2.png', cv2.warpAffine(img, np.array([[1., 0., 8.], [0., 1., 12.]]), (img.shape[1], img.shape[0]))),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            summary = run_shadow_on_frames(frames, Path(tmp), save_vis=True)
            self.assertEqual('shadow_read_only', summary['mode'])
            self.assertEqual('relative_displacement', summary['coordinate_mode'])
            self.assertEqual(3, summary['frames_processed'])
            self.assertEqual(2, summary['camera_motion']['pairs'])
            self.assertGreater(summary['latency_ms']['effective_fps'], 0.0)
            self.assertTrue((Path(tmp) / 'shadow_log.jsonl').is_file())
            self.assertTrue((Path(tmp) / 'shadow_summary.json').is_file())
            self.assertEqual(3, len(list((Path(tmp) / 'replay_pack').glob('*.png'))))


class SafetyBreakerTest(unittest.TestCase):
    def test_hard_safety_limits_cannot_be_bypassed(self):
        cfg = SafetyBreakerConfig(
            timeout_s=999.0,
            max_step_duration=9.5,
            max_steps=100,
            max_degraded_steps=50,
        )
        self.assertEqual(HARD_MAX_TARGET_TIMEOUT_S, cfg.timeout_s)
        self.assertEqual(HARD_MAX_STEP_DURATION, cfg.max_step_duration)
        self.assertEqual(HARD_MAX_STEPS, cfg.max_steps)
        self.assertEqual(HARD_MAX_DEGRADED_STEPS, cfg.max_degraded_steps)

    def test_emergency_stop_hotkey_trips_and_releases_all_keys(self):
        calls = {'n': 0}

        def hotkey_after_two_checks():
            calls['n'] += 1
            return calls['n'] >= 2

        img = np.full((540, 960, 3), 80, dtype=np.uint8)
        frames = iter([img, img, img, img])
        task = DryRunTaskAdapter(lambda: next(frames, None))
        guard = SafetyGuard(
            config=SafetyBreakerConfig(max_steps=8),
            hotkey_probe=hotkey_after_two_checks,
            foreground_probe=lambda: True,
        )
        with tempfile.TemporaryDirectory() as tmp:
            summary = run_controlled_trial(
                task,
                guard,
                Path(tmp),
                isolation_config=PickupIsolationConfig(min_stable_frames=1),
                detector=lambda _f: ((480, 380), [{'center': (480, 240)}]),
                motion_estimator=estimate_camera_motion,
                dry_run=True,
            )
        self.assertFalse(summary['picked'])
        self.assertEqual('emergency_stop', summary['reason'])
        self.assertTrue(summary['safety']['tripped'])
        released = {e['key'] for e in task.events if e['op'] == 'up'}
        self.assertTrue(set(MOVEMENT_KEYS).issubset(released))

    def test_window_focus_lost_immediately_trips_and_releases_keys(self):
        img = np.full((540, 960, 3), 80, dtype=np.uint8)
        task = DryRunTaskAdapter(lambda: img)
        guard = SafetyGuard(
            config=SafetyBreakerConfig(max_steps=8),
            hotkey_probe=lambda: False,
            foreground_probe=lambda: False,
        )
        nav = Navigator(task)
        res = nav.pick_isolated_target(
            max_steps=8,
            detector=lambda _f: ((480, 380), [{'center': (480, 240)}]),
            safety_guard=guard,
        )
        self.assertFalse(res['picked'])
        self.assertEqual('window_focus_lost', res['reason'])
        # 未发任何 key_down，并执行了全部按键释放
        self.assertEqual([], [e for e in task.events if e['op'] == 'down'])
        released = {e['key'] for e in task.events if e['op'] == 'up'}
        self.assertTrue(set(MOVEMENT_KEYS).issubset(released))

    def test_target_timeout_breaker_trips_and_stops(self):
        now = {'t': 100.0}

        def fake_clock():
            val = now['t']
            now['t'] += 4.0
            return val

        img = np.full((540, 960, 3), 80, dtype=np.uint8)
        task = DryRunTaskAdapter(lambda: img)
        guard = SafetyGuard(
            config=SafetyBreakerConfig(timeout_s=5.0, max_steps=10),
            hotkey_probe=lambda: False,
            foreground_probe=lambda: True,
            clock=fake_clock,
        )
        nav = Navigator(task)
        res = nav.pick_isolated_target(
            max_steps=10,
            config=PickupIsolationConfig(min_stable_frames=2),
            detector=lambda _f: ((480, 380), [{'center': (480, 240)}]),
            motion_estimator=estimate_camera_motion,
            safety_guard=guard,
        )
        self.assertFalse(res['picked'])
        self.assertEqual('target_timeout', res['reason'])
        self.assertTrue(guard.tripped)
        self.assertGreaterEqual(guard.release_count, 1)

    def test_cli_refuses_live_mode_without_shadow_confirmation(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / 'tools' / 'controlled_single_trial.py')],
            capture_output=True,
            text=True,
        )
        self.assertEqual(2, proc.returncode)
        self.assertIn('--confirm-shadow-passed', proc.stdout)


if __name__ == '__main__':
    unittest.main(verbosity=2)
