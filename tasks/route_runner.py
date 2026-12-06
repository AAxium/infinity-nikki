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
    GLOBAL_TRIP_REASONS,
    RouteSafetyGuard,
    SafetyBreakerConfig,
    SafetyTripError,
    V34NavParams,
    WaypointFailedError,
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
):
    """V3.4 单条完整路线受控试跑状态机（带全局硬熔断、单路点失败隔离与故障快照）。

    严格约束：
    - 仅接受单条路线文件名（禁止批量多路线连跑）；
    - 严格保持 `camera_motion` 的「相对位移」口径，绝不覆盖地图绝对坐标；
    - 任何全局熔断（急停/失焦/路线总超时）立即释放全部按键、写入 `fault_snapshot.json`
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
    pickups_attempted = 0
    pickups_succeeded = 0
    waypoints_reached = 0
    waypoints_skipped = 0
    last_frame = None
    last_context = {'route': str(path.name), 'station': station, 'step_index': 0}

    def _safe_snapshot(reason: str):
        guard.release_all_keys(task)
        if out_path is not None:
            ctx = dict(last_context, trip_reason=reason, steps_completed=len(steps_report))
            guard.save_fault_snapshot(out_path, ctx, frame=last_frame)

    try:
        ok, trip_reason = guard.check()
        if not ok:
            if trip_reason in GLOBAL_TRIP_REASONS:
                raise SafetyTripError(trip_reason)
            raise WaypointFailedError(trip_reason or 'waypoint_timeout')

        if not skip_teleport:
            if hasattr(nav, 'open_map'):
                try:
                    nav.open_map(is_teleport=True)
                except TypeError:
                    nav.open_map()
            nav.teleport(station)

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
                    nonlocal last_frame
                    if frame is not None:
                        last_frame = frame

                pick_res = nav.pick_isolated_target(
                    max_steps=params.max_pickup_steps,
                    config=iso_cfg,
                    detector=detector,
                    motion_estimator=motion_estimator,
                    on_decision=_capture_last,
                    safety_guard=guard,
                )
                if any(not d.motion_ok for d in pick_res.get('history', [])):
                    degraded_events += sum(1 for d in pick_res.get('history', []) if not d.motion_ok)
                rec['pickup'] = {
                    'status': pick_res['status'],
                    'picked': pick_res['picked'],
                    'reason': pick_res['reason'],
                    'steps': pick_res['steps'],
                    'coordinate_mode': pick_res['coordinate_mode'],
                    'cumulative_relative_displacement': list(pick_res['cumulative_relative_displacement']),
                }
                if any(d.action in ('walk', 'detour') for d in pick_res.get('history', [])):
                    if hasattr(nav, '_pos_is_exact'):
                        nav._pos_is_exact = False
                if pick_res['picked']:
                    pickups_succeeded += 1
                elif guard.is_global_trip():
                    steps_report.append(rec)
                    raise SafetyTripError(guard.trip_reason or 'safety_tripped')

            steps_report.append(rec)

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
    telem = getattr(nav, 'map_telemetry', None)
    map_stats = (
        telem.summary(total_elapsed_s=elapsed_total)
        if isinstance(telem, MapOpenTelemetry)
        else MapOpenTelemetry().summary(total_elapsed_s=elapsed_total)
    )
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
