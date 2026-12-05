"""离线回归：不需要游戏窗口，验证新加的导航/剧情/路线模块的纯逻辑。

跑法：
    .venv-runtime\\Scripts\\python.exe -m unittest tests.test_offline -v
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tasks.dust_vision import movement_direction  # noqa: E402
from tasks.navigator import Navigator  # noqa: E402
from tasks.route_runner import load_route, load_stations  # noqa: E402
from tasks.story import choice_rows, dialogue_signature  # noqa: E402


class FakeBox:
    def __init__(self, name, x, y, width=80, height=20):
        self.name, self.x, self.y, self.width, self.height = name, x, y, width, height


class FakeTask:
    """只实现被测函数用到的读屏接口。"""

    height = 1080
    width = 1920

    def __init__(self, words=(), frames=None):
        self.words = list(words)
        self.frames = frames or []
        self.calls = []

    def read(self, pattern=None, **kwargs):
        self.calls.append(('read', pattern, kwargs))
        return self.words

    def sleep(self, seconds):
        self.calls.append(('sleep', seconds))

    def log_info(self, message, **kwargs):
        self.calls.append(('log', message))

    def send_key_down(self, key, **kwargs):
        self.calls.append(('down', key))

    def send_key_up(self, key, **kwargs):
        self.calls.append(('up', key))

    def send_key(self, key, **kwargs):
        self.calls.append(('key', key))

    def focus(self):
        self.calls.append(('focus',))

    def tap(self, x, y=None, wait=1.5):
        self.calls.append(('tap', x, y))

    @property
    def executor(self):
        outer = self

        class Executor:
            def next_frame(self):
                return outer.frames.pop(0) if outer.frames else None

        return Executor()


class ChoiceRowsTest(unittest.TestCase):
    def test_two_stacked_options_are_detected(self):
        task = FakeTask([FakeBox('好的', 700, 400), FakeBox('再想想', 700, 460)])
        rows = choice_rows(task)
        self.assertEqual(['好的', '再想想'], [b.name for b in rows])

    def test_single_line_is_not_a_choice(self):
        task = FakeTask([FakeBox('这是一句普通的旁白文字', 600, 900)])
        self.assertEqual([], choice_rows(task))

    def test_same_row_fragments_are_not_choices(self):
        task = FakeTask([FakeBox('好的', 700, 400), FakeBox('呀', 800, 401)])
        self.assertEqual([], choice_rows(task))


class MovementDirectionTest(unittest.TestCase):
    def test_forward_when_target_matches_heading(self):
        side, front = movement_direction((0, 10), [0.0, 1.0])
        self.assertAlmostEqual(0.0, side, places=3)
        self.assertAlmostEqual(10.0, front, places=3)

    def test_sideways_follows_facing_when_heading_is_south(self):
        # 地图北向上、y 轴向下。朝向正南 (0,1) 时角色右手边是西 = -x，
        # 因此目标在 +x 时应得到负的 side（按 A），这正是 D 键轴的物理方向。
        side, front = movement_direction((10, 0), [0.0, 1.0])
        self.assertAlmostEqual(-10.0, side, places=3)
        self.assertAlmostEqual(0.0, front, places=3)

    def test_sideways_when_heading_is_east(self):
        # 朝向正东 (1,0) 时右手边是南 = +y，目标在 +y 应得到正的 side（按 D）。
        side, front = movement_direction((0, 10), [1.0, 0.0])
        self.assertAlmostEqual(10.0, side, places=3)
        self.assertAlmostEqual(0.0, front, places=3)


class WalkKeysTest(unittest.TestCase):
    def test_pure_forward_presses_only_w(self):
        task = FakeTask()
        Navigator(task).walk(0, 1, .1)
        keys = [c[1] for c in task.calls if c[0] in ('down', 'up')]
        self.assertEqual(['w', 'w'], keys)

    def test_diagonal_presses_two_keys_and_releases_in_reverse(self):
        task = FakeTask()
        Navigator(task).walk(.8, .8, .1)
        self.assertEqual([c[1] for c in task.calls if c[0] == 'down'], ['w', 'd'])
        self.assertEqual([c[1] for c in task.calls if c[0] == 'up'], ['d', 'w'])

    def test_jump_adds_space(self):
        task = FakeTask()
        Navigator(task).walk(0, 1, .1, jump=True)
        self.assertIn('space', [c[1] for c in task.calls if c[0] == 'key'])


class RouteFileTest(unittest.TestCase):
    def test_calibrated_route_loads_with_waypoints(self):
        # P1..P8 已按视频帧 + 实机总览标定，直接可跑。
        path, route = load_route('P1.json')
        self.assertEqual(path.name, 'P1.json')
        self.assertEqual(route['status'], 'calibrated')
        self.assertTrue(route['waypoints'])
        self.assertIn('无界枢纽', route['station'])

    def test_uncalibrated_route_still_reports_video_hints(self):
        # 标定前的行为必须保留：没有航点时要把视频提示带进报错，而不是静默空跑。
        payload = {
            'name': 'X 占位路线', 'station': '无界枢纽', 'status': 'uncalibrated',
            'hints': ['地图选中无界枢纽传送', '沿海岸线走'], 'waypoints': [],
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'uncalibrated.json'
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
            with self.assertRaises(ValueError) as ctx:
                load_route(str(path))
        message = str(ctx.exception)
        self.assertIn('尚未标定', message)
        self.assertIn('无界枢纽', message)

    def test_missing_route_reports_path(self):
        with self.assertRaises(FileNotFoundError):
            load_route('does-not-exist.json')

    def test_manifest_covers_eight_parts(self):
        manifest = json.loads((ROOT / 'routes' / '_manifest.json').read_text(encoding='utf-8'))
        self.assertEqual({'P1', 'P2', 'P3', 'P4', 'P5', 'P6', 'P7', 'P8'}, set(manifest))
        for tag, spec in manifest.items():
            self.assertIn('region', spec, tag)
            self.assertTrue(spec['hints'], tag)

    def test_stations_fall_back_to_builtin(self):
        stations = load_stations()
        for name in ('主岛', '海滩', '晶簇之谷', '繁星之滨', '无界枢纽'):
            self.assertIn(name, stations)


class ConfigRegistrationTest(unittest.TestCase):
    def test_tasks_are_importable_from_config(self):
        from config import config
        import importlib

        entries = list(config['onetime_tasks']) + list(config['trigger_tasks'])
        for module_name, class_name in entries:
            module = importlib.import_module(module_name)
            self.assertTrue(hasattr(module, class_name), f'{module_name} 缺少 {class_name}')
        names = [cls for _, cls in config['onetime_tasks']]
        self.assertIn('RouteRunner', names)
        self.assertIn('StoryRun', names)
        self.assertIn('StoryTrigger', [cls for _, cls in config['trigger_tasks']])


if __name__ == '__main__':
    unittest.main(verbosity=2)
