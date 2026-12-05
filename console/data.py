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
    )
