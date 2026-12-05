"""桌面外壳的离线测试：端口选择、内嵌服务、窗口参数。

不打开任何窗口，也不要求游戏在线——只验证把网页装成软件的那层逻辑。
跑法：
    .venv-runtime\\Scripts\\python.exe -m unittest tests.test_desktop -v
"""
import socket
import sys
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import start_desktop  # noqa: E402


class FreePortTest(unittest.TestCase):
    def test_returns_bindable_port(self):
        port = start_desktop.free_port()
        self.assertIsInstance(port, int)
        self.assertTrue(1024 < port < 65536)
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(('127.0.0.1', port))  # 不应抛 OSError

    def test_preferred_port_is_used_when_free(self):
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            wanted = probe.getsockname()[1]
        self.assertEqual(start_desktop.free_port(wanted), wanted)

    def test_occupied_port_falls_back(self):
        # 先占住一个端口，再要求用它：必须换一个能用的，而不是硬失败
        with socket.socket() as blocker:
            blocker.bind(('127.0.0.1', 0))
            blocker.listen(1)
            taken = blocker.getsockname()[1]
            chosen = start_desktop.free_port(taken)
            self.assertNotEqual(chosen, taken)
            self.assertIsInstance(chosen, int)


class ServerThreadTest(unittest.TestCase):
    """内嵌服务必须真的能应答 /health，且 stop() 后线程能退出。"""

    def test_serves_health_and_stops(self):
        port = start_desktop.free_port()
        server = start_desktop.ServerThread(port)
        server.start()
        try:
            self.assertTrue(server.wait_ready(timeout=15), '内嵌服务未就绪')
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=10) as res:
                self.assertEqual(res.status, 200)
                self.assertIn(b'"ok"', res.read())
            # 首次 snapshot 要导入 psutil 并枚举进程，实测可达数秒，超时给足
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/snapshot',
                                        timeout=60) as res:
                body = res.read()
            self.assertIn(b'environment', body)
            self.assertIn(b'routes', body)
        finally:
            server.stop()
            server.join(timeout=15)
        self.assertFalse(server.is_alive(), '停止后服务线程仍在运行')

    def test_warmup_prefills_snapshot(self):
        # 预热线程跑过一次后，第二次 snapshot 必须很快（<3s），否则前端首帧会长时间空转
        import time
        port = start_desktop.free_port()
        server = start_desktop.ServerThread(port)
        server.start()
        try:
            self.assertTrue(server.wait_ready(timeout=15))
            time.sleep(4)  # 等后台预热完成
            started = time.time()
            with urllib.request.urlopen(f'http://127.0.0.1:{port}/api/snapshot', timeout=60) as res:
                res.read()
            self.assertLess(time.time() - started, 3.0, 'snapshot 仍然很慢，预热没生效')
        finally:
            server.stop()
            server.join(timeout=15)


class WindowConfigTest(unittest.TestCase):
    def test_window_constants_are_sane(self):
        self.assertTrue(start_desktop.APP_NAME)
        w, h = start_desktop.TARGET_CSS_SIZE
        min_w, min_h = start_desktop.MIN_CSS_SIZE
        self.assertGreater(w, min_w)
        self.assertGreater(h, min_h)
        # 地图视图需要 地图+右栏 两列，低于 1280 就会挤成一列或裁掉右栏
        self.assertGreaterEqual(w, 1280, '默认窗口宽度不足以放下地图与右栏')
        self.assertGreaterEqual(min_w, 1024, '再窄地图就只剩骨架宽度')

    def test_window_pixels_follow_dpi(self):
        scale = start_desktop.dpi_scale()
        self.assertGreater(scale, 0.5)
        self.assertLess(scale, 4.0)
        width, height = start_desktop.window_pixels(start_desktop.TARGET_CSS_SIZE)
        self.assertGreaterEqual(width, start_desktop.TARGET_CSS_SIZE[0])
        self.assertGreaterEqual(height, start_desktop.TARGET_CSS_SIZE[1])
        # 物理尺寸 ≈ CSS 尺寸 × 缩放，再加最多 20px 的边框补偿
        self.assertAlmostEqual(width, round(start_desktop.TARGET_CSS_SIZE[0] * scale),
                               delta=20)
        self.assertAlmostEqual(height, round(start_desktop.TARGET_CSS_SIZE[1] * scale),
                               delta=20)

    def test_entry_point_exists(self):
        self.assertTrue((ROOT / 'start_desktop.py').is_file())
        self.assertTrue((ROOT / 'start_console_app.py').is_file())


if __name__ == '__main__':
    unittest.main(verbosity=2)
