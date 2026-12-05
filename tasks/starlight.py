"""Read the 星海拾光 page from the in-game 每日灵感 menu."""
import json
import re
from datetime import datetime
from pathlib import Path

import cv2

from tasks.daily import DailyTask, ROOT
from tasks.planner import fastest_plan


CARD_X = (.231, .363, .482, .592, .711, .830)
TARGET = 500
HUD = 'CapsLock|暂无追踪中的任务|无限之心'
# Elapsed-time estimates include navigation and loading, in seconds.
RULES = (
    ('图册点赞', r'星绘图册.*点赞', 25),
    ('放置摆饰', r'放置.*摆饰', 55),
    ('召唤摇铃', r'召唤摇铃', 70),
    ('碎片合影', r'星愿碎片.*拍下', None),
    ('碎片投递', r'星愿碎片投递', None),
    ('聚会发言', r'聚会频道.*消息', None),
    ('收集星光结晶', r'收集.*星光结晶', None),
    ('查看星愿漂流瓶', r'拾取.*星愿漂流瓶.*查看', None),
    ('制造泡泡', r'制造.*个泡泡', None),
    ('与泡泡合影', r'与泡泡的合影', None),
    ('召唤流星', r'召唤[\d\s/／]+次流星', None),
    ('星芒之翼合影', r'与星芒之翼的合影', None),
)


def parse_card(index, points, description):
    name = next((name for name, pattern, _ in RULES if re.search(pattern, description)), '未识别')
    progress = re.search(r'(\d+)\s*[/／]\s*(\d+)', description)
    current, goal = map(int, progress.groups()) if progress else (None, None)
    done = current >= goal if goal and current is not None else None
    return dict(index=index, points=points, description=description, name=name,
                current=current, goal=goal, done=done)


def inspect_starlight(task):
    task.require('^星光小铺$', x=0, y=.65, to_x=.20, to_y=1)
    refresh = task.require('每日.*刷新', x=.79, y=.087, to_x=.97, to_y=.15)[0].name
    folder = Path(task.artifact_directory)
    folder.mkdir(parents=True, exist_ok=True)
    cards = []
    for index, x in enumerate(CARD_X, 1):
        task.tap(x, .445, wait=.85)
        frame = task.executor.next_frame()
        words = task.ocr(frame=frame, x=.329, y=.821, to_x=.875, to_y=.902)
        words.sort(key=lambda box: (round(box.y / max(1, frame.shape[0] * .017)), box.x))
        description = ''.join(box.name.strip() for box in words)
        assert description, f'第{index}张任务卡为空'
        points = task.number(.245, .903, .292, .953)
        card = parse_card(index, points, description)
        cards.append(card)
        cv2.imwrite(str(folder / f'starlight-{index}.png'), frame)
        task.log_info('星海任务 ' + json.dumps(card, ensure_ascii=False))
    score = task.number(.914, .735, .959, .79)
    actions = []
    for name, _, estimate in RULES:
        for card in cards:
            if name == card['name'] and estimate and card['done'] is False and card['goal'] == 1:
                actions.append(dict(name=name, seconds=estimate, covers=[card['index']]))
    points = {card['index']: card['points'] for card in cards}
    plans = fastest_plan(points, score, actions, target=TARGET, energy=0)
    report = dict(score=score, refresh=refresh, tasks=cards, target=TARGET,
                  fastest_supported=plans[0] if plans else None)
    (folder / 'starlight.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def teleport(task, destination):
    task.await_text('^地图$', timeout=15)
    task.require('^星海$')
    task.require(destination, x=.08, y=.71, to_x=.43, to_y=.81)
    task.text('^传送$', wait=3)
    task.await_text(HUD, timeout=90)


def perform(task, name):
    task.text('^立即前往$', wait=2)
    if name == '图册点赞':
        task.await_text('^星绘图册$')
        votes = task.require(r'剩余投票次数\s*[：:]\s*\d+')[0].name
        if int(re.search(r'\d+', votes).group()) < 1:
            raise AssertionError('图册当日投票次数已用完')
        for _ in range(3):
            if task.read('^作品详情$'):
                break
            task.require('^星绘图册$')
            task.tap(.246, .34, wait=2.5)
        task.await_text('^作品详情$')
        task.tap(.692, .686)
        task.key('esc')
        task.await_text('^星绘图册$')
        task.key('esc')
    elif name == '召唤摇铃':
        task.await_text('^传送$', timeout=15)
        if not task.read('星梦群屿.*主岛', x=.08, y=.71, to_x=.43, to_y=.81):
            from tasks.stardust_route import CARD, STATIONS, select_station
            task.require('^星海$')
            task.require(r'繁星之滨|晶簇之谷|无界枢纽|星梦群屿.*海滩', **CARD)
            task.tap(.883, .747, wait=.5)
            station, offset = '主岛', STATIONS['主岛']
            select_station(task, station, offset)
        teleport(task, '星梦群屿.*主岛')
        task.focus()
        task.send_key('d', down_time=1.05, after_sleep=.7)
        task.send_key('a', down_time=.49, after_sleep=.3)
        task.send_key('w', down_time=.38, after_sleep=.6)
        if task.read('星之铃.*摇动'):
            task.send_key('a', down_time=.23, after_sleep=.5)
        task.focus()
        task.send_key('x', down_time=2.1, after_sleep=5)
        task.await_text(HUD, timeout=60)
    elif name == '放置摆饰':
        teleport(task, '无界枢纽')
        task.focus()
        task.send_key('w', down_time=2.3, after_sleep=.5)
        task.key('esc')
        task.await_text('快捷设置')
        task.tap(.977, .713)
        task.require('^摆饰$')
        task.tap(.906, .462)
        task.require('总负载')
        task.require('^放置$')
        task.tap(.934, .546)
        if task.read('不可放置|^取消$'):
            task.key('esc')
            raise AssertionError('摆饰未放下，请检查当前地面或摆饰库存')
        task.await_text(HUD)


def reward_states(frame, rows=(248, 353, 459, 563, 669)):
    height, width = frame.shape[:2]
    states = []
    for cy in rows:
        icon = frame[round(height*(cy-12)/1080):round(height*(cy+13)/1080),
                     round(width*1785/1920):round(width*1810/1920)]
        if not icon.size:
            raise ValueError('奖励图标区域为空')
        white = (icon.min(axis=2) > 221).mean()
        blue, _, red, _ = cv2.mean(icon)
        if red > blue and white < .27:
            states.append('claimed')
        elif red > blue and white > .33:
            states.append('available')
        elif blue > red and white > .33:
            states.append('locked')
        else:
            states.append('unknown')
    return states


def collect(task, report):
    states = reward_states(task.executor.next_frame())
    available = [i for i, state in enumerate(states) if state == 'available']
    if available:
        tier = min(available)
        task.require('^星光小铺$')
        task.tap(.936, (248 + tier * 105) / 1080)
        task.await_text('恭喜获得', timeout=10)
        task.evidence('starlight_reward')
        task.key('f')
        task.await_text('^星光小铺$')
        states = reward_states(task.executor.next_frame())
        assert all(states[i] == 'claimed' for i in available), '未确认星海奖励已领取'
    report['rewards_top_to_bottom'] = states
    report['full_rewards_claimed'] = states == ['claimed'] * 5
    (Path(task.artifact_directory) / 'starlight.json').write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    if report['score'] >= TARGET and not report['full_rewards_claimed']:
        raise AssertionError('星海已满分，五档领取状态未确认')
    return report


def run_starlight(task, *, page_open=False):
    if not page_open:
        open_starlight(task)
    report = inspect_starlight(task)
    attempted = set()
    while report['score'] < TARGET:
        plan = report['fastest_supported']
        candidates = plan['actions'] if plan else [
            n for n, _, t in RULES if t and any(
                c['name'] == n and c['done'] is False and c['goal'] == 1 for c in report['tasks'])]
        name = next((n for n in candidates if n not in attempted), None)
        if name is None:
            break
        card = next(c for c in report['tasks'] if c['name'] == name and c['done'] is False)
        task.tap(CARD_X[card['index'] - 1], .445)
        pattern = next(p for n, p, _ in RULES if n == name)
        words = task.read(x=.329, y=.821, to_x=.875, to_y=.902)
        selected = ''.join(word.name for word in sorted(words, key=lambda w: (w.y // 15, w.x)))
        assert re.search(pattern, selected) and re.search(r'0\s*[/／]\s*1', selected), '当前任务卡或进度发生变化'
        attempted.add(name)
        perform(task, name)
        # Reopen from the menu so a newly earned score is visible.
        if task.read('^星光小铺$'):
            task.key('esc', wait=2)
        open_starlight(task)
        report = inspect_starlight(task)
        assert any(c['name'] == name and c['done'] for c in report['tasks']), name + '未回读到完成进度'
    report = collect(task, report)
    task.evidence('starlight_result')
    task.info['星海拾光积分'] = report['score']
    return report


def open_starlight(task):
    task.focus()
    for _ in range(7):
        tab = task.read('^星海拾光$', x=.42, y=0, to_x=.76, to_y=.10)
        if tab:
            task.tap(tab[0], wait=2)
            return
        if task.read('^美鸭梨$'):
            if not task.read('^每日灵感$'):
                task.require('美鸭梨挖掘')
                task.tap(.552, .48)
            task.text('^每日灵感$', wait=3)
        else:
            task.key('esc', wait=2)
    raise AssertionError('未找到每日灵感里的星海拾光标签')


class Task(DailyTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '星海拾光'
        self.description = '读取六张任务卡，优先执行图册点赞、摆饰和摇铃，领取已解锁奖励'

    def reset_to_start(self):
        open_starlight(self)
        self._prepared = True

    def verify_start_state(self):
        return bool(self.read('^星光小铺$', x=0, y=.65, to_x=.20, to_y=1))

    def run(self):
        try:
            if not self._prepared:
                self.artifact_directory = str(ROOT / 'logs' / 'daily' / datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
                self.reset_to_start()
            assert self.verify_start_state(), '未识别到星海拾光页签'
            report = run_starlight(self, page_open=True)
            self.log_info(f"星海拾光 {report['score']} 分，已领 {report['rewards_top_to_bottom'].count('claimed')}/5 档", notify=True)
        finally:
            self._prepared = False
