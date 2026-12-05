"""Read cumulative collection progress from the expanded 星海 map panel."""
import json
import re
from datetime import datetime
from pathlib import Path

from tasks.daily import DailyTask, ROOT


def collection_counts(words):
    names = {3: '星之魄', 30: '星光结晶', 100: '星光微尘'}
    counts = {}
    for word in words:
        match = re.fullmatch(r'(\d+)\s*[/／]\s*(3|30|100)', word.strip())
        if match:
            value, limit = map(int, match.groups())
            name = names[limit]
            if name in counts or value > limit:
                raise ValueError('星海采集读数不一致')
            counts[name] = value
    if len(counts) != len(names):
        raise ValueError('星海地图的三项累计计数未全部识别')
    return counts


def dismiss_pickups(task):
    for _ in range(12):
        if not task.read('恭喜获得|空白区域继续'):
            return
        task.tap(.72, .81, wait=.4)
    raise RuntimeError('连续拾取奖励尚未关闭')


def read_collection(task):
    area = dict(x=.84, y=.124, to_x=.954, to_y=.28)
    for _ in range(12):
        try:
            return collection_counts([b.name for b in task.read(**area)])
        except ValueError:
            dismiss_pickups(task)
            task.sleep(.45)
    task.evidence('unreadable-collection')
    raise ValueError('星海采集面板未显示完整读数')


class Task(DailyTask):
    header = dict(x=.80, y=.073, to_x=.95, to_y=.127)
    switch_title = dict(x=.67, y=0, to_x=.87, to_y=.09)
    switch_list = dict(x=.69, y=.10, to_x=.97, to_y=.96)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '星海采集进度'
        self.description = '打开星海地图，读取星之魄、星光结晶和星光微尘的当日进度'

    def reset_to_start(self):
        self.focus()
        dismiss_pickups(self)
        if not self.read('^地图$', x=0, y=0, to_x=.25, to_y=.12):
            self.world()
            self.key('m')
        self.await_text('^地图$', timeout=10, x=0, y=0, to_x=.25, to_y=.12)
        if not self.read('^地图切换$', **self.switch_title):
            if self.read('^星海$', **self.header):
                return
            self.require(r'[\u4e00-\u9fff]', **self.header)
            self.tap(.88, .101)
        self.await_text('^地图切换$', timeout=5, **self.switch_title)
        for _ in range(4):
            if self.read('^星海$', **self.switch_list):
                break
            with self.mouse():
                self.scroll_relative(.86, .48, 8)
            self.sleep(.6)
        self.text('^星海$', **self.switch_list)
        self.await_text('^星海$', timeout=12, **self.header)

    def verify_start_state(self):
        return bool(self.read('^星海$', **self.header))

    def run(self):
        if not getattr(self, 'artifact_directory', None):
            self.artifact_directory = str(ROOT / 'logs' / 'daily' / datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
        self.reset_to_start()
        assert self.verify_start_state(), '未识别到星海地图'
        self.evidence('collection-map')
        counts = read_collection(self)
        path = Path(self.artifact_directory) / 'collection.json'
        path.write_text(json.dumps(counts, ensure_ascii=False, indent=2), encoding='utf-8')
        self.info.update(counts)
        self.log_info(f'地图累计采集 {counts}')
