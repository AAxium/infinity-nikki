"""V3.5 多路线（P1–P8）分批验证与汇总脚本（支持全量离线仿真与实机人工监护分批试跑）。

严格安全约束：
1. 先离线全量仿真（`--mode offline-sim --batch all`）：验证 P1–P8 全部路线加载、状态机流转、
   低频开图触发、路线间状态彻底重置与熔断隔离。
2. 后实机分批监护（`--mode live --batch p1-p3 --confirm-supervised-batch`，确认稳定后再跑
   `--batch p4-p8 --confirm-supervised-batch`）：严禁首次直接无人值守全量 P1–P8 连跑。
3. 任一路线触发全局熔断（F12/End、控制台急停、窗口失焦、路线总超时）时，立即释放全部键鼠
   并中止后续批次，绝不带故障继续跑下一条路线。

用法：
    # 1. P1–P8 离线全量仿真
    python tools/route_batch_verify.py --mode offline-sim --batch all

    # 2. 实机分批人工监护（第一批 P1–P3）
    python tools/route_batch_verify.py --mode live --batch p1-p3 --confirm-supervised-batch --bring-to-front

    # 3. 实机分批人工监护（第二批 P4–P8）
    python tools/route_batch_verify.py --mode live --batch p4-p8 --confirm-supervised-batch --bring-to-front
"""
import argparse
from datetime import datetime
import json
import math
import os
from pathlib import Path
import sys
import time
from typing import Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tasks.navigator import (  # noqa: E402
    MapOpenPolicyConfig,
    MapOpenTelemetry,
    NavigationStepDecision,
    Navigator,
    PickupState,
    evaluate_map_open_decision,
)
from tasks.route_runner import (  # noqa: E402
    execute_multi_route_batch,
    load_stations,
)
from tasks.safety_guard import (  # noqa: E402
    DEFAULT_V3_RUNTIME_STATE_FILE,
    RouteSafetyGuard,
    SafetyBreakerConfig,
    SafetyTripError,
    V34NavParams,
    WaypointFailedError,
    clear_console_emergency_stop,
    is_console_emergency_stop_active,
    make_hwnd_foreground_probe,
)

BATCH_PRESETS: Dict[str, List[str]] = {
    'p1-p3': ['P1.json', 'P2.json', 'P3.json'],
    'p4-p8': ['P4.json', 'P5.json', 'P6.json', 'P7.json', 'P8.json'],
    'all': [f'P{i}.json' for i in range(1, 9)],
}


def resolve_batch_routes(batch: str, routes_arg: Optional[str] = None) -> Tuple[str, List[str]]:
    """解析批次预设或逗号分隔的路线列表。"""
    if routes_arg:
        raw = [r.strip() for r in routes_arg.split(',') if r.strip()]
        normalized = [r if r.endswith('.json') else f'{r}.json' for r in raw]
        return 'custom', normalized
    key = (batch or 'all').strip().lower()
    if key not in BATCH_PRESETS:
        raise ValueError(f'未知批次预设: {batch}（可选: {", ".join(BATCH_PRESETS)}）')
    return key, list(BATCH_PRESETS[key])


class SimClock:
    """确定性单调仿真时钟，用于离线验证低频开图冷却、路点耗时与路线总超时。"""

    def __init__(self, start: float = 100.0):
        self.now = float(start)

    def __call__(self) -> float:
        return self.now

    def advance(self, dt: float):
        self.now += max(0.0, float(dt))


class OfflineSimTask:
    """离线仿真任务桩：记录键鼠释放与日志，不发送任何真实系统输入。"""

    def __init__(self):
        self.released_keys: List[str] = []
        self.released_mouse: List[str] = []
        self.logs: List[str] = []

    def send_key_up(self, key, **kwargs):
        self.released_keys.append(str(key))

    def send_mouse_up(self, button, **kwargs):
        self.released_mouse.append(str(button))

    def world_visible(self) -> bool:
        return True

    def log_info(self, message, **kwargs):
        self.logs.append(str(message))


class OfflineSimNavigator:
    """离线高保真导航仿真器：驱动真实低频开图策略与安全熔断检查，覆盖 P1–P8 全部航点。"""

    def __init__(
        self,
        clock: SimClock,
        anchors: Dict[str, Tuple[float, float]],
        map_policy: MapOpenPolicyConfig,
        inject_trip_route: Optional[str] = None,
        inject_trip_reason: str = 'emergency_stop',
        inject_skip_waypoint: Optional[Tuple[str, int]] = None,
    ):
        self._clock = clock
        self.anchors = dict(anchors)
        self.map_policy = map_policy
        self.map_telemetry = MapOpenTelemetry()
        self._map_is_open = False
        self._last_known_pos: Optional[Tuple[float, float]] = None
        self._pos_is_exact = False
        self._last_open_ts: Optional[float] = None
        self._motion_degraded_streak = 0
        self._current_route_name = ''
        self._wp_seq = 0
        self.reset_count = 0
        self.teleported_stations: List[str] = []
        self.inject_trip_route = inject_trip_route
        self.inject_trip_reason = inject_trip_reason
        self.inject_skip_waypoint = inject_skip_waypoint

    def reset_navigation_state(self):
        self.map_telemetry.reset()
        self._map_is_open = False
        self._last_known_pos = None
        self._pos_is_exact = False
        self._last_open_ts = None
        self._motion_degraded_streak = 0
        self._wp_seq = 0
        self.reset_count += 1

    def open_map(self, reason: str = 'anomaly_recovery', is_teleport: bool = False):
        now = float(self._clock())
        if not self._map_is_open:
            self._last_open_ts = now
            self.map_telemetry.record_open(reason, now, is_teleport=is_teleport)
        self._map_is_open = True
        self._clock.advance(0.6)

    def close_map(self):
        self._map_is_open = False
        self._clock.advance(0.3)

    def teleport(self, station: str):
        self.teleported_stations.append(station)
        pos = self.anchors.get(station) or (0.0, 0.0)
        self._last_known_pos = (float(pos[0]), float(pos[1]))
        self._pos_is_exact = True
        self._map_is_open = False
        self._clock.advance(1.5)

    def goto(
        self,
        target,
        tolerance: int = 5,
        jump: bool = False,
        safety_guard: Optional[RouteSafetyGuard] = None,
        max_stalled_steps: int = 4,
        max_nav_step_duration: float = 2.5,
        map_policy: Optional[MapOpenPolicyConfig] = None,
        motion_estimator=None,
    ):
        self._wp_seq += 1
        policy = map_policy or self.map_policy
        tx, ty = float(target[0]), float(target[1])

        if self.inject_trip_route and self._current_route_name == self.inject_trip_route and self._wp_seq == 2:
            if safety_guard is not None:
                safety_guard.tripped = True
                safety_guard.trip_reason = self.inject_trip_reason
            raise SafetyTripError(self.inject_trip_reason)

        if (
            self.inject_skip_waypoint is not None
            and self._current_route_name == self.inject_skip_waypoint[0]
            and self._wp_seq == self.inject_skip_waypoint[1]
        ):
            raise WaypointFailedError('waypoint_stalled', '离线仿真注入单路点卡死')

        cur_x, cur_y = self._last_known_pos if self._last_known_pos is not None else (tx, ty)
        blind_steps = 0
        blind_disp = 0.0

        for _step in range(30):
            if safety_guard is not None:
                ok, reason = safety_guard.check()
                if not ok:
                    if reason in ('emergency_stop', 'console_emergency_stop', 'window_focus_lost', 'route_timeout'):
                        raise SafetyTripError(reason)
                    raise WaypointFailedError(reason or 'waypoint_timeout')

            dist = math.hypot(tx - cur_x, ty - cur_y)
            elapsed_open = (
                float(self._clock()) - self._last_open_ts
                if self._last_open_ts is not None
                else 999.0
            )
            should_open, open_reason = evaluate_map_open_decision(
                policy,
                has_known_pos=self._last_known_pos is not None,
                pos_is_exact=self._pos_is_exact,
                est_distance=dist,
                tolerance=tolerance,
                blind_steps=blind_steps,
                blind_disp_map_px=blind_disp,
                elapsed_since_open_s=elapsed_open,
                motion_degraded_streak=self._motion_degraded_streak,
                anomaly_detected=False,
            )
            if should_open:
                self.open_map(reason=open_reason or 'anomaly_recovery', is_teleport=False)
                self._pos_is_exact = True
                blind_steps = 0
                blind_disp = 0.0
                self.close_map()
                if dist <= float(tolerance):
                    self._last_known_pos = (cur_x, cur_y)
                    return (round(cur_x, 2), round(cur_y, 2))
            elif self._pos_is_exact and dist <= float(tolerance):
                self._last_known_pos = (cur_x, cur_y)
                return (round(cur_x, 2), round(cur_y, 2))

            # 航位推算步进
            speed = max(1.0, float(policy.map_px_per_walk_sec))
            step_dur = min(float(max_nav_step_duration), max(0.3, dist / speed))
            step_dist = min(dist, step_dur * speed)
            if dist > 1e-6:
                cur_x += (tx - cur_x) / dist * step_dist
                cur_y += (ty - cur_y) / dist * step_dist
            self._clock.advance(step_dur)
            self._last_known_pos = (cur_x, cur_y)
            self._pos_is_exact = False
            blind_steps += 1
            blind_disp += step_dist

        raise WaypointFailedError('waypoint_stalled', '离线仿真超过最大步数未到达')

    def pick_isolated_target(
        self,
        max_steps: int = 12,
        config=None,
        detector=None,
        motion_estimator=None,
        on_decision=None,
        safety_guard: Optional[RouteSafetyGuard] = None,
    ):
        if safety_guard is not None:
            ok, reason = safety_guard.check()
            if not ok:
                return {
                    'status': 'aborted',
                    'picked': False,
                    'reason': reason or 'safety_tripped',
                    'steps': 0,
                    'coordinate_mode': 'relative_displacement',
                    'cumulative_relative_displacement': (0.0, 0.0),
                    'history': [],
                }
        self._clock.advance(1.2)
        history = [
            NavigationStepDecision(
                state=PickupState.LOCKED,
                action='walk',
                locked_target=(486.0, 310.0),
                dist_to_feet=62.0,
                stable_frames=3,
                reason='approach_isolated_target',
                motion_ok=True,
                motion_reason='ok',
                relative_displacement=(2.5, -24.0),
            ),
            NavigationStepDecision(
                state=PickupState.PICKED,
                action='done',
                locked_target=(484.0, 336.0),
                dist_to_feet=28.0,
                stable_frames=4,
                reason='verified_isolated_pickup',
                motion_ok=True,
                motion_reason='ok',
                relative_displacement=(1.5, -18.0),
            ),
        ]
        if on_decision is not None:
            for idx, dec in enumerate(history):
                on_decision(idx, dec, None)
        return {
            'status': 'picked',
            'picked': True,
            'reason': 'verified_isolated_pickup',
            'steps': len(history),
            'coordinate_mode': 'relative_displacement',
            'cumulative_relative_displacement': (4.0, -42.0),
            'history': history,
        }


def run_offline_simulation(
    routes: Sequence[str],
    batch_name: str = 'all',
    params_path: Optional[Path] = None,
    out_dir: Optional[Path] = None,
    runtime_state_path: Optional[Path] = None,
    inject_trip_route: Optional[str] = None,
    inject_trip_reason: str = 'emergency_stop',
    inject_skip_waypoint: Optional[Tuple[str, int]] = None,
) -> Dict:
    """运行 P1–P8 离线全量仿真（不发送任何键鼠，使用确定性时钟与真实低频开图策略）。"""
    params = V34NavParams.from_json(params_path)
    map_policy = MapOpenPolicyConfig.from_json(params_path)
    stations = load_stations()
    clock = SimClock(start=100.0)
    task = OfflineSimTask()
    nav = OfflineSimNavigator(
        clock=clock,
        anchors=stations,
        map_policy=map_policy,
        inject_trip_route=inject_trip_route,
        inject_trip_reason=inject_trip_reason,
        inject_skip_waypoint=inject_skip_waypoint,
    )
    guard = RouteSafetyGuard(
        config=SafetyBreakerConfig(
            timeout_s=params.waypoint_timeout_s,
            max_step_duration=params.max_step_duration,
            max_steps=params.max_pickup_steps,
            max_degraded_steps=params.max_degraded_steps,
            poll_interval_s=params.poll_interval_s,
        ),
        hotkey_probe=lambda: False,
        console_stop_probe=lambda: False,
        foreground_probe=lambda: True,
        clock=clock,
        route_timeout_s=params.route_timeout_s,
        waypoint_timeout_s=params.waypoint_timeout_s,
    )

    def _nav_for_route(route_name: str, _idx: int):
        nav._current_route_name = route_name if route_name.endswith('.json') else f'{route_name}.json'
        return nav

    return execute_multi_route_batch(
        route_names=routes,
        task=task,
        nav=nav,
        nav_params=params,
        map_policy=map_policy,
        safety_guard=guard,
        out_dir=out_dir,
        skip_teleport=False,
        runtime_state_path=runtime_state_path,
        batch_name=batch_name,
        run_mode='batch_offline_sim',
        nav_factory=_nav_for_route,
    )


def format_markdown_table(summary: Dict) -> str:
    """把批次汇总格式化为 Markdown 表格，便于验收报告直接引用。"""
    lines = [
        '| 路线 | 状态 | 耗时(s) | 路点到达 | 到达率 | 拾取成功 | 拾取率 | 开图次数(含传送) | 熔断/跳过原因 |',
        '|---|---|---:|---|---:|---|---:|---|---|',
    ]
    for r in summary.get('routes') or []:
        route = r.get('route', '-')
        status = r.get('status', '-')
        elapsed = r.get('elapsed_s', '-')
        wp_str = f"{r.get('waypoints_reached', 0)}/{r.get('waypoints_total', 0)}"
        arr = f"{r.get('arrival_rate', 0.0) * 100:.1f}%"
        p_att = r.get('pickups_attempted', 0)
        p_ok = r.get('pickups_succeeded', 0)
        p_rate = f"{r['pickup_success_rate'] * 100:.1f}%" if r.get('pickup_success_rate') is not None else '—'
        m_stats = r.get('map_open_stats') or {}
        m_opens = f"{m_stats.get('total_map_opens', 0)} ({m_stats.get('total_map_opens_including_teleport', m_stats.get('total_map_opens', 0))})"
        reason = r.get('abort_reason') or (r.get('safety') or {}).get('trip_reason') or '无'
        if reason == '无' and r.get('waypoints_skipped', 0) > 0:
            skips = [f"WP{s['index']}:{s.get('skip_reason')}" for s in (r.get('steps') or []) if s.get('status') == 'skipped']
            reason = '; '.join(skips) or 'skipped'
        lines.append(f'| {route} | {status} | {elapsed} | {wp_str} | {arr} | {p_ok}/{p_att} | {p_rate} | {m_opens} | {reason} |')
    return '\n'.join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description='V3.5 多路线 P1–P8 分批验证与汇总工具')
    ap.add_argument('--mode', choices=('offline-sim', 'live'), default='offline-sim',
                    help='执行模式：offline-sim（离线仿真，默认）或 live（实机人工监护分批）')
    ap.add_argument('--batch', default='all', choices=('p1-p3', 'p4-p8', 'all'),
                    help='预置批次（离线默认 all；实机必须先 p1-p3，稳定后再 p4-p8）')
    ap.add_argument('--routes', default=None, help='自定义逗号分隔路线列表，如 P1.json,P2.json')
    ap.add_argument('--params', default=None, help='参数 JSON 路径（默认 configs/v34_nav_params.json）')
    ap.add_argument('--confirm-supervised-batch', action='store_true',
                    help='人工确认在监护下执行实机分批试跑')
    ap.add_argument('--allow-full-after-supervised', action='store_true',
                    help='仅在分批监护验收通过后，显式允许实机执行全量 all 批次')
    ap.add_argument('--clear-estop', action='store_true', help='启动实机批次前显式解除控制台急停锁定')
    ap.add_argument('--bring-to-front', action='store_true', help='实机挂载后尝试置前游戏窗口')
    ap.add_argument('--wait-foreground', type=float, default=15.0, help='等待人工切回游戏窗口秒数')
    ap.add_argument('--out', default=None, help='输出目录（默认 logs/route_batch/<时间戳>_<模式>_<批次>）')
    ap.add_argument('--publish-runtime-state', action='store_true',
                    help='离线仿真时也写入 logs/control/v3_runtime_state.json（默认仅 live 写入）')
    args = ap.parse_args(argv)

    batch_name, routes = resolve_batch_routes(args.batch, args.routes)
    params_file = Path(args.params) if args.params else None
    out_dir = Path(args.out) if args.out else (
        ROOT / 'logs' / 'route_batch' / f'{datetime.now().strftime("%Y%m%d_%H%M%S")}_{args.mode}_{batch_name}'
    )

    if args.mode == 'offline-sim':
        state_path = DEFAULT_V3_RUNTIME_STATE_FILE if args.publish_runtime_state else None
        summary = run_offline_simulation(
            routes=routes,
            batch_name=batch_name,
            params_path=params_file,
            out_dir=out_dir,
            runtime_state_path=state_path,
        )
        print(format_markdown_table(summary), flush=True)
        print(f'\n[BatchVerify] 离线仿真完成: status={summary["status"]}, out={out_dir}', flush=True)
        return 0

    # 实机分批监护硬门禁
    if not args.confirm_supervised_batch:
        print('拒绝执行实机多路线批次：必须显式传入 --confirm-supervised-batch 并在人工监护下运行。', flush=True)
        return 2
    if len(routes) > 5 and not args.allow_full_after_supervised:
        print(
            '拒绝首次实机全量连跑：请先分批执行 --batch p1-p3，确认稳定后再执行 --batch p4-p8；'
            '若分批已通过需全量复验，请显式附加 --allow-full-after-supervised。',
            flush=True,
        )
        return 2

    if args.clear_estop:
        clear_console_emergency_stop()
    estop_active, estop_info = is_console_emergency_stop_active()
    if estop_active:
        print(f'拒绝启动：控制台安全急停仍处于锁定状态 ({estop_info})，请先在控制台解除急停或加 --clear-estop。', flush=True)
        return 2

    from tasks.daily_ui import DeviceUI
    from tools.capture_dataset import attach_window, build_runtime
    from tools.route_trial import LiveRouteTaskAdapter

    params = V34NavParams.from_json(params_file)
    map_policy = MapOpenPolicyConfig.from_json(params_file)
    runtime = build_runtime()
    hwnd, pid = attach_window(runtime)
    if args.bring_to_front:
        try:
            import ctypes
            ctypes.windll.user32.SetForegroundWindow(int(hwnd))
            time.sleep(0.3)
        except Exception:
            pass

    fg_probe = make_hwnd_foreground_probe(hwnd)
    if not fg_probe() and args.wait_foreground > 0:
        print(f'[BatchVerify] 游戏窗口尚未置前，等待人工切到游戏窗口（最多 {args.wait_foreground:.0f}s）...', flush=True)
        deadline = time.monotonic() + float(args.wait_foreground)
        while time.monotonic() < deadline:
            if fg_probe():
                time.sleep(0.4)
                break
            time.sleep(0.25)
    if not fg_probe():
        print('[BatchVerify] 等待超时：游戏窗口仍不在前台，已安全中止（未发送任何键鼠）。', flush=True)
        sys.stdout.flush()
        os._exit(2)

    print(
        f'[BatchVerify] 实机分批监护启动: hwnd={hwnd} pid={pid} batch={batch_name} '
        f'routes={routes} 急停=F12/End/控制台急停',
        flush=True,
    )
    rc = 0
    try:
        ocr_lib = getattr(runtime.task_executor, 'ocr_lib', None)
        if callable(ocr_lib):
            ocr_lib = ocr_lib()
        if ocr_lib is None:
            from onnxocr.onnx_paddleocr import ONNXPaddleOcr
            ocr_lib = ONNXPaddleOcr(use_angle_cls=False, use_gpu=False)
        task = LiveRouteTaskAdapter(DeviceUI(runtime.device_manager, ocr_lib))
        nav = Navigator(task, anchors=load_stations(), map_policy=map_policy)
        guard = RouteSafetyGuard(
            config=SafetyBreakerConfig(
                timeout_s=params.waypoint_timeout_s,
                max_step_duration=params.max_step_duration,
                max_steps=params.max_pickup_steps,
                max_degraded_steps=params.max_degraded_steps,
                poll_interval_s=params.poll_interval_s,
            ),
            foreground_probe=fg_probe,
            route_timeout_s=params.route_timeout_s,
            waypoint_timeout_s=params.waypoint_timeout_s,
        )
        summary = execute_multi_route_batch(
            route_names=routes,
            task=task,
            nav=nav,
            nav_params=params,
            map_policy=map_policy,
            safety_guard=guard,
            out_dir=out_dir,
            runtime_state_path=DEFAULT_V3_RUNTIME_STATE_FILE,
            batch_name=batch_name,
            run_mode='batch_live',
        )
        print(format_markdown_table(summary), flush=True)
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(rc)


if __name__ == '__main__':
    sys.exit(main())
