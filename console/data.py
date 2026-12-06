"""星海控制台的数据层：只读，全部来自磁盘上的真实文件，不编造任何数据。

数据源（全部已存在于项目内）：
  logs/mcp/<run_id>/status.json       ok-script MCP 每次运行的终态与错误
  logs/mcp/<run_id>/run.log           运行日志
  logs/daily/<时间戳>/*.json          日常任务的产出报告
  logs/daily/<时间戳>/*.png           任务截图
  routes/*.json                       路线定义（含标定状态、航点、地标）
  routes/_stations.json               标定后的锚点表（可能不存在）
  routes/_map-frame.png               星海总览底图（航点坐标的参考帧）
  configs/*.json                      ok-script 的配置与任务开关
  config.py                           任务注册表

每个返回值都带 observed_at（读取时刻），供 UI 判断新鲜度。
"""
import json
import re
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGS = ROOT / 'logs'
ROUTES = ROOT / 'routes'
CONFIGS = ROOT / 'configs'

STALE_AFTER = 300  # 秒

# 星海总览的参考帧约定统一在项目根的 map_frame.py 里；这里只做转发，
# 避免控制台与任务各写一份坐标约定。
import map_frame  # noqa: E402

MAP_FRAME = dict(width=map_frame.FRAME_WIDTH, height=map_frame.FRAME_HEIGHT,
                 origin=map_frame.ORIGIN, file=map_frame.FRAME_FILE)


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except Exception:
        return None


def _iso(ts):
    """Unix 秒或已存在的字符串 -> ISO 本地时间。"""
    if ts is None:
        return None
    if isinstance(ts, str):
        return ts
    try:
        return datetime.fromtimestamp(float(ts)).isoformat(timespec='seconds')
    except Exception:
        return None


def _age(ts):
    try:
        return round(time.time() - float(ts), 1)
    except Exception:
        return None


# ---------------- 运行历史 ----------------

def runs(limit=40):
    """MCP 运行记录，按时间倒序。"""
    out = []
    mcp = LOGS / 'mcp'
    if not mcp.exists():
        return out
    for status in mcp.glob('*/status.json'):
        data = _read_json(status)
        if not isinstance(data, dict):
            continue
        run_dir = status.parent
        out.append(dict(
            run_id=data.get('run_id') or run_dir.name,
            state=data.get('state'),
            operation=data.get('operation'),
            phase=data.get('phase'),
            error=data.get('error'),
            created_at=_iso(data.get('created_at')),
            finished_at=_iso(data.get('finished_at')),
            age_seconds=_age(data.get('finished_at') or data.get('created_at')),
            source=data.get('file_path'),
            artifact_directory=str(run_dir),
            has_log=(run_dir / 'run.log').exists(),
            screenshots=sorted(p.name for p in run_dir.glob('*.png')),
        ))
    out.sort(key=lambda r: r['created_at'] or '', reverse=True)
    return out[:limit]


def run_detail(run_id):
    safe = re.sub(r'[^0-9a-zA-Z_-]', '', run_id or '')
    if not safe:
        return None
    base = LOGS / 'mcp' / safe
    if not base.exists():
        return None
    status = _read_json(base / 'status.json') or {}
    log_path = base / 'run.log'
    log = ''
    if log_path.exists():
        try:
            lines = log_path.read_text(encoding='utf-8', errors='replace').splitlines()
            log = '\n'.join(lines[-400:])
        except Exception:
            log = '(无法读取日志)'
    return dict(status=status, log=log,
                screenshots=sorted(p.name for p in base.glob('*.png')),
                files=sorted(p.name for p in base.iterdir() if p.is_file()))


# ---------------- 日常产出 ----------------

def daily_reports(limit=20):
    out = []
    base = LOGS / 'daily'
    if not base.exists():
        return out
    for d in sorted((p for p in base.iterdir() if p.is_dir()), reverse=True)[:limit]:
        entry = dict(folder=d.name, path=str(d), files=[], reports={}, screenshots=[])
        for f in sorted(d.iterdir()):
            if f.suffix == '.json':
                entry['files'].append(f.name)
                data = _read_json(f)
                if data is not None:
                    entry['reports'][f.stem] = data
            elif f.suffix == '.png':
                entry['screenshots'].append(f.name)
        try:
            entry['mtime'] = datetime.fromtimestamp(d.stat().st_mtime).isoformat(timespec='seconds')
            entry['age_seconds'] = round(time.time() - d.stat().st_mtime, 1)
        except Exception:
            entry['mtime'] = None
            entry['age_seconds'] = None
        out.append(entry)
    return out


COUNTS_RE = re.compile(r'(?<!\d)(\d{1,3})\s*/\s*(3|30|100)(?!\d)')


def counts_from_logs(limit=40):
    """从运行日志里反解三档真实计数。

    ok-script 的 OCR 行会打印成 '星海 | 0/3 | 10/30 | 43/100'，
    这是唯一记录过真实采集数的地方。只接受三档同时出现、
    且每项都不超过上限的行，避免把半截 OCR 结果当成完整读数。
    """
    mcp = LOGS / 'mcp'
    if not mcp.exists():
        return None
    logs = sorted(mcp.glob('*/run.log'), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]
    for log in logs:
        try:
            text = log.read_text(encoding='utf-8', errors='replace')
        except Exception:
            continue
        best = None
        for line in text.splitlines():
            found = {}
            for cur, lim in COUNTS_RE.findall(line):
                limit_value = int(lim)
                value = int(cur)
                if value > limit_value:
                    found = {}
                    break
                found[{3: '星之魄', 30: '星光结晶', 100: '星光微尘'}[limit_value]] = value
            if len(found) == 3:
                best = found
        if best:
            stamp = log.parent.stat().st_mtime
            return dict(counts=best,
                        source=f'logs/mcp/{log.parent.name}/run.log',
                        observed_at=_iso(stamp),
                        age_seconds=_age(stamp))
    return None


def latest_collection():
    """最近一次星海三档进度。

    三档计数优先取日常报告里的字段；报告没记录时，回退到运行日志里
    OCR 打印过的真实读数（这是唯一记录过采集数的地方）。
    二者都要标注来源，让 UI 能显示数据来自哪一次运行。
    """
    from_logs = counts_from_logs()
    for entry in daily_reports(limit=30):
        for name in ('starlight', 'starlight_result', 'collection'):
            data = entry['reports'].get(name)
            if not isinstance(data, dict):
                continue
            tasks = data.get('tasks') or []
            counts = counts_from = counts_at = counts_age = None
            if data.get('星光微尘') is not None:
                counts = dict(星之魄=data.get('星之魄'),
                              星光结晶=data.get('星光结晶'),
                              星光微尘=data.get('星光微尘'))
                counts_from = f"{entry['folder']}/{name}.json"
                counts_at = _iso(data.get('observed_at')) or entry['mtime']
                counts_age = entry['age_seconds']
            elif from_logs:
                counts = from_logs['counts']
                counts_from = from_logs['source']
                counts_at = from_logs['observed_at']
                counts_age = from_logs['age_seconds']
            return dict(
                source=f"{entry['folder']}/{name}.json",
                observed_at=_iso(data.get('observed_at')) or entry['mtime'],
                age_seconds=entry['age_seconds'],
                score=data.get('score'),
                target=data.get('target') or 500,
                refresh=data.get('refresh'),
                rewards=data.get('rewards_top_to_bottom'),
                full=data.get('full_rewards_claimed'),
                tasks=[dict(index=t.get('index'), name=t.get('name'), points=t.get('points'),
                            current=t.get('current'), goal=t.get('goal'), done=t.get('done'))
                       for t in tasks],
                counts=counts,
                counts_source=counts_from,
                counts_observed_at=counts_at,
                counts_age_seconds=counts_age,
            )
    # 没有日常报告时，至少给出日志里的三档真实读数
    if from_logs:
        return dict(source=from_logs['source'], observed_at=from_logs['observed_at'],
                    age_seconds=from_logs['age_seconds'], score=None, target=500,
                    refresh=None, rewards=None, full=None, tasks=[],
                    counts=from_logs['counts'], counts_source=from_logs['source'],
                    counts_observed_at=from_logs['observed_at'],
                    counts_age_seconds=from_logs['age_seconds'], partial=True)
    return None


# ---------------- 路线 ----------------

def _frame_origin(data):
    origin = data.get('frame_origin') or map_frame.ORIGIN
    try:
        return [float(origin[0]), float(origin[1])]
    except Exception:
        return list(map_frame.ORIGIN)


def routes():
    out = []
    if not ROUTES.exists():
        return out
    for f in sorted(ROUTES.glob('*.json')):
        if f.name.startswith('_'):
            continue
        data = _read_json(f)
        if not isinstance(data, dict):
            continue
        waypoints = data.get('waypoints') or []
        legs = data.get('legs') or []
        origin = _frame_origin(data)
        # 航点是相对地名标签的偏移，这里换回 960x540 的绝对帧坐标，前端直接叠底图
        absolute = [[round(float(p[0]) + origin[0], 1), round(float(p[1]) + origin[1], 1)]
                    for p in waypoints if isinstance(p, (list, tuple)) and len(p) >= 2]
        marker = []
        for leg in legs:
            at = leg.get('at') or []
            if len(at) < 2:
                continue
            marker.append(dict(
                at=[round(float(at[0]) + origin[0], 1), round(float(at[1]) + origin[1], 1)],
                label=leg.get('label') or '',
                action=leg.get('action') or '',
                hint=leg.get('hint') or '',
            ))
        out.append(dict(
            file=f.name,
            name=data.get('name') or f.stem,
            region=data.get('region'),
            station=data.get('station'),
            status=data.get('status') or ('calibrated' if waypoints else 'uncalibrated'),
            waypoint_count=len(waypoints),
            reference_count=len(data.get('reference_marks') or []),
            coordinate_note=data.get('coordinate_note') or '',
            duration_seconds=data.get('duration_seconds'),
            tolerance=data.get('tolerance'),
            jump=bool(data.get('jump')),
            collect=bool(data.get('collect', True)),
            source=data.get('source'),
            hints=data.get('hints') or [],
            frame_hint=data.get('frame_hint'),
            covers=data.get('covers') or [],
            frame_origin=origin,
            waypoints=absolute,
            markers=marker,
        ))
    return out


def map_frame_payload():
    """星海总览底图信息。航点坐标就是这张图上的绝对像素。"""
    return map_frame.info()


def stations():
    absolute = {k: [round(float(v[0]) + map_frame.ORIGIN[0], 1),
                    round(float(v[1]) + map_frame.ORIGIN[1], 1)]
                for k, v in map_frame.load_stations().items()}
    path = ROUTES / '_stations.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        calibrated = isinstance(data, dict) and bool(data)
    except Exception:
        calibrated = False
    source = 'routes/_stations.json' if calibrated else 'tasks/stardust_route.py (内置)'
    return dict(calibrated=calibrated, source=source,
                stations={k: [round(float(v[0]), 1), round(float(v[1]), 1)]
                          for k, v in map_frame.load_stations().items()},
                absolute=absolute)


# ---------------- 环境与任务 ----------------

def task_registry():
    import config as app_config
    cfg = app_config.config
    one = [dict(module=m, cls=c, kind='onetime') for m, c in cfg.get('onetime_tasks', [])]
    trig = [dict(module=m, cls=c, kind='trigger') for m, c in cfg.get('trigger_tasks', [])]
    return one + trig


def task_configs():
    """ok-script 把每个任务的用户设置在 configs/Task.json 里。"""
    data = _read_json(CONFIGS / 'Task.json')
    return data if isinstance(data, (dict, list)) else {}


def _rel_to_root(path_str):
    if not path_str:
        return None
    try:
        p = Path(path_str).resolve()
        return str(p.relative_to(ROOT.resolve())).replace('\\', '/')
    except Exception:
        return None


def v3_params():
    """读取 configs/v34_nav_params.json 关键运行参数（只读展示）。"""
    path = CONFIGS / 'v34_nav_params.json'
    raw = _read_json(path)
    if not isinstance(raw, dict):
        return dict(available=False, path='configs/v34_nav_params.json')
    return dict(
        available=True,
        path='configs/v34_nav_params.json',
        version=raw.get('version'),
        source=raw.get('source'),
        steering=raw.get('steering') or {},
        pickup_isolation=raw.get('pickup_isolation') or {},
        safety_and_route=raw.get('safety_and_route') or {},
        map_open_policy=raw.get('map_open_policy') or {},
    )


def _latest_file_by_mtime(pattern):
    candidates = list(LOGS.glob(pattern))
    if not candidates:
        return None
    try:
        return max(candidates, key=lambda p: p.stat().st_mtime)
    except Exception:
        return candidates[-1]


def v3_runtime_status():
    """聚合 V3 导航实时运行态、低频开图统计、camera_motion 退化率与安全熔断状态。"""
    control_dir = LOGS / 'control'
    estop_path = control_dir / 'emergency_stop.json'
    estop_raw = _read_json(estop_path)
    estop_active = bool(isinstance(estop_raw, dict) and estop_raw.get('active'))

    latest_snap = _latest_file_by_mtime('route_*/**/fault_snapshot.json') or _latest_file_by_mtime('route_*/*/fault_snapshot.json')
    latest_batch_path = _latest_file_by_mtime('route_batch/*/batch_summary.json')
    latest_batch = _read_json(latest_batch_path) if latest_batch_path else None

    state_path = control_dir / 'v3_runtime_state.json'
    live_raw = _read_json(state_path)
    source = None
    observed_at = None
    age_seconds = None

    if isinstance(live_raw, dict) and live_raw:
        source = 'logs/control/v3_runtime_state.json'
        observed_at = live_raw.get('updated_at')
        try:
            age_seconds = _age(state_path.stat().st_mtime)
        except Exception:
            age_seconds = None
        payload = dict(live_raw)
    else:
        latest_trial_path = _latest_file_by_mtime('route_trial/*/route_trial_summary.json')
        trial_raw = _read_json(latest_trial_path) if latest_trial_path else None
        if isinstance(trial_raw, dict):
            source = _rel_to_root(str(latest_trial_path))
            try:
                mtime = latest_trial_path.stat().st_mtime
                observed_at = _iso(mtime)
                age_seconds = _age(mtime)
            except Exception:
                pass
            m_stats = trial_raw.get('map_open_stats') or {}
            events = m_stats.get('events') or []
            last_ev = events[-1] if events else {}
            cm = trial_raw.get('camera_motion') or {}
            payload = dict(
                active=False,
                mode='single',
                route=trial_raw.get('route'),
                route_name=trial_raw.get('route_name'),
                station=trial_raw.get('station'),
                status=trial_raw.get('status') or 'idle',
                elapsed_s=trial_raw.get('elapsed_s'),
                waypoint=dict(
                    index=trial_raw.get('waypoints_reached', 0) + trial_raw.get('waypoints_skipped', 0),
                    total=trial_raw.get('waypoints_total', 0),
                    reached_count=trial_raw.get('waypoints_reached', 0),
                    skipped_count=trial_raw.get('waypoints_skipped', 0),
                ),
                pickup_isolation=dict(
                    state='IDLE',
                    locked_target=None,
                    last_reason='',
                    attempted=trial_raw.get('pickups_attempted', 0),
                    succeeded=trial_raw.get('pickups_succeeded', 0),
                ),
                camera_motion=dict(
                    total_steps=cm.get('total_steps', 0),
                    degraded_steps=cm.get('degraded_steps', trial_raw.get('degraded_events', 0)),
                    degraded_rate=cm.get('degraded_rate', 0.0),
                    last_reason=cm.get('last_reason', 'ok'),
                ),
                map_open=dict(
                    total_map_opens=m_stats.get('total_map_opens', 0),
                    teleport_map_opens=m_stats.get('teleport_map_opens', 0),
                    total_map_opens_including_teleport=m_stats.get('total_map_opens_including_teleport', 0),
                    avg_open_interval_s=m_stats.get('avg_open_interval_s'),
                    last_reason=m_stats.get('last_reason') or last_ev.get('reason'),
                    last_reason_zh=m_stats.get('last_reason_zh') or last_ev.get('reason_zh'),
                    reasons=m_stats.get('reasons') or {},
                    reasons_zh=m_stats.get('reasons_zh') or {},
                ),
                safety=dict(trial_raw.get('safety') or {}),
            )
        else:
            payload = dict(
                active=False,
                mode='idle',
                route=None,
                route_name=None,
                station=None,
                status='idle',
                elapsed_s=None,
                waypoint=dict(index=0, total=0, reached_count=0, skipped_count=0),
                pickup_isolation=dict(state='IDLE', locked_target=None, last_reason='', attempted=0, succeeded=0),
                camera_motion=dict(total_steps=0, degraded_steps=0, degraded_rate=None, last_reason=None),
                map_open=dict(
                    total_map_opens=0,
                    teleport_map_opens=0,
                    total_map_opens_including_teleport=0,
                    avg_open_interval_s=None,
                    last_reason=None,
                    last_reason_zh=None,
                    reasons={},
                    reasons_zh={},
                ),
                safety=dict(tripped=False, is_global_trip=False, trip_reason=None, release_all_keys_calls=0, fault_snapshot=None),
            )

    safety = dict(payload.get('safety') or {})
    safety['emergency_stop_active'] = estop_active
    safety['emergency_stop_info'] = estop_raw if estop_active else None
    if estop_active and not safety.get('tripped'):
        safety['tripped'] = True
        safety['is_global_trip'] = True
        safety['trip_reason'] = (estop_raw or {}).get('reason') or 'console_emergency_stop'

    snap_path = safety.get('fault_snapshot') or (str(latest_snap) if latest_snap else None)
    safety['fault_snapshot'] = snap_path
    safety['fault_snapshot_rel'] = _rel_to_root(snap_path)
    payload['safety'] = safety
    payload['source'] = source
    payload['observed_at'] = observed_at
    payload['age_seconds'] = age_seconds
    if isinstance(latest_batch, dict):
        payload['latest_batch'] = dict(
            batch_name=latest_batch.get('batch_name'),
            mode=latest_batch.get('mode'),
            status=latest_batch.get('status'),
            timestamp=latest_batch.get('timestamp'),
            routes_executed=latest_batch.get('routes_executed'),
            routes_requested=latest_batch.get('routes_requested'),
            overall_arrival_rate=latest_batch.get('overall_arrival_rate'),
            overall_pickup_success_rate=latest_batch.get('overall_pickup_success_rate'),
            total_map_opens=latest_batch.get('total_map_opens'),
            aborted_reason=latest_batch.get('aborted_reason'),
            source=_rel_to_root(str(latest_batch_path)),
        )
    else:
        payload['latest_batch'] = None
    return payload


def environment():
    import config as app_config
    cfg = app_config.config
    wins = cfg.get('windows') or {}
    title = wins.get('title')
    if hasattr(title, 'pattern'):
        title = title.pattern
    return dict(
        version=cfg.get('version'),
        gui_title=cfg.get('gui_title'),
        game_name=cfg.get('game_name'),
        exe=wins.get('exe'),
        window_title=title,
        hwnd_class=wins.get('hwnd_class'),
        capture_method=wins.get('capture_method'),
        interaction=wins.get('interaction'),
        mcp_enabled=(cfg.get('mcp') or {}).get('enabled'),
        ocr_lib=((cfg.get('ocr') or {}).get('default') or {}).get('lib'),
    )


def game_process():
    """游戏是否在运行。只读进程名，不碰游戏内存。"""
    try:
        import psutil
    except Exception:
        return dict(available=False, reason='psutil 未安装')
    names = {'X6Game-Win64-Shipping.exe'}
    found = []
    try:
        for p in psutil.process_iter(['name', 'pid', 'create_time']):
            if (p.info.get('name') or '') in names:
                found.append(dict(pid=p.info['pid'],
                                  started=_iso(p.info.get('create_time'))))
    except Exception as exc:
        return dict(available=True, running=None, reason=str(exc))
    return dict(available=True, running=bool(found), processes=found)


def snapshot():
    """单次请求返回所有面板数据，避免前端并发。"""
    now = datetime.now().isoformat(timespec='seconds')
    return dict(
        observed_at=now,
        observed_ts=time.time(),
        stale_after=STALE_AFTER,
        environment=environment(),
        game=game_process(),
        collection=latest_collection(),
        runs=runs(),
        daily=daily_reports(),
        routes=routes(),
        stations=stations(),
        map=map_frame_payload(),
        tasks=task_registry(),
        task_configs=task_configs(),
        v3_status=v3_runtime_status(),
        v3_params=v3_params(),
    )
