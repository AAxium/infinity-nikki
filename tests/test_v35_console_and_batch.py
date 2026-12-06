"""V3.5 多路线 P1–P8 分批验证、路线间状态隔离与控制台集成离线单元测试。

覆盖：
  1. P1–P8 全部 8 条路线离线全量仿真（加载、航点状态机、低频开图统计、路线间状态重置）
  2. 任一路线触发全局熔断（F12/End 或控制台急停）立即释放键鼠并中止后续批次，严禁带故障续跑
  3. 单路点卡死跳过隔离不影响后续路点及下一条路线
  4. 控制台急停 API 与 tasks/safety_guard.py 直接联动（同级优先、CSRF 守卫、急停锁定阻断启动、人工解除）
  5. 控制台 /api/v3/status、/api/v3/params、/api/snapshot 契约与前端挂点完整性
  6. tools/route_batch_verify.py 实机分批监护门禁（未确认拒绝、首次全量连跑拒绝）
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from console import control, data  # noqa: E402
from tasks.route_runner import reset_route_execution_state  # noqa: E402
from tasks.safety_guard import (  # noqa: E402
    DEFAULT_EMERGENCY_STOP_FILE,
    GLOBAL_TRIP_REASONS,
    RouteSafetyGuard,
    SafetyBreakerConfig,
    SafetyTripError,
    clear_console_emergency_stop,
    default_console_stop_probe,
    is_console_emergency_stop_active,
    trigger_console_emergency_stop,
)
from tools.route_batch_verify import (  # noqa: E402
    BATCH_PRESETS,
    OfflineSimTask,
    SimClock,
    resolve_batch_routes,
    run_offline_simulation,
)


class P1ToP8OfflineBatchSimulationTest(unittest.TestCase):
    """P1–P8 离线全量仿真与路线间状态隔离验证。"""

    def test_p1_to_p8_all_routes_complete_with_low_freq_map_opens(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / 'batch_all'
            state_path = Path(tmp) / 'v3_runtime_state.json'
            summary = run_offline_simulation(
                routes=BATCH_PRESETS['all'],
                batch_name='all',
                out_dir=out_dir,
                runtime_state_path=state_path,
            )
            self.assertEqual('completed', summary['status'])
            self.assertEqual(8, summary['routes_executed'])
            self.assertEqual(0, summary['routes_not_run'])
            self.assertEqual(48, summary['waypoints_total'])
            self.assertEqual(48, summary['waypoints_reached'])
            self.assertEqual(0, summary['waypoints_skipped'])
            self.assertAlmostEqual(1.0, summary['overall_arrival_rate'])
            self.assertGreater(summary['pickups_attempted'], 0)
            self.assertAlmostEqual(1.0, summary['overall_pickup_success_rate'])
            self.assertEqual(8, summary['inter_route_resets'])
            self.assertGreater(summary['total_map_opens'], 0)
            self.assertTrue((out_dir / 'batch_summary.json').is_file())
            self.assertTrue(state_path.is_file())

            # 每条路线均独立落盘 route_trial_summary.json 且状态正常
            for idx, r in enumerate(summary['routes'], 1):
                self.assertEqual(f'P{idx}.json', r['route'])
                self.assertEqual('completed', r['status'])
                self.assertTrue((out_dir / f'P{idx}' / 'route_trial_summary.json').is_file())

    def test_global_safety_trip_aborts_remaining_routes_immediately(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / 'batch_trip'
            summary = run_offline_simulation(
                routes=BATCH_PRESETS['p1-p3'],
                batch_name='p1-p3',
                out_dir=out_dir,
                inject_trip_route='P2.json',
                inject_trip_reason='console_emergency_stop',
            )
            self.assertEqual('aborted_on_safety_trip', summary['status'])
            self.assertEqual('P2.json', summary['aborted_by_route'])
            self.assertEqual('console_emergency_stop', summary['aborted_reason'])
            self.assertEqual(2, summary['routes_executed'])
            self.assertEqual(1, summary['routes_not_run'])

            r1, r2, r3 = summary['routes']
            self.assertEqual('completed', r1['status'])
            self.assertEqual('tripped', r2['status'])
            self.assertTrue(r2['safety']['is_global_trip'])
            self.assertIsNotNone(r2['safety']['fault_snapshot'])
            self.assertTrue(Path(r2['safety']['fault_snapshot']).is_file())
            # P3 绝不允许带故障继续运行
            self.assertEqual('not_run', r3['status'])
            self.assertIn('aborted_after_safety_trip:P2.json:console_emergency_stop', r3['abort_reason'])

    def test_single_waypoint_skip_isolated_without_aborting_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = run_offline_simulation(
                routes=['P1.json', 'P2.json'],
                batch_name='custom',
                out_dir=Path(tmp) / 'batch_skip',
                inject_skip_waypoint=('P1.json', 3),
            )
            self.assertEqual('completed_with_skips', summary['status'])
            self.assertEqual(2, summary['routes_executed'])
            self.assertEqual(1, summary['waypoints_skipped'])
            self.assertEqual('completed_with_skips', summary['routes'][0]['status'])
            self.assertEqual('completed', summary['routes'][1]['status'])

    def test_reset_route_execution_state_refuses_reset_after_global_trip(self):
        task = OfflineSimTask()
        guard = RouteSafetyGuard(
            config=SafetyBreakerConfig(),
            hotkey_probe=lambda: False,
            console_stop_probe=lambda: True,
            foreground_probe=lambda: True,
            clock=SimClock(10.0),
        )
        ok, reason = guard.check()
        self.assertFalse(ok)
        self.assertEqual('console_emergency_stop', reason)
        self.assertIn(reason, GLOBAL_TRIP_REASONS)
        with self.assertRaises(SafetyTripError):
            reset_route_execution_state(task, nav=None, safety_guard=guard)
        self.assertIn('w', task.released_keys)
        self.assertIn('left', task.released_mouse)


class ConsoleEmergencyStopAndApiTest(unittest.TestCase):
    """控制台安全急停联动、V3 状态与参数 API 验证。"""

    def setUp(self):
        self.backup_state = control.STATE_FILE.read_text(encoding='utf-8') if control.STATE_FILE.exists() else None
        self.backup_estop = (
            DEFAULT_EMERGENCY_STOP_FILE.read_text(encoding='utf-8')
            if DEFAULT_EMERGENCY_STOP_FILE.exists()
            else None
        )
        clear_console_emergency_stop()

    def tearDown(self):
        if self.backup_state is not None:
            control.STATE_FILE.write_text(self.backup_state, encoding='utf-8')
        else:
            control.STATE_FILE.unlink(missing_ok=True)
        if self.backup_estop is not None:
            DEFAULT_EMERGENCY_STOP_FILE.parent.mkdir(parents=True, exist_ok=True)
            DEFAULT_EMERGENCY_STOP_FILE.write_text(self.backup_estop, encoding='utf-8')
        else:
            clear_console_emergency_stop()

    def test_console_emergency_stop_trips_safety_guard_same_priority_as_hotkey(self):
        with tempfile.TemporaryDirectory() as tmp:
            sig = Path(tmp) / 'emergency_stop.json'
            guard = RouteSafetyGuard(
                config=SafetyBreakerConfig(),
                hotkey_probe=lambda: False,
                console_stop_probe=lambda: default_console_stop_probe(sig),
                foreground_probe=lambda: True,
                clock=SimClock(0.0),
            )
            self.assertEqual((True, None), guard.check())

            trigger_console_emergency_stop(
                reason='console_emergency_stop',
                source='test',
                signal_file=sig,
                release_os_keys=False,
            )
            active, info = is_console_emergency_stop_active(sig)
            self.assertTrue(active)
            self.assertEqual('console_emergency_stop', info['reason'])

            ok, reason = guard.check()
            self.assertFalse(ok)
            self.assertEqual('console_emergency_stop', reason)
            self.assertTrue(guard.is_global_trip())

    def test_console_v3_endpoints_and_estop_http_flow(self):
        try:
            from starlette.testclient import TestClient
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f'TestClient 不可用: {exc}')
        from console.server import app

        client = TestClient(app)

        # /api/v3/params 返回 configs/v34_nav_params.json 关键段
        res_p = client.get('/api/v3/params')
        self.assertEqual(200, res_p.status_code)
        params = res_p.json()
        self.assertTrue(params['available'])
        self.assertIn('steering', params)
        self.assertIn('map_open_policy', params)
        self.assertIn('safety_and_route', params)

        # /api/snapshot 包含 v3_status 与 v3_params
        res_s = client.get('/api/snapshot')
        self.assertEqual(200, res_s.status_code)
        snap = res_s.json()
        self.assertIn('v3_status', snap)
        self.assertIn('v3_params', snap)

        # CSRF 守卫：缺少 X-Console 头返回 403
        self.assertEqual(403, client.post('/api/safety/emergency-stop').status_code)
        self.assertEqual(403, client.post('/api/safety/reset').status_code)

        # 触发急停（mock OS 键鼠发送避免影响测试环境）
        with mock.patch('tasks.safety_guard.release_os_input_keys', return_value=7) as mock_rel:
            res_es = client.post('/api/safety/emergency-stop', headers={'X-Console': '1'}, json={})
            self.assertEqual(200, res_es.status_code)
            self.assertTrue(res_es.json()['ok'])
            mock_rel.assert_called_once()

        # 急停锁定后 /api/v3/status 必须反映急停激活
        v3_now = client.get('/api/v3/status').json()
        self.assertTrue(v3_now['safety']['emergency_stop_active'])
        self.assertTrue(v3_now['safety']['tripped'])

        # 急停锁定时拒绝启动新任务
        ok, msg, _ = control.start('tasks.starlight.Task')
        self.assertFalse(ok)
        self.assertIn('急停', msg)

        # 人工解除急停
        res_rst = client.post('/api/safety/reset', headers={'X-Console': '1'})
        self.assertEqual(200, res_rst.status_code)
        self.assertTrue(res_rst.json()['ok'])
        v3_after = client.get('/api/v3/status').json()
        self.assertFalse(v3_after['safety']['emergency_stop_active'])


class BatchCliGuardTest(unittest.TestCase):
    """tools/route_batch_verify.py 实机分批监护门禁验证。"""

    def test_resolve_batch_presets(self):
        name1, r1 = resolve_batch_routes('p1-p3')
        self.assertEqual('p1-p3', name1)
        self.assertEqual(['P1.json', 'P2.json', 'P3.json'], r1)
        name2, r2 = resolve_batch_routes('p4-p8')
        self.assertEqual('p4-p8', name2)
        self.assertEqual(['P4.json', 'P5.json', 'P6.json', 'P7.json', 'P8.json'], r2)

    def test_live_mode_requires_confirm_and_rejects_first_full_batch(self):
        script = str(ROOT / 'tools' / 'route_batch_verify.py')
        r1 = subprocess.run(
            [sys.executable, script, '--mode', 'live', '--batch', 'p1-p3'],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
        )
        self.assertEqual(2, r1.returncode)
        self.assertIn('--confirm-supervised-batch', r1.stdout)

        r2 = subprocess.run(
            [sys.executable, script, '--mode', 'live', '--batch', 'all', '--confirm-supervised-batch'],
            capture_output=True, text=True, encoding='utf-8', errors='replace',
        )
        self.assertEqual(2, r2.returncode)
        self.assertIn('p1-p3', r2.stdout)


if __name__ == '__main__':
    unittest.main(verbosity=2)
