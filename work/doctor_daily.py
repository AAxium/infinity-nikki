"""一键清日常的环境自检：在点控制台按钮之前，先把所有前置条件验一遍。

不启动游戏、不发按键、不改任何状态，只读。
目的：把「点了没反应」拆成具体的、能修的一条条。

跑法：
    .venv-runtime\\Scripts\\python.exe work\\doctor_daily.py
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OK = 'OK  '
BAD = 'FAIL'
WARN = 'WARN'

results = []


def check(name, fn, hint=''):
    try:
        passed, detail = fn()
    except Exception as exc:
        passed, detail = False, f'{type(exc).__name__}: {exc}'
    tag = OK if passed is True else (WARN if passed == 'warn' else BAD)
    results.append((tag, name, detail, hint))
    print(f'  [{tag}] {name}')
    if detail:
        print(f'         {detail}')
    return passed


def c_python():
    v = sys.version_info
    ok = (v.major, v.minor) == (3, 12)
    return (True if ok else False,
            f'{v.major}.{v.minor}.{v.micro}' + ('' if ok else '（必须 3.12，onnxruntime 只到 cp312）'))


def c_imports():
    import ok, onnxruntime, cv2, psutil, win32gui  # noqa: F401
    return True, f'ok-script + onnxruntime {onnxruntime.__version__} + cv2 {cv2.__version__}'


def c_config():
    from config import config
    n = len(config.get('onetime_tasks', []))
    win = config.get('windows') or {}
    return (n > 0,
            f'{n} 个一次性任务；interaction={win.get("interaction")} '
            f'capture={win.get("capture_method")}')


def c_task_imports():
    import importlib
    from config import config
    bad = []
    for key in ('onetime_tasks', 'trigger_tasks'):
        for mod, cls in config.get(key, []):
            try:
                m = importlib.import_module(mod)
                if not hasattr(m, cls):
                    bad.append(f'{mod}.{cls}')
            except Exception as exc:
                bad.append(f'{mod}.{cls}: {type(exc).__name__}')
    return (not bad, '全部可导入' if not bad else '失败: ' + ', '.join(bad))


def c_plan_task():
    r = subprocess.run(['schtasks', '/Query', '/TN', 'OkScriptNikkiElevated'],
                       capture_output=True, text=True, encoding='gbk', errors='replace')
    if r.returncode == 0:
        return True, 'OkScriptNikkiElevated 已注册'
    return False, '未注册 → 用管理员跑 work/setup_task.py（会弹一次 UAC）'


def c_worker_cmd():
    cmd = ROOT / 'work' / 'run_worker.cmd'
    if not cmd.is_file():
        return False, '缺少 work/run_worker.cmd → 跑 work/setup_task.py 会自动生成'
    raw = cmd.read_bytes()
    if raw[:3] == b'\xef\xbb\xbf':
        return False, 'run_worker.cmd 有 UTF-8 BOM，cmd.exe 会报 ï»¿ 不是命令'
    if not all(b < 128 for b in raw):
        return False, 'run_worker.cmd 含非 ASCII 字符'
    text = raw.decode('ascii')
    # 检查里面写的路径是否真的存在
    missing = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('"') and line.count('"') >= 2:
            p = Path(line.split('"')[1])
            if p.suffix.lower() in ('.exe', '.py') and not p.exists():
                missing.append(str(p))
    if missing:
        return False, '路径不存在: ' + '; '.join(missing)
    return True, 'ASCII 无 BOM，路径全部存在'


def c_game():
    import psutil
    for p in psutil.process_iter(['name']):
        if (p.info.get('name') or '') == 'X6Game-Win64-Shipping.exe':
            return True, f'游戏在运行 (pid={p.pid})'
    return False, '游戏未运行 → 先启动并登录进大世界'


def c_window():
    import win32gui
    hits = []

    def cb(h, _):
        try:
            if win32gui.GetClassName(h) == 'UnrealWindow':
                if '暖暖' in win32gui.GetWindowText(h):
                    hits.append(h)
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, hits)
    if not hits:
        return False, '没找到 UnrealWindow + 标题含「暖暖」的窗口'
    h = hits[0]
    fg = win32gui.GetForegroundWindow() == h
    return True, f'hwnd={h} 在前台={fg}'


def c_admin():
    import ctypes
    if ctypes.windll.shell32.IsUserAnAdmin():
        return True, '当前进程是管理员'
    return 'warn', '当前进程非管理员（正常：真正跑任务时由计划任务提权）'


def c_fixtures():
    imgs = ROOT / 'tests' / 'images'
    need = ['world.png', 'map.png', 'dig.png', 'photo.png']
    missing = [n for n in need if not (imgs / n).is_file()]
    return (not missing,
            f'{len(need) - len(missing)}/{len(need)} 张关键截图在位' if not missing
            else '缺: ' + ', '.join(missing))


def c_key_mapping():
    """菜单键必须是 esc —— 这是上一轮定位的根因。"""
    from tasks import daily_ui
    src = (ROOT / 'tasks' / 'daily_ui.py').read_text(encoding='utf-8')
    body = src.split('def open_pearpal', 1)[1].split('def close_pearpal', 1)[0]
    if "_press_until('esc'" in body:
        return True, 'open_pearpal 发的是 esc'
    return False, 'open_pearpal 没用 esc，美鸭梨会打不开'


def c_keyword_coverage():
    """daily.py 的界面关键词有多少能在实机截图里命中。

    这是「一键清日常能不能走完」最直接的先行指标：
    没有截图证据的关键词，实机跑时大概率 await_text 超时。
    """
    import re

    import cv2
    from ok import OK
    from config import config

    imgs = ROOT / 'tests' / 'images'
    if not imgs.is_dir():
        return 'warn', '缺少 tests/images，跳过'

    settings = dict(config)
    settings.update(gui=None, use_gui=False, windows=None)
    settings['mcp'] = dict(settings.get('mcp') or {})
    settings['mcp']['enabled'] = False

    runtime = OK(settings)
    try:
        ocr = runtime.task_executor.ocr_lib()

        def flat(raw):
            out = []

            def walk(n):
                if isinstance(n, (list, tuple)):
                    if (len(n) == 2 and isinstance(n[1], (list, tuple))
                            and len(n[1]) == 2 and isinstance(n[1][0], str)):
                        out.append(n[1][0])
                        return
                    for c in n:
                        walk(c)

            walk(raw)
            return out

        texts = {}
        for p in sorted(imgs.glob('*.png')):
            texts[p.name] = flat(ocr.ocr(cv2.imread(str(p))))

        src = (ROOT / 'tasks' / 'daily.py').read_text(encoding='utf-8')
        pats = sorted(set(re.findall(
            r"(?:await_text|require|read)\(\s*r?['\"]([^'\"]+)['\"]", src)))

        skip = {r'\d+/350', r'\d{1,2}:\d{2}:\d{2}', r'^\d+$'}
        hit, miss = [], []
        for pat in pats:
            if pat in skip:
                continue
            try:
                rx = re.compile(pat)
            except re.error:
                continue
            where = [n for n, ts in texts.items() if any(rx.search(t) for t in ts)]
            (hit if where else miss).append(pat)

        total = len(hit) + len(miss)
        detail = f'{len(hit)}/{total} 个界面关键词有实机截图证据'
        if miss:
            detail += '\n         未验证: ' + ', '.join(miss[:8])
            if len(miss) > 8:
                detail += f' …共 {len(miss)} 个'
        return ('warn' if miss else True), detail
    finally:
        try:
            runtime.quit()
        except Exception:
            pass


def main():
    print('=' * 70)
    print('清日常一键启动 · 环境自检')
    print('=' * 70)
    print(f'项目根: {ROOT}\n')

    print('[1] 运行环境')
    check('Python 版本', c_python)
    check('依赖可导入', c_imports)
    check('config.py 注册表', c_config)
    check('任务类可导入', c_task_imports)

    print('\n[2] 提权链路（控制台按钮走这条）')
    check('计划任务已注册', c_plan_task)
    check('run_worker.cmd 完好', c_worker_cmd)
    check('当前进程权限', c_admin)

    print('\n[3] 游戏与窗口')
    check('游戏进程', c_game)
    check('游戏窗口', c_window)

    print('\n[4] 离线夹具与代码契约')
    check('实机截图夹具', c_fixtures)
    check('菜单键映射', c_key_mapping)
    check('日常流程关键词覆盖率', c_keyword_coverage)

    print('\n' + '=' * 70)
    fails = [r for r in results if r[0] == BAD]
    warns = [r for r in results if r[0] == WARN]
    print(f'结果: {len(results) - len(fails) - len(warns)} OK / '
          f'{len(warns)} WARN / {len(fails)} FAIL')
    if fails:
        print('\n必须先解决:')
        for tag, name, detail, hint in fails:
            print(f'  · {name}: {detail}')
            if hint:
                print(f'    → {hint}')
    else:
        print('\n全部通过，可以去控制台点「启动」了。')
    print('=' * 70)
    return 0 if not fails else 1


if __name__ == '__main__':
    sys.exit(main())
