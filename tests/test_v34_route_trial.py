"""V3.4 单条完整路线试跑、参数定型与路线级熔断离线单元测试。

覆盖：
  1. V34NavParams 从 configs/v34_nav_params.json 加载与硬编码安全上限钳位
  2. RouteSafetyGuard：全局急停、窗口失焦、单路点超时、路线总超时及故障快照落盘
  3. 单路点失败隔离：单个路点卡死/超时时记录原因并安全推进下一路点，不死循环
  4. 全局硬熔断（急停/失焦/总超时）：立即终止全路线、释放全部按键、生成故障快照且禁止自动重启
  5. 拒绝多路线批量连跑与 CLI 确认门禁
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tasks.navigator import PickupIsolationConfig  # noqa: E402
from tasks.route_runner import execute_single_route_trial  # noqa: E402
from tasks.safety_guard import (  # noqa: E402
    HARD_MAX_ROUTE_TIMEOUT_S,
    HARD_MAX_STEP_DURATION,
    HARD_MAX_WAYPOINT_TIMEOUT_S,
    MOVEMENT_KEYS,
    RouteSafetyGuard,
    SafetyBreakerConfig,
    SafetyTripError,
    V34NavParams,
    WaypointFailedError,
)


class FakeRouteTask:
    def __init__(self):
        self.released = []
        self.logs = []

    def send_key_up(self, key, **kwargs):
        self.released.append(key)

    def log_info(self, msg, **kwargs):
        self.logs.append(msg)


class FakeRouteNav:
    """离线模拟 Navigator，按路点脚本化返回到达、单点失败、拾取或全局熔断。"""

    def __init__(self, goto_behaviors=None, pickup_behaviors=None):
        self.goto_behaviors = dict(goto_behaviors or {})
        self.pickup_behaviors = dict(pickup_behaviors or {})
        self.teleported = []
        self.visited_targets = []
        self._wp_call = 0

    def teleport(self, station):
        self.teleported.append(station)

    def goto(self, target, tolerance=5, jump=False, safety_guard=None,
             max_stalled_steps=4, max_nav_step_duration=2.5):
        self._wp_call += 1
        idx = self._wp_call
        self.visited_targets.append((idx, tuple(target)))
        behavior = self.goto_behaviors.get(idx, 'reach')
        if behavior == 'stalled':
            raise WaypointFailedError('waypoint_stalled', '模拟卡死')
        if behavior == 'timeout':
            raise WaypointFailedError('waypoint_timeout', '模拟单路点超时')
        if behavior == 'emergency_stop':
            if safety_guard is not None:
                safety_guard.tripped = True
                safety_guard.trip_reason = 'emergency_stop'
            raise SafetyTripError('emergency_stop')
        return tuple(target)

    def pick_isolated_target(self, max_steps=12, config=None, detector=None,
                             motion_estimator=None, on_decision=None, safety_guard=None):
        idx = self._wp_call
        if on_decision is not None:
            on_decision(0, None, np.zeros((540, 960, 3), dtype=np.uint8))
        beh = self.pickup_behaviors.get(idx, 'picked')
        if beh == 'picked':
            return {
                'status': 'picked',
                'picked': True,
                'reason': 'verified_isolated_pickup',
                'steps': 5,
                'coordinate_mode': 'relative_displacement',
                'cumulative_relative_displacement': (4.0, -42.0),
                'history': [],
            }
        return {
            'status': 'aborted',
            'picked': False,
            'reason': beh,
            'steps': 3,
            'coordinate_mode': 'relative_displacement',
            'cumulative_relative_displacement': (0.0, 0.0),
            'history': [],
        }


class V34ParamsAndGuardTest(unittest.TestCase):
    def test_v34_nav_params_loads_config_and_maps_to_isolation_config(self):
        params = V34NavParams.from_json()
        self.assertAlmostEqual(89.0, params.px_per_sec)
        self.assertAlmostEqual(0.35, params.max_step_duration)
        self.assertAlmostEqual(2.5, params.max_nav_step_duration)
        self.assertAlmostEqual(45.0, params.min_isolation_dist)
        iso = PickupIsolationConfig.from_nav_params(params)
        self.assertAlmostEqual(89.0, iso.px_per_sec)
        self.assertAlmostEqual(0.35, iso.normal_max_duration)
        self.assertAlmostEqual(32.0, iso.assoc_radius)

    def test_v34_params_clamps_unsafe_values(self):
        p = V34NavParams(max_step_duration=9.0, waypoint_timeout_s=999.0, route_timeout_s=9999.0)
        self.assertEqual(HARD_MAX_STEP_DURATION, p.max_step_duration)
        self.assertEqual(HARD_MAX_WAYPOINT_TIMEOUT_S, p.waypoint_timeout_s)
        self.assertEqual(HARD_MAX_ROUTE_TIMEOUT_S, p.route_timeout_s)

    def test_route_safety_guard_distinguishes_waypoint_vs_route_timeout_and_saves_snapshot(self):
        now = {'t': 0.0}
        guard = RouteSafetyGuard(
            config=SafetyBreakerConfig(timeout_s=10.0),
            hotkey_probe=lambda: False,
            foreground_probe=lambda: True,
            clock=lambda: now['t'],
            route_timeout_s=30.0,
            waypoint_timeout_s=10.0,
        )
        # 12s -> 仅触发单路点超时，不是全局硬熔断
        now['t'] = 12.0
        ok, reason = guard.check()
        self.assertFalse(ok)
        self.assertEqual('waypoint_timeout', reason)
        self.assertFalse(guard.is_global_trip())

        # 重置单路点计时器后恢复正常
        guard.reset_waypoint_timer()
        ok, reason = guard.check()
        self.assertTrue(ok)
        self.assertIsNone(reason)

        # 31s -> 触发路线总超时（全局硬熔断，重置路点计时器不得清除）
        now['t'] = 31.0
        ok, reason = guard.check()
        self.assertFalse(ok)
        self.assertEqual('route_timeout', reason)
        self.assertTrue(guard.is_global_trip())
        guard.reset_waypoint_timer()
        self.assertTrue(guard.is_global_trip())

        with tempfile.TemporaryDirectory() as tmp:
            frame = np.zeros((540, 960, 3), dtype=np.uint8)
            snap = guard.save_fault_snapshot(Path(tmp), {'step': 3}, frame=frame)
            self.assertTrue(snap.is_file())
            self.assertTrue((Path(tmp) / 'fault_frame.png').is_file())
            data = json.loads(snap.read_text(encoding='utf-8'))
            self.assertEqual('route_timeout', data['trip_reason'])
            self.assertFalse(data['auto_restart_allowed'])


class SingleRouteTrialStateMachineTest(unittest.TestCase):
    def test_single_waypoint_failure_is_isolated_and_route_completes(self):
        task = FakeRouteTask()
        # P1.json 共 6 个航点：第 2 个卡死、第 4 个超时，其余 4 个正常到达
        nav = FakeRouteNav(
            goto_behaviors={2: 'stalled', 4: 'timeout'},
            pickup_behaviors={3: 'picked', 5: 'isolation_violated', 6: 'picked'},
        )
        guard = RouteSafetyGuard(hotkey_probe=lambda: False, foreground_probe=lambda: True)
        with tempfile.TemporaryDirectory() as tmp:
            summary = execute_single_route_trial(
                task, nav, 'P1.json', safety_guard=guard, out_dir=Path(tmp)
            )
            self.assertEqual('completed_with_skips', summary['status'])
            self.assertEqual(6, summary['waypoints_total'])
            self.assertEqual(4, summary['waypoints_reached'])
            self.assertEqual(2, summary['waypoints_skipped'])
            self.assertEqual('relative_displacement', summary['coordinate_mode_local'])
            self.assertEqual(2, summary['pickups_succeeded'])
            self.assertFalse(summary['auto_restart_allowed'])
            self.assertTrue((Path(tmp) / 'route_trial_summary.json').is_file())
            self.assertTrue((Path(tmp) / 'route_trial_steps.jsonl').is_file())

    def test_global_emergency_stop_halts_entire_route_and_writes_fault_snapshot(self):
        task = FakeRouteTask()
        nav = FakeRouteNav(goto_behaviors={2: 'emergency_stop'})
        guard = RouteSafetyGuard(hotkey_probe=lambda: False, foreground_probe=lambda: True)
        with tempfile.TemporaryDirectory() as tmp:
            summary = execute_single_route_trial(
                task, nav, 'P1.json', safety_guard=guard, out_dir=Path(tmp)
            )
            self.assertEqual('tripped', summary['status'])
            self.assertEqual('emergency_stop', summary['safety']['trip_reason'])
            self.assertTrue(summary['safety']['is_global_trip'])
            # 第 2 个路点急停后，绝不继续执行第 3-6 个路点
            self.assertEqual(2, len(nav.visited_targets))
            self.assertTrue(set(MOVEMENT_KEYS).issubset(set(task.released)))
            self.assertTrue((Path(tmp) / 'fault_snapshot.json').is_file())

    def test_rejects_multi_route_batch_execution(self):
        with self.assertRaises(ValueError):
            execute_single_route_trial(FakeRouteTask(), FakeRouteNav(), 'P1.json,P2.json')

    def test_cli_gate_refuses_live_without_confirmation_and_allows_dry_run(self):
        p_deny = subprocess.run(
            [sys.executable, str(ROOT / 'tools' / 'route_trial.py'), '--route', 'P1.json'],
            capture_output=True, text=True,
        )
        self.assertEqual(2, p_deny.returncode)
        self.assertIn('--confirm-single-route', p_deny.stdout)

        with tempfile.TemporaryDirectory() as tmp:
            p_dry = subprocess.run(
                [sys.executable, str(ROOT / 'tools' / 'route_trial.py'),
                 '--route', 'P1.json', '--dry-run', '--out', tmp],
                capture_output=True, text=True,
            )
            self.assertEqual(0, p_dry.returncode, p_dry.stderr)
            self.assertTrue((Path(tmp) / 'route_trial_preview.json').is_file())


if __name__ == '__main__':
    unittest.main(verbosity=2)
