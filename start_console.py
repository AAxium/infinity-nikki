"""星海控制台启动器：双击即可，独立于 ok-script GUI。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def main():
    port = 8770
    for arg in sys.argv[1:]:
        if arg.isdigit():
            port = int(arg)
    from console.server import serve
    print(f'星海控制台: http://127.0.0.1:{port}/')
    serve(port, open_browser='--open' in sys.argv or True)


if __name__ == '__main__':
    main()
