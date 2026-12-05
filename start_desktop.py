"""星海控制台 · 桌面应用外壳。

把 console 页面装进一个原生窗口（WebView2），不再依赖浏览器：
  * 内嵌 uvicorn 在后台线程跑 console.server 的同一个 Starlette app；
  * 主窗口用 pywebview（WinForms + WebView2）显示 http://127.0.0.1:<随机端口>/；
  * 端口默认随机空闲端口，避免与已开的浏览器版撞车；
  * 窗口关闭 → 停服务 → 进程退出，不留后台残留。

跑法：
    .venv-runtime\\Scripts\\python.exe start_desktop.py
    .venv-runtime\\Scripts\\python.exe start_desktop.py --port 8770   # 固定端口
    .venv-runtime\\Scripts\\python.exe start_desktop.py --browser     # 退回浏览器模式

打包（可选，生成 exe）：
    .venv-runtime\\Scripts\\python.exe -m pip install pyinstaller
    .venv-runtime\\Scripts\\pyinstaller.exe --noconfirm --windowed --name 星海控制台 ^
        --add-data "console;console" --add-data "routes;routes" --add-data "configs;configs" ^
        --hidden-import webview.platforms.winforms start_desktop.py
"""
import argparse
import os
import socket
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

APP_NAME = '星海控制台'
# WebView2 里 CSS 视口比窗口窄约 100px（滚动条 + 边框），
# 而地图页要放下「地图 + 右栏 264px」两列至少需要 1280 CSS px，
# 所以默认窗口开到 1520×940 CSS：扣掉损耗后仍有余量。
TARGET_CSS_SIZE = (1520, 940)
MIN_CSS_SIZE = (1040, 700)


def dpi_scale():
    """系统的显示器缩放（1.0 = 100%，1.25 = 125%）。

    实测：本机 WebView2 里 devicePixelRatio = 1.25，
    说明窗口给的是物理像素、页面按 CSS 像素布局，两者差一个缩放比。
    """
    try:
        import ctypes
        try:
            return ctypes.windll.user32.GetDpiForSystem() / 96.0
        except Exception:
            dc = ctypes.windll.user32.GetDC(0)
            dpi = ctypes.windll.gdi32.GetDeviceCaps(dc, 88)  # LOGPIXELSX
            ctypes.windll.user32.ReleaseDC(0, dc)
            return dpi / 96.0 if dpi else 1.0
    except Exception:
        return 1.0


def window_pixels(css_size):
    """目标 CSS 尺寸 → 窗口物理像素。

    WebView2 的 Web 视口 = 窗口客户区 / 缩放。想让页面拿到 css_size 的布局宽度，
    窗口必须给 css_size × 缩放，再加边框补偿。
    """
    scale = dpi_scale()
    return (int(round(css_size[0] * scale)) + 16, int(round(css_size[1] * scale)) + 16)


def free_port(preferred=None):
    """拿一个可用端口：优先用指定端口，被占用就退回随机空闲端口。"""
    def probe(port):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(('127.0.0.1', port))
                return True
            except OSError:
                return False

    if preferred and probe(preferred):
        return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def already_running():
    """单实例：已经有桌面版在跑就不再开第二个窗口（否则会出现两个同名窗口抢焦点）。"""
    try:
        import psutil
    except Exception:
        return None
    me = os.getpid()
    for proc in psutil.process_iter(['pid', 'cmdline']):
        if proc.info['pid'] == me:
            continue
        cmd = ' '.join(proc.info.get('cmdline') or [])
        if 'start_desktop.py' in cmd and '--browser' not in cmd:
            try:
                if proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE:
                    return proc.info['pid']
            except Exception:
                continue
    return None


class ServerThread(threading.Thread):
    """在后台跑 Starlette app；daemon 化，主窗口关掉就随之退出。"""

    def __init__(self, port):
        super().__init__(name='console-server', daemon=True)
        self.port = port
        self._server = None
        self._ready = threading.Event()

    def run(self):
        import uvicorn
        from console.server import app

        config = uvicorn.Config(app, host='127.0.0.1', port=self.port,
                                log_level='warning', access_log=False)
        self._server = uvicorn.Server(config)
        # uvicorn 自己装信号处理，非主线程里会失败，这里屏蔽掉
        self._server.install_signal_handlers = lambda: None
        self._ready.set()
        threading.Thread(target=self._warmup, name='console-warmup', daemon=True).start()
        self._server.run()

    @staticmethod
    def _warmup():
        """预热一次快照。

        首次 snapshot 要导入 psutil 并枚举进程，实测 3 秒左右；
        放在后台线程里跑，窗口打开时前端第一帧就不会卡在骨架上。
        """
        try:
            from console import data
            data.snapshot()
        except Exception:
            pass

    def wait_ready(self, timeout=10.0):
        """等 HTTP 真的能应答，而不是只等线程起来。"""
        deadline = time.time() + timeout
        self._ready.wait(2)
        import urllib.request
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f'http://127.0.0.1:{self.port}/health',
                                            timeout=1) as res:
                    if res.status == 200:
                        return True
            except Exception:
                time.sleep(0.15)
        return False

    def stop(self):
        if self._server is not None:
            self._server.should_exit = True


def run_browser_mode(port):
    from console.server import serve
    print(f'{APP_NAME}: http://127.0.0.1:{port}/')
    serve(port, open_browser=True)


def run_desktop(port, debug=False, diag=False):
    try:
        import webview
    except ImportError:
        print('缺少 pywebview，退回浏览器模式。安装：pip install pywebview')
        run_browser_mode(port)
        return 0

    server = ServerThread(port)
    server.start()
    if not server.wait_ready():
        print('控制台服务未能在 10 秒内就绪，退回浏览器模式。')
        server.stop()
        run_browser_mode(port)
        return 1

    url = f'http://127.0.0.1:{port}/#map'
    if diag:
        url = f'http://127.0.0.1:{port}/?diag=1#map'
    width, height = window_pixels(TARGET_CSS_SIZE)
    min_w, min_h = window_pixels(MIN_CSS_SIZE)
    window = webview.create_window(
        APP_NAME,
        url,
        width=width,
        height=height,
        min_size=(min_w, min_h),
        background_color='#0B0A14',
        text_select=True,
    )

    def on_closing():
        server.stop()
        return True

    window.events.closing += on_closing
    try:
        # gui=None 让 pywebview 自选后端：Windows 上是 EdgeChromium(WebView2)
        webview.start(debug=debug)
    finally:
        server.stop()
        time.sleep(0.2)
    return 0


def main():
    parser = argparse.ArgumentParser(description=f'{APP_NAME} 桌面版')
    parser.add_argument('--port', type=int, default=0,
                        help='固定端口；省略则用随机空闲端口')
    parser.add_argument('--browser', action='store_true', help='不开原生窗口，直接用浏览器')
    parser.add_argument('--debug', action='store_true', help='打开 WebView 开发者工具')
    parser.add_argument('--diag', action='store_true',
                        help='页面副标题显示布局实测宽度（排查响应式问题）')
    parser.add_argument('--allow-multi', action='store_true', help='允许同时开多个窗口')
    args = parser.parse_args()

    if not args.browser and not args.allow_multi:
        running = already_running()
        if running:
            print(f'{APP_NAME} 已在运行（PID {running}），不再重复打开。')
            return 0

    port = free_port(args.port or None)
    if args.browser:
        run_browser_mode(port)
        return 0
    return run_desktop(port, args.debug, args.diag)


if __name__ == '__main__':
    sys.exit(main())
