"""按路线 JSON 跑图：routes/*.json 描述锚点 + 航点 + 地标动作，逐步闭环走完并留证据。

路线文件格式（坐标都是 960x540 地图像素，相对「星海」地名标签的偏移，
与 tasks/stardust_route.py 的 STATIONS 同一约定）：
{
  "name": "P2 2 繁星之滨（1）三角到纸鹤区域",
  "station": "繁星之滨",           # 起始传送锚点；缺失时取距首航点最近的锚点
  "tolerance": 5,
  "waypoints": [[61, -178], [-19, -143], [1, -129]],
  "jump": false,                   # 是否需要边跳边走过台阶
  "collect": true,                 # 每步之间尝试拾取地面微尘
  "legs": [                        # 可选：地标语义与动作
    {"at": [61, -178], "label": "繁星之滨·传送塔", "action": "warp", "hint": "传送到繁星之滨"},
    {"at": [-191, -105], "label": "纸鹤台阶", "action": "photo", "hint": "按 P 进相机拍照"}
  ]
}

action 取值：warp（传送）/ collect（拾取）/ photo（拍照）/ place（放摆饰家具）
            / summon（召唤流星）/ claim（回面板领奖）/ 空（纯路径点）。

跑法：
    python -m ok run_task RouteRunner --config config:config
或在 GUI 里选「按路线跑图」，把「路线文件」填成 routes/P2.json。
"""
import json
from datetime import datetime
from pathlib import Path

from tasks.daily import DailyTask, ROOT
from tasks.dust_vision import ground_candidates
from tasks.navigator import MapOpenPolicyConfig, MapOpenTelemetry, Navigator, PickupIsolationConfig
from tasks.safety_guard import (
    DEFAULT_V3_RUNTIME_STATE_FILE,
    GLOBAL_TRIP_REASONS,
    RouteSafetyGuard,
    SafetyBreakerConfig,
    SafetyTripError,
    V34NavParams,
    WaypointFailedError,
    is_console_emergency_stop_active,
)

import map_frame

ROUTES = ROOT / 'routes'

# 需要在到达时执行的动作；只有已经实现的动作才会上报 executed=True
IMPLEMENTED_ACTIONS = ('warp', 'collect')


def load_route(name):
    path, route = map_frame.load_route(name)
    if not route.get('waypoints'):
        hints = '\n  '.join(route.get('hints') or [])
        status = route.get('status')
        marks = route.get('reference_marks') or []
        if status == 'reference-only' and marks:
            raise ValueError(
                f'路线 {path.name} 只有参考坐标，尚未实机标定航点。\n'
                f'参考坐标来自视频录制画面（852x480），只表示标记点的相对布局，'
                f'不能直接当航点——实机分辨率与地图缩放不同，直接跑会走偏。\n'
                f'共 {len(marks)} 个参考标记：{marks[:5]}...\n'
                f'视频提示：\n  {hints}\n'
                f'正确顺序：跑 CalibrateMap 标定锚点 → 实机在地图上点选目标读真实坐标 '
                f'→ 填入 waypoints。')
        raise ValueError(
            f'路线 {path.name} 尚未标定航点（status={status}）。\n'
            f'视频提示：\n  {hints}\n'
            f'先跑 CalibrateMap 标定锚点，再按提示补 waypoints。')
    return path, route


def load_stations():
    """锚点表由 CalibrateMap 生成；缺失时回退到内置的星海锚点。"""
    return map_frame.load_stations()


def plan_legs(route):
    """把 waypoints 与 legs 对齐成执行计划：每个航点带 label/action/hint。"""
    waypoints = [(float(p[0]), float(p[1])) for p in route['waypoints']]
    legs = map_frame.route_legs(route)
    plan = []
    used = set()
    for i, target in enumerate(waypoints, 1):
        match = None
        for j, leg in enumerate(legs):
            if j in used:
                continue
            if abs(leg['at'][0] - target[0]) < .01 and abs(leg['at'][1] - target[1]) < .01:
                match = leg
                used.add(j)
                break
        plan.append(dict(index=i, target=target,
                         label=(match or {}).get('label') or '',
                         action=(match or {}).get('action') or '',
                         hint=(match or {}).get('hint') or ''))
    return plan


def write_v3_runtime_state(payload: dict, state_path: Path = None) -> Path:
    """将 V3 运行态实时快照写入磁盘（供控制台只读轮询）。"""
    path = Path(state_path) if state_path is not None else DEFAULT_V3_RUNTIME_STATE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.json.tmp')
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    tmp.write_text(text, encoding='utf-8')
    tmp.replace(path)
    return path


def reset_route_execution_state(
    task,
    nav,
    safety_guard: RouteSafetyGuard = None,
    motion_estimator=None,
):
    """路线开始前与路线切换前彻底清空上一条路线的追踪缓存、退化计数、开图冷却与键鼠状态。

    若安全熔断器已触发全局熔断（急停/控制台急停/失焦/路线总超时），必须拒绝继续并抛出
    SafetyTripError，严禁带故障重置或继续跑下一条路线。
    """
    if safety_guard is not None:
        safety_guard.release_all_keys(task)
        if safety_guard.is_global_trip():
            raise SafetyTripError(safety_guard.trip_reason or 'safety_tripped')
        if hasattr(safety_guard, 'reset_for_next_route'):
            safety_guard.reset_for_next_route()
    elif task is not None and hasattr(task, 'send_key_up'):
        for key in ('w', 'a', 's', 'd', 'space'):
            try:
                task.send_key_up(key)
            except Exception:
                pass

    if nav is not None:
        if hasattr(nav, 'reset_navigation_state'):
            nav.reset_navigation_state()
        for attr in ('_last_pickup_tracker', '_tracker', '_motion_degraded_streak'):
            if hasattr(nav, attr):
                setattr(nav, attr, 0 if attr.endswith('streak') else None)

    if motion_estimator is not None and hasattr(motion_estimator, 'reset'):
        try:
            motion_estimator.reset()
        except Exception:
            pass


def execute_single_route_trial(
    task,
    nav: Navigator,
    route_name: str,
    nav_params: V34NavParams = None,
    map_policy: MapOpenPolicyConfig = None,
    safety_guard: RouteSafetyGuard = None,
    out_dir: Path = None,
    skip_teleport: bool = False,
    detector=None,
    motion_estimator=None,
    runtime_state_path: Path = None,
    batch_context: dict = None,
    run_mode: str = 'single',
):
    """V3.4/V3.5 单条完整路线受控试跑状态机（带全局硬熔断、单路点失败隔离与故障快照）。

    严格约束：
    - 仅接受单条路线文件名（多路线请经由 `execute_multi_route_batch` 受控调度）；
    - 严格保持 `camera_motion` 的「相对位移」口径，绝不覆盖地图绝对坐标；
    - 任何全局熔断（急停/控制台急停/失焦/路线总超时）立即释放全部按键、写入 `fault_snapshot.json`
      与最近帧，终止整条路线且禁止自动重启；
    - 单个路点超时/卡死/隔离失败时记录跳过原因并安全推进至下一路点。
    """
    if not isinstance(route_name, str) or ',' in route_name:
        raise ValueError('V3.4 仅允许单条路线受控试跑，禁止批量多路线连跑')

    params = nav_params or V34NavParams.from_json()
    m_policy = map_policy or getattr(nav, 'map_policy', None) or MapOpenPolicyConfig.from_json()
    if hasattr(nav, 'reset_navigation_state'):
        nav.reset_navigation_state()
    if hasattr(nav, 'map_policy'):
        nav.map_policy = m_policy
    guard = safety_guard or RouteSafetyGuard(
        config=SafetyBreakerConfig(
            timeout_s=params.waypoint_timeout_s,
            max_step_duration=params.max_step_duration,
            max_steps=params.max_pickup_steps,
            max_degraded_steps=params.max_degraded_steps,
            poll_interval_s=params.poll_interval_s,
        ),
        route_timeout_s=params.route_timeout_s,
        waypoint_timeout_s=params.waypoint_timeout_s,
    )
    iso_cfg = PickupIsolationConfig.from_nav_params(params)

    path, route = load_route(route_name)
    tolerance = int(route.get('tolerance', 5))
    jump = bool(route.get('jump', False))
    collect = bool(route.get('collect', True))
    stations = load_stations()
    plan = plan_legs(route)
    station = map_frame.station_for(route, stations)

    out_path = Path(out_dir) if out_dir is not None else None
    if out_path is not None:
        out_path.mkdir(parents=True, exist_ok=True)

    steps_report = []
    degraded_events = 0
    motion_total_steps = 0
    last_motion_reason = 'ok'
    pickups_attempted = 0
    pickups_succeeded = 0
    waypoints_reached = 0
    waypoints_skipped = 0
    last_pickup_state = 'IDLE'
    last_locked_target = None
    last_pickup_reason = ''
    last_frame = None
    last_context = {'route': str(path.name), 'station': station, 'step_index': 0}

    def _current_map_stats():
        telem = getattr(nav, 'map_telemetry', None)
        elapsed_now = round(guard.route_elapsed_s(), 3)
        stats = (
            telem.summary(total_elapsed_s=elapsed_now)
            if isinstance(telem, MapOpenTelemetry)
            else MapOpenTelemetry().summary(total_elapsed_s=elapsed_now)
        )
        events = stats.get('events') or []
        last_ev = events[-1] if events else None
        stats['last_reason'] = last_ev.get('reason') if last_ev else None
        stats['last_reason_zh'] = last_ev.get('reason_zh') if last_ev else None
        return stats

    def _publish_state(route_status: str, wp_index: int = 0, wp_target=None, wp_label: str = '', wp_action: str = ''):
        if runtime_state_path is None:
            return
        m_stats = _current_map_stats()
        estop_active, _ = is_console_emergency_stop_active()
        degraded_rate = (
            round(degraded_events / motion_total_steps, 4)
            if motion_total_steps > 0
            else 0.0
        )
        payload = {
            'updated_at': datetime.now().isoformat(timespec='seconds'),
            'mode': run_mode,
            'active': route_status == 'running',
            'batch': dict(batch_context) if isinstance(batch_context, dict) else None,
            'route': str(path.name),
            'route_name': route.get('name'),
            'station': station,
            'status': route_status,
            'elapsed_s': round(guard.route_elapsed_s(), 3),
            'waypoint': {
                'index': wp_index,
                'total': len(plan),
                'target': list(wp_target) if wp_target is not None else None,
                'label': wp_label,
                'action': wp_action,
                'reached_count': waypoints_reached,
                'skipped_count': waypoints_skipped,
            },
            'pickup_isolation': {
                'state': last_pickup_state,
                'locked_target': list(last_locked_target) if last_locked_target is not None else None,
                'last_reason': last_pickup_reason,
                'attempted': pickups_attempted,
                'succeeded': pickups_succeeded,
            },
            'camera_motion': {
                'total_steps': motion_total_steps,
                'degraded_steps': degraded_events,
                'degraded_rate': degraded_rate,
                'last_reason': last_motion_reason,
            },
            'map_open': {
                'total_map_opens': m_stats.get('total_map_opens', 0),
                'teleport_map_opens': m_stats.get('teleport_map_opens', 0),
                'total_map_opens_including_teleport': m_stats.get('total_map_opens_including_teleport', 0),
                'avg_open_interval_s': m_stats.get('avg_open_interval_s'),
                'last_reason': m_stats.get('last_reason'),
                'last_reason_zh': m_stats.get('last_reason_zh'),
                'reasons': m_stats.get('reasons') or {},
                'reasons_zh': m_stats.get('reasons_zh') or {},
            },
            'safety': {
                'tripped': guard.tripped,
                'is_global_trip': guard.is_global_trip(),
                'trip_reason': guard.trip_reason,
                'emergency_stop_active': estop_active,
                'release_all_keys_calls': guard.release_count,
                'fault_snapshot': guard.last_snapshot_path,
            },
        }
        try:
            write_v3_runtime_state(payload, state_path=runtime_state_path)
        except Exception:
            pass

    def _safe_snapshot(reason: str):
        guard.release_all_keys(task)
        if out_path is not None:
            ctx = dict(last_context, trip_reason=reason, steps_completed=len(steps_report))
            guard.save_fault_snapshot(out_path, ctx, frame=last_frame)

    _publish_state('running', wp_index=0)

    try:
        ok, trip_reason = guard.check()
        if not ok:
            if trip_reason in GLOBAL_TRIP_REASONS:
                raise SafetyTripError(trip_reason)
            raise WaypointFailedError(trip_reason or 'waypoint_timeout')

        if not skip_teleport:
            try:
                if hasattr(nav, 'open_map'):
                    try:
                        nav.open_map(is_teleport=True)
                    except TypeError:
                        nav.open_map()
                nav.teleport(station)
            except SafetyTripError:
                raise
            except (AssertionError, RuntimeError) as exc:
                if last_frame is None and hasattr(task, 'executor') and hasattr(task.executor, 'next_frame'):
                    try:
                        last_frame = task.executor.next_frame()
                    except Exception:
                        pass
                raise SafetyTripError(f'startup_failed:{exc}') from exc

        for step in plan:
            guard.reset_waypoint_timer()
            idx = step['index']
            target = step['target']
            last_context = {
                'route': str(path.name),
                'station': station,
                'step_index': idx,
                'target': list(target),
                'label': step['label'],
                'action': step['action'],
            }
            _publish_state('running', wp_index=idx, wp_target=target, wp_label=step['label'], wp_action=step['action'])

            ok, trip_reason = guard.check()
            if not ok:
                if trip_reason in GLOBAL_TRIP_REASONS:
                    raise SafetyTripError(trip_reason)
                raise WaypointFailedError(trip_reason or 'waypoint_timeout')

            rec = dict(
                index=idx,
                target=list(target),
                label=step['label'],
                action=step['action'],
                status='pending',
                reached=None,
                skip_reason=None,
                pickup=None,
            )

            try:
                goto_kwargs = dict(
                    tolerance=tolerance,
                    jump=jump,
                    safety_guard=guard,
                    max_stalled_steps=params.max_waypoint_stalled_steps,
                    max_nav_step_duration=params.max_nav_step_duration,
                )
                if hasattr(nav, 'map_policy'):
                    goto_kwargs['map_policy'] = m_policy
                    goto_kwargs['motion_estimator'] = motion_estimator
                reached = nav.goto(target, **goto_kwargs)
                rec['reached'] = list(reached) if reached is not None else None
                rec['status'] = 'reached'
                waypoints_reached += 1
            except SafetyTripError:
                raise
            except (WaypointFailedError, RuntimeError, AssertionError) as exc:
                reason = getattr(exc, 'reason', None) or str(exc)
                rec['status'] = 'skipped'
                rec['skip_reason'] = reason
                waypoints_skipped += 1
                steps_report.append(rec)
                _publish_state('running', wp_index=idx, wp_target=target, wp_label=step['label'], wp_action=step['action'])
                if not params.skip_on_waypoint_failure:
                    break
                continue

            if collect and step['action'] != 'warp':
                if hasattr(nav, 'close_map') and hasattr(task, 'world_visible'):
                    try:
                        if getattr(nav, '_map_is_open', False) or not task.world_visible():
                            nav.close_map()
                    except Exception:
                        pass
                pickups_attempted += 1
                # 单目标拾取阶段同样受 RouteSafetyGuard 约束
                def _capture_last(_i, _dec, frame):
                    nonlocal last_frame, last_pickup_state, last_locked_target, last_pickup_reason, last_motion_reason
                    if frame is not None:
                        last_frame = frame
                    if _dec is not None:
                        st_val = getattr(_dec, 'state', None)
                        last_pickup_state = getattr(st_val, 'value', str(st_val)) if st_val is not None else last_pickup_state
                        last_locked_target = getattr(_dec, 'locked_target', None)
                        last_pickup_reason = getattr(_dec, 'reason', '') or last_pickup_reason
                        last_motion_reason = getattr(_dec, 'motion_reason', '') or last_motion_reason

                pick_res = nav.pick_isolated_target(
                    max_steps=params.max_pickup_steps,
                    config=iso_cfg,
                    detector=detector,
                    motion_estimator=motion_estimator,
                    on_decision=_capture_last,
                    safety_guard=guard,
                )
                history = pick_res.get('history') or []
                if history:
                    motion_total_steps += len(history)
                    degraded_in_pick = sum(1 for d in history if not d.motion_ok)
                    degraded_events += degraded_in_pick
                    last_dec = history[-1]
                    st_val = getattr(last_dec, 'state', None)
                    last_pickup_state = getattr(st_val, 'value', str(st_val)) if st_val is not None else pick_res.get('status', 'IDLE')
                    last_locked_target = getattr(last_dec, 'locked_target', None)
                    last_pickup_reason = pick_res.get('reason') or getattr(last_dec, 'reason', '')
                    last_motion_reason = getattr(last_dec, 'motion_reason', last_motion_reason)
                else:
                    last_pickup_state = str(pick_res.get('status', 'IDLE')).upper()
                    last_pickup_reason = str(pick_res.get('reason', ''))
                rec['pickup'] = {
                    'status': pick_res['status'],
                    'picked': pick_res['picked'],
                    'reason': pick_res['reason'],
                    'steps': pick_res['steps'],
                    'coordinate_mode': pick_res['coordinate_mode'],
                    'cumulative_relative_displacement': list(pick_res['cumulative_relative_displacement']),
                }
                if any(d.action in ('walk', 'detour') for d in history):
                    if hasattr(nav, '_pos_is_exact'):
                        nav._pos_is_exact = False
                if pick_res['picked']:
                    pickups_succeeded += 1
                elif guard.is_global_trip():
                    steps_report.append(rec)
                    raise SafetyTripError(guard.trip_reason or 'safety_tripped')

            steps_report.append(rec)
            _publish_state('running', wp_index=idx, wp_target=target, wp_label=step['label'], wp_action=step['action'])

        status = 'completed' if waypoints_skipped == 0 else 'completed_with_skips'
        trip_reason = None
    except SafetyTripError as exc:
        status = 'tripped'
        trip_reason = exc.reason
        _safe_snapshot(exc.reason)
    finally:
        guard.release_all_keys(task)

    total_wp = len(plan)
    elapsed_total = round(guard.route_elapsed_s(), 3)
    map_stats = _current_map_stats()
    degraded_rate = round(degraded_events / motion_total_steps, 4) if motion_total_steps > 0 else 0.0
    _publish_state(status, wp_index=last_context.get('step_index', 0),
                   wp_target=last_context.get('target'),
                   wp_label=last_context.get('label', ''),
                   wp_action=last_context.get('action', ''))
    summary = {
        'route': str(path.name),
        'route_name': route.get('name'),
        'station': station,
        'status': status,
        'auto_restart_allowed': False,
        'coordinate_mode_local': 'relative_displacement',
        'elapsed_s': elapsed_total,
        'waypoints_total': total_wp,
        'waypoints_reached': waypoints_reached,
        'waypoints_skipped': waypoints_skipped,
        'arrival_rate': round(waypoints_reached / total_wp, 4) if total_wp else 0.0,
        'pickups_attempted': pickups_attempted,
        'pickups_succeeded': pickups_succeeded,
        'pickup_success_rate': round(pickups_succeeded / pickups_attempted, 4) if pickups_attempted else None,
        'degraded_events': degraded_events,
        'camera_motion': {
            'total_steps': motion_total_steps,
            'degraded_steps': degraded_events,
            'degraded_rate': degraded_rate,
            'last_reason': last_motion_reason,
        },
        'map_open_stats': map_stats,
        'map_open_policy': m_policy.to_dict(),
        'safety': {
            'tripped': guard.tripped,
            'is_global_trip': guard.is_global_trip(),
            'trip_reason': trip_reason or guard.trip_reason,
            'release_all_keys_calls': guard.release_count,
            'fault_snapshot': guard.last_snapshot_path,
        },
        'params': params.to_dict(),
        'steps': steps_report,
    }
    if out_path is not None:
        (out_path / 'route_trial_summary.json').write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8'
        )
        with open(out_path / 'route_trial_steps.jsonl', 'w', encoding='utf-8') as f:
            for item in steps_report:
                f.write(json.dumps(item, ensure_ascii=False) + '\n')
    return summary


def execute_multi_route_batch(
    route_names,
    task,
    nav,
    nav_params: V34NavParams = None,
    map_policy: MapOpenPolicyConfig = None,
    safety_guard: RouteSafetyGuard = None,
    out_dir: Path = None,
    skip_teleport: bool = False,
    detector=None,
    motion_estimator=None,
    runtime_state_path: Path = None,
    batch_name: str = 'batch',
    run_mode: str = 'batch_offline_sim',
    nav_factory=None,
):
    """V3.5 多路线分批调度执行器：路线间状态彻底重置 + 全局熔断立即中止后续批次。

    核心安全不变量：
    1. 每条路线启动前与结束后均调用 `reset_route_execution_state`，清空追踪缓存、
       相机退化计数、开图冷却计时并强制释放全部键鼠输入。
    2. 任一路线触发全局熔断（F12/End 急停、控制台急停、窗口失焦、路线总超时）时，
       立即释放全部键鼠输入并中止剩余路线，绝不带故障继续执行下一条路线。
    """
    routes_list = [str(r).strip() for r in route_names if str(r).strip()]
    if not routes_list:
        raise ValueError('多路线批次不能为空')

    params = nav_params or V34NavParams.from_json()
    m_policy = map_policy or getattr(nav, 'map_policy', None) or MapOpenPolicyConfig.from_json()
    guard = safety_guard or RouteSafetyGuard(
        config=SafetyBreakerConfig(
            timeout_s=params.waypoint_timeout_s,
            max_step_duration=params.max_step_duration,
            max_steps=params.max_pickup_steps,
            max_degraded_steps=params.max_degraded_steps,
            poll_interval_s=params.poll_interval_s,
        ),
        route_timeout_s=params.route_timeout_s,
        waypoint_timeout_s=params.waypoint_timeout_s,
    )

    out_path = Path(out_dir) if out_dir is not None else None
    if out_path is not None:
        out_path.mkdir(parents=True, exist_ok=True)

    results = []
    aborted_reason = None
    aborted_by_route = None
    reset_events = []

    for idx, route_name in enumerate(routes_list):
        route_nav = nav_factory(route_name, idx) if callable(nav_factory) else nav
        batch_ctx = {
            'batch_name': batch_name,
            'routes': routes_list,
            'current_index': idx + 1,
            'total_routes': len(routes_list),
            'completed_routes': len(results),
            'status': 'running',
        }

        if aborted_reason is not None:
            results.append({
                'route': route_name if route_name.endswith('.json') else f'{route_name}.json',
                'status': 'not_run',
                'abort_reason': f'aborted_after_safety_trip:{aborted_by_route}:{aborted_reason}',
                'waypoints_total': 0,
                'waypoints_reached': 0,
                'waypoints_skipped': 0,
                'arrival_rate': 0.0,
                'pickups_attempted': 0,
                'pickups_succeeded': 0,
                'pickup_success_rate': None,
                'map_open_stats': {'total_map_opens': 0, 'reasons': {}, 'reasons_zh': {}},
                'safety': {'tripped': True, 'is_global_trip': True, 'trip_reason': aborted_reason},
            })
            continue

        try:
            reset_route_execution_state(
                task,
                route_nav,
                safety_guard=guard,
                motion_estimator=motion_estimator,
            )
            reset_events.append({'before_route': route_name, 'release_calls': guard.release_count})
        except SafetyTripError as exc:
            guard.release_all_keys(task)
            aborted_reason = exc.reason
            aborted_by_route = route_name
            results.append({
                'route': route_name if route_name.endswith('.json') else f'{route_name}.json',
                'status': 'tripped',
                'abort_reason': f'tripped_before_start:{exc.reason}',
                'waypoints_total': 0,
                'waypoints_reached': 0,
                'waypoints_skipped': 0,
                'arrival_rate': 0.0,
                'pickups_attempted': 0,
                'pickups_succeeded': 0,
                'pickup_success_rate': None,
                'map_open_stats': {'total_map_opens': 0, 'reasons': {}, 'reasons_zh': {}},
                'safety': {
                    'tripped': True,
                    'is_global_trip': True,
                    'trip_reason': exc.reason,
                    'release_all_keys_calls': guard.release_count,
                    'fault_snapshot': guard.last_snapshot_path,
                },
            })
            continue

        route_out = (out_path / Path(route_name).stem) if out_path is not None else None
        summary = execute_single_route_trial(
            task=task,
            nav=route_nav,
            route_name=route_name,
            nav_params=params,
            map_policy=m_policy,
            safety_guard=guard,
            out_dir=route_out,
            skip_teleport=skip_teleport,
            detector=detector,
            motion_estimator=motion_estimator,
            runtime_state_path=runtime_state_path,
            batch_context=batch_ctx,
            run_mode=run_mode,
        )
        results.append(summary)

        # 路线结束后强制释放按键；若触发全局熔断则立即中止后续全部路线
        guard.release_all_keys(task)
        if summary.get('status') == 'tripped' or (summary.get('safety') or {}).get('is_global_trip'):
            aborted_reason = (summary.get('safety') or {}).get('trip_reason') or 'safety_tripped'
            aborted_by_route = summary.get('route') or route_name

    executed = [r for r in results if r.get('status') != 'not_run']
    total_wp = sum(r.get('waypoints_total', 0) for r in executed)
    total_reached = sum(r.get('waypoints_reached', 0) for r in executed)
    total_skipped = sum(r.get('waypoints_skipped', 0) for r in executed)
    total_pick_att = sum(r.get('pickups_attempted', 0) for r in executed)
    total_pick_ok = sum(r.get('pickups_succeeded', 0) for r in executed)
    total_map_opens = sum((r.get('map_open_stats') or {}).get('total_map_opens', 0) for r in executed)
    total_elapsed = round(sum(float(r.get('elapsed_s', 0.0) or 0.0) for r in executed), 3)

    if aborted_reason is not None:
        batch_status = 'aborted_on_safety_trip'
    elif total_skipped > 0:
        batch_status = 'completed_with_skips'
    else:
        batch_status = 'completed'

    batch_summary = {
        'version': 'V3.5',
        'timestamp': datetime.now().isoformat(timespec='seconds'),
        'batch_name': batch_name,
        'mode': run_mode,
        'status': batch_status,
        'routes_requested': routes_list,
        'routes_executed': len(executed),
        'routes_not_run': len(results) - len(executed),
        'aborted_by_route': aborted_by_route,
        'aborted_reason': aborted_reason,
        'total_elapsed_s': total_elapsed,
        'waypoints_total': total_wp,
        'waypoints_reached': total_reached,
        'waypoints_skipped': total_skipped,
        'overall_arrival_rate': round(total_reached / total_wp, 4) if total_wp else 0.0,
        'pickups_attempted': total_pick_att,
        'pickups_succeeded': total_pick_ok,
        'overall_pickup_success_rate': round(total_pick_ok / total_pick_att, 4) if total_pick_att else None,
        'total_map_opens': total_map_opens,
        'inter_route_resets': len(reset_events),
        'total_release_all_keys_calls': guard.release_count,
        'routes': results,
    }
    if out_path is not None:
        (out_path / 'batch_summary.json').write_text(
            json.dumps(batch_summary, ensure_ascii=False, indent=2), encoding='utf-8'
        )
    return batch_summary


class RouteRunner(DailyTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '按路线跑图'
        self.description = '读取 routes/*.json，传送到起点锚点后按航点闭环行走，逐步截图留证'
        self.default_config.update({
            '路线文件': 'P2.json',
            '容差': 5,
            '每步拾取': True,
            '遇到障碍跳一下': False,
        })
        self.config_description.update({
            '路线文件': 'routes/ 目录下的 JSON 文件名（P1…P8）。',
            '容差': '距目标点小于该地图像素值即视为到达。',
            '每步拾取': '每走到一个航点就朝最近的地面微尘靠近一次。',
            '遇到障碍跳一下': '上台阶/跨岩台时打开。',
        })
        self._nav = None
        self._prepared = False

    def reset_to_start(self):
        if not getattr(self, 'artifact_directory', None):
            self.artifact_directory = str(
                ROOT / 'logs' / 'route' / datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
        Path(self.artifact_directory).mkdir(parents=True, exist_ok=True)
        self.world()
        self._prepared = True

    def verify_start_state(self):
        return self.world_visible()

    def pick_dust(self, safety_guard=None):
        """V3.4：优先使用隔离状态机与定型参数执行单目标拾取，保持返回 bool 兼容。"""
        if self._nav is not None:
            params = V34NavParams.from_json()
            res = self._nav.pick_isolated_target(
                max_steps=params.max_pickup_steps,
                config=PickupIsolationConfig.from_nav_params(params),
                safety_guard=safety_guard,
            )
            return bool(res.get('picked'))
        frame = self.executor.next_frame()
        feet, candidates = ground_candidates(frame)
        if not candidates:
            return False
        x, y = candidates[0]
        side, front = (x - feet[0]) * .68, feet[1] - y
        self._nav.walk(side, front, min(1.65, max(.25, (side ** 2 + front ** 2) ** .5 / 110)))
        return True

    def run(self):
        if not self._prepared:
            self.reset_to_start()
        try:
            assert self.verify_start_state(), '未识别到大世界'
            return self._run_route()
        finally:
            self._prepared = False

    def _run_route(self):
        path, route = load_route(self.config.get('路线文件', 'P2.json'))
        tolerance = int(self.config.get('容差', route.get('tolerance', 5)))
        jump = bool(self.config.get('遇到障碍跳一下', route.get('jump', False)))
        collect = bool(self.config.get('每步拾取', route.get('collect', True)))
        stations = load_stations()
        self._nav = Navigator(self, anchors=stations)
        plan = plan_legs(route)
        report = dict(route=str(path), name=route.get('name'), tolerance=tolerance,
                      waypoints=len(plan), steps=[])
        self.log_info(f'开始跑图 {route.get("name") or path.stem}，{len(plan)} 个航点')

        station = map_frame.station_for(route, stations)
        self._nav.teleport(station)
        report['station'] = station

        for step in plan:
            index, target = step['index'], step['target']
            reached = self._nav.goto(target, tolerance=tolerance, jump=jump,
                                     on_step=lambda s, p, d: self.info_set(
                                         '当前航点', f'{index} 距离{d:.0f}'))
            record = dict(index=index, target=list(target), reached=reached,
                          label=step['label'], action=step['action'], hint=step['hint'],
                          executed=False)
            self.evidence(f'route-{index:02d}')
            if step['action'] and step['action'] not in IMPLEMENTED_ACTIONS:
                record['pending'] = f'{step["action"]} 动作尚未实现，需人工完成'
                self.log_info(f'{step["label"] or target}: {record["pending"]}')
            if step['action'] == 'warp':
                record['executed'] = True
            if collect and step['action'] != 'warp':
                record['picked'] = self.pick_dust()
            report['steps'].append(record)
        report['status'] = '已到达'
        (Path(self.artifact_directory) / 'route.json').write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        self.log_info(f'跑图完成，{len(report["steps"])} 个航点', notify=True)
        return report
