"""统一的启动入口：双击这一个就跑桌面版，参数透传给 start_desktop。

保留这个薄壳是为了让「软件」有一个固定名字：
    星海控制台.exe  ←（打包后）
    星海控制台.lnk  → pythonw start_console_app.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

if __name__ == '__main__':
    from start_desktop import main
    sys.exit(main())
