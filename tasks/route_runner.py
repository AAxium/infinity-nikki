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
from tasks.navigator import Navigator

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

    def pick_dust(self):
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
