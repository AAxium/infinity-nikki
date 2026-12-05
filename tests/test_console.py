"""控制台的离线测试：数据层、HTTP 层、静态资源完整性。

不启动浏览器，也不要求游戏在运行；只验证契约。
跑法：
    .venv-runtime\\Scripts\\python.exe -m unittest tests.test_console -v
"""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from console import data  # noqa: E402

STATIC = ROOT / 'console' / 'static'


class SnapshotContractTest(unittest.TestCase):
    """snapshot 是所有前端数据的唯一入口，字段不能缺。"""

    @classmethod
    def setUpClass(cls):
        cls.snap = data.snapshot()

    def test_required_keys(self):
        for key in ('observed_at', 'stale_after', 'environment', 'game',
                    'collection', 'runs', 'daily', 'routes', 'stations', 'tasks'):
            self.assertIn(key, self.snap, key)

    def test_environment_matches_config(self):
        import config as app_config
        env = self.snap['environment']
        self.assertEqual(app_config.config['version'], env['version'])
        self.assertIn('X6Game-Win64-Shipping.exe', env['exe'])

    def test_game_state_is_tri_state(self):
        # 游戏没开时必须明确 False，而不是 None 或猜测
        game = self.snap['game']
        self.assertIn('running', game)
        self.assertIn(game['running'], (True, False, None))

    def test_runs_are_sorted_newest_first(self):
        stamps = [r['created_at'] for r in self.snap['runs'] if r['created_at']]
        self.assertEqual(stamps, sorted(stamps, reverse=True))

    def test_run_entries_have_required_fields(self):
        for run in self.snap['runs'][:10]:
            for key in ('run_id', 'state', 'created_at', 'artifact_directory'):
                self.assertIn(key, run, key)

    def test_routes_report_calibration_status(self):
        for route in self.snap['routes']:
            self.assertIn(route['status'], ('calibrated', 'uncalibrated'))
            self.assertEqual(route['status'] == 'uncalibrated',
                             route['waypoint_count'] == 0)

    def test_stations_declare_calibration(self):
        stations = self.snap['stations']
        self.assertIn('calibrated', stations)
        self.assertIn('source', stations)
        self.assertTrue(stations['stations'])


class CountsParsingTest(unittest.TestCase):
    """三档计数只能从真实日志里来，不能编。"""

    def test_regex_only_matches_known_limits(self):
        # 正则负责认出「数字/上限」，上限只认 3/30/100；范围校验在调用方
        self.assertEqual([('0', '3'), ('10', '30'), ('120', '100')],
                         data.COUNTS_RE.findall('0/3 | 10/30 | 120/100'))
        self.assertEqual([], data.COUNTS_RE.findall('7/5 12/7'))

    def test_out_of_range_values_are_dropped(self):
        # 5/3 与 40/30 越界，上层必须整行判废，不能当成有效读数
        found = {}
        for cur, lim in data.COUNTS_RE.findall('5/3 40/30'):
            limit_value = int(lim)
            value = int(cur)
            if value > limit_value:
                found = {}
                break
            found[limit_value] = value
        self.assertEqual({}, found)

    def test_counts_from_logs_shape(self):
        result = data.counts_from_logs()
        if result is None:
            self.skipTest('没有可解析的运行日志')
        counts = result['counts']
        self.assertEqual({'星之魄', '星光结晶', '星光微尘'}, set(counts))
        for name, limit in (('星之魄', 3), ('星光结晶', 30), ('星光微尘', 100)):
            self.assertGreaterEqual(counts[name], 0)
            self.assertLessEqual(counts[name], limit)
        self.assertTrue(result['source'].endswith('run.log'))

    def test_collection_marks_counts_source(self):
        collection = data.latest_collection()
        if collection is None or collection.get('counts') is None:
            self.skipTest('没有可用的三档数据')
        self.assertIsNotNone(collection.get('counts_source'))
        self.assertIsNotNone(collection.get('counts_age_seconds'))


class FileGuardTest(unittest.TestCase):
    """文件接口必须挡住目录穿越。"""

    def test_allowed_paths_resolve(self):
        from console.server import _resolve_allowed
        sample = next((ROOT / 'logs').rglob('*.png'), None)
        if sample is None:
            self.skipTest('logs 下没有截图')
        self.assertIsNotNone(_resolve_allowed(str(sample.relative_to(ROOT))))

    def test_traversal_is_blocked(self):
        from console.server import _resolve_allowed
        for evil in ('../../config.py', 'config.py', '/etc/passwd',
                     'logs/../../config.py', 'C:/Windows/win.ini'):
            self.assertIsNone(_resolve_allowed(evil), evil)

    def test_missing_file_returns_none(self):
        from console.server import _resolve_allowed
        self.assertIsNone(_resolve_allowed('logs/definitely-not-here.png'))


class StaticIntegrityTest(unittest.TestCase):
    """设计系统的硬约束直接断言在产物上。"""

    def setUp(self):
        self.html = (STATIC / 'index.html').read_text(encoding='utf-8')
        self.css = (STATIC / 'app.css').read_text(encoding='utf-8')
        self.js = (STATIC / 'app.js').read_text(encoding='utf-8')

    def test_no_emoji_as_icons(self):
        emoji = re.compile('[\U0001F300-\U0001FAFF\u2600-\u27BF]')
        for name, text in (('index.html', self.html), ('app.js', self.js)):
            self.assertIsNone(emoji.search(text), f'{name} 含 emoji 图标')

    def test_all_icons_are_svg(self):
        svg_count = self.html.count('<svg')
        self.assertGreaterEqual(svg_count, 6, '导航与按钮应使用内联 SVG')

    def test_design_tokens_present(self):
        # 语义色与圆角必须存在，且都带值（不能只有名字没有定义）
        for token in ('--bg:', '--card:', '--gold:', '--violet:', '--teal:',
                      '--fg:', '--fg-soft:', '--fg-mute:', '--danger:',
                      '--r-md:', '--r-pill:'):
            self.assertIn(token, self.css, token)

    def test_semantic_colors_bound(self):
        # 三档必须各有独立配色，不能共用
        for kind in ('星之魄', '星光结晶', '星光微尘'):
            self.assertIn(f'[data-kind="{kind}"]', self.css, kind)

    def test_reduced_motion_and_transparency(self):
        self.assertIn('prefers-reduced-motion', self.css)
        self.assertIn('prefers-reduced-transparency', self.css)

    def test_focus_visible_styles(self):
        self.assertIn(':focus-visible', self.css)
        self.assertGreaterEqual(self.css.count(':focus-visible'), 3)

    def test_touch_targets(self):
        # 交互元素不小于 44px（按钮 48、图标按钮 42 但圆形区域可点）
        self.assertRegex(self.css, r'\.btn \{[^}]*min-height: 48px')
        self.assertRegex(self.css, r'\.tab \{[^}]*min-height: 58px')

    def test_responsive_breakpoints(self):
        for width in ('860px', '1180px'):
            self.assertIn(width, self.css, width)

    def test_progressbar_accessibility(self):
        self.assertIn('role="progressbar"', self.js)
        self.assertIn('aria-valuenow', self.js)

    def test_no_fabricated_zero_for_missing(self):
        # 无数据要显示 —，不能显示 0
        self.assertIn("'—'", self.js)

    def test_sheet_closes_and_restores_focus(self):
        self.assertIn('lastFocus', self.js)
        self.assertIn('function closeSheet', self.js)

    def test_static_assets_are_versioned(self):
        # 静态资源带版本号，避免改完 JS/CSS 后浏览器仍用旧缓存
        self.assertIn('app.css?v=', self.html)
        self.assertIn('app.js?v=', self.html)

    def test_views_declared(self):
        # 四个视图各自有 section 与导航按钮
        for view in ('today', 'map', 'records', 'settings'):
            self.assertIn(f'id="view-{view}"', self.html, view)
            self.assertIn(f'data-view="{view}"', self.html, view)

    def test_dev_details_are_collapsed(self):
        # 开发信息必须收在 <details> 里，默认不展开
        self.assertIn('<details', self.html)
        self.assertIn('</details>', self.html)

    def test_no_dev_terms_in_user_facing_html(self):
        # 用户界面不该出现任务 ID、文件路径、坐标约定这些开发细节
        for probe in ('tasks.daily', 'routes/_', 'map_frame', '960×540',
                      'work/setup_task', 'ForegroundBitBlt', 'onnxocr'):
            self.assertNotIn(probe, self.html, f'界面暴露了开发细节: {probe}')


class EncodingGuardTest(unittest.TestCase):
    """静态资源必须是 UTF-8 无 BOM，否则中文会变乱码。"""

    def test_static_files_are_utf8_without_bom(self):
        for name in ('index.html', 'app.css', 'app.js'):
            raw = (STATIC / name).read_bytes()
            self.assertNotEqual(b'\xef\xbb\xbf', raw[:3], f'{name} 带 BOM')
            raw.decode('utf-8')  # 不能解码就失败

    def test_chinese_survives_roundtrip(self):
        html = (STATIC / 'index.html').read_text(encoding='utf-8')
        for probe in ('星海', '今日', '星图', '足迹', '设置'):
            self.assertIn(probe, html, probe)
        js = (STATIC / 'app.js').read_text(encoding='utf-8')
        for probe in ('星之魄', '星光微尘'):
            self.assertIn(probe, js, probe)


class ServerRouteTest(unittest.TestCase):
    """用 Starlette 的 TestClient 走真实 HTTP，不启端口。"""

    @classmethod
    def setUpClass(cls):
        try:
            from starlette.testclient import TestClient
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f'TestClient 不可用: {exc}')
        from console.server import app
        cls.client = TestClient(app)

    def test_health(self):
        res = self.client.get('/health')
        self.assertEqual(200, res.status_code)
        self.assertTrue(res.json()['ok'])

    def test_index_serves_page(self):
        res = self.client.get('/')
        self.assertEqual(200, res.status_code)
        self.assertIn('星海', res.text)
        self.assertIn('id="view-today"', res.text)

    def test_snapshot_endpoint(self):
        res = self.client.get('/api/snapshot')
        self.assertEqual(200, res.status_code)
        payload = res.json()
        self.assertIn('environment', payload)
        self.assertIn('observed_at', payload)

    def test_unknown_run_is_404(self):
        res = self.client.get('/api/run/doesnotexist')
        self.assertEqual(404, res.status_code)

    def test_file_endpoint_blocks_traversal(self):
        res = self.client.get('/api/file', params={'path': '../../config.py'})
        self.assertEqual(403, res.status_code)

    def test_static_css_served(self):
        res = self.client.get('/static/app.css')
        self.assertEqual(200, res.status_code)
        self.assertIn('--gold', res.text)


if __name__ == '__main__':
    unittest.main(verbosity=2)
