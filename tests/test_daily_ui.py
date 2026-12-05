"""界面判据与按键映射的离线回归。

这些测试不需要游戏、不需要窗口，全部基于包内自带的实机截图
`tests/images/*.png`。目的：把「美鸭梨打不开」那次误判固定住，
防止有人再把菜单键从 Esc 改成 CapsLock。

跑法：
    .venv-runtime\\Scripts\\python.exe -m unittest tests.test_daily_ui -v
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tasks import daily_ui  # noqa: E402

IMAGES = ROOT / 'tests' / 'images'


class ClassifyTest(unittest.TestCase):
    """classify() 必须只靠 OCR 文字就分清四种界面。"""

    def test_dig_wins_over_pearpal(self):
        # 挖掘界面同时含有「美鸭梨」字样，判据顺序必须让 dig 优先，
        # 否则 open_dig() 会把挖掘界面误判成还没进去，反复点击。
        texts = ['美鸭梨挖掘', '挖掘队列（4/4）', '选择物资', '采集物资：70/72']
        self.assertEqual('dig', daily_ui.classify(texts))

    def test_map(self):
        self.assertEqual('map', daily_ui.classify(['地图', '标记点筛选', '创建标记点']))

    def test_world(self):
        self.assertEqual('world', daily_ui.classify(['CapsLock', '心誓', 'L.Shift']))

    def test_unknown_when_nothing_matches(self):
        self.assertEqual('unknown', daily_ui.classify(['照片已保存', '编辑照片']))

    def test_accepts_plain_string(self):
        self.assertEqual('map', daily_ui.classify('地图 标记点筛选'))


class KeyMappingTest(unittest.TestCase):
    """按键映射的契约：菜单键是 Esc，不是 CapsLock。"""

    def test_open_pearpal_presses_esc_not_capslock(self):
        pressed = []

        class FakeUI(daily_ui.DailyUI):
            def state(self, frame=None):
                return 'world' if not pressed else 'pearpal'

            def key(self, name, wait=1.5):
                pressed.append(name)

        ui = FakeUI(task=None)
        self.assertTrue(ui.open_pearpal(retries=3))
        self.assertEqual(['esc'], pressed,
                         '美鸭梨菜单键必须是 esc；capslock 只折叠顶部图标栏')

    def test_capslock_is_not_used_as_menu_key(self):
        # 源码级断言：防止有人把 open_pearpal 改回 capslock。
        # 只看代码行，跳过文档字符串（注释里提到 capslock 是说明，不是用法）。
        import io
        import tokenize
        src = (ROOT / 'tasks' / 'daily_ui.py').read_text(encoding='utf-8')
        body = src.split('def open_pearpal', 1)[1].split('def close_pearpal', 1)[0]
        code_only = []
        for tok in tokenize.generate_tokens(io.StringIO(body).readline):
            if tok.type in (tokenize.STRING, tokenize.COMMENT):
                continue
            code_only.append(tok.string)
        self.assertNotIn('capslock', ' '.join(code_only).lower())


class CoordTest(unittest.TestCase):
    """坐标常量的形状约束。"""

    def test_coords_are_inside_1080p(self):
        for name, (x, y) in daily_ui.COORDS.items():
            with self.subTest(name=name):
                self.assertTrue(0 <= x <= 1920, f'{name} x 越界')
                self.assertTrue(0 <= y <= 1080, f'{name} y 越界')

    def test_to_rel_round_trip(self):
        rx, ry = daily_ui.to_rel((960, 540))
        self.assertAlmostEqual(rx, 0.5)
        self.assertAlmostEqual(ry, 0.5)


class DownTimePlumbingTest(unittest.TestCase):
    """down_time 必须真的传到 Pynput，不能被适配器吞掉。"""

    def test_send_key_forwards_down_time(self):
        seen = {}

        class FakeInter:
            def send_key(self, name, down_time=0.01):
                seen['down_time'] = down_time

        class FakeWin:
            def is_foreground(self):
                return True

        class FakeDM:
            capture_method = type('C', (), {'width': 1920, 'height': 1080})()
            interaction = FakeInter()
            hwnd_window = FakeWin()

        ad = daily_ui.DeviceUI(FakeDM(), ocr_lib=None)
        ad.send_key('esc', down_time=0.12, after_sleep=0)
        self.assertEqual(0.12, seen['down_time'],
                         'DeviceUI.send_key 必须把 down_time 传给 Pynput')

    def test_click_forwards_down_time(self):
        seen = {}

        class FakeInter:
            def click(self, x, y, down_time=0.01):
                seen['down_time'] = down_time

        class FakeDM:
            capture_method = type('C', (), {'width': 1920, 'height': 1080})()
            interaction = FakeInter()
            hwnd_window = type('W', (), {'is_foreground': lambda self: True})()

        ad = daily_ui.DeviceUI(FakeDM(), ocr_lib=None)
        ad.click_relative(0.5, 0.5, after_sleep=0, down_time=0.18)
        self.assertEqual(0.18, seen['down_time'],
                         'DeviceUI.click_relative 必须把 down_time 传给 Pynput')


if __name__ == '__main__':
    unittest.main(verbosity=2)
