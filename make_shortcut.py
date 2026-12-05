"""在桌面/开始菜单创建「星海控制台」快捷方式（指向 start_desktop.py）。

跑法：
    .venv-runtime\\Scripts\\python.exe make_shortcut.py            # 桌面
    .venv-runtime\\Scripts\\python.exe make_shortcut.py --start-menu
    .venv-runtime\\Scripts\\python.exe make_shortcut.py --remove

快捷方式目标用 .venv-runtime 的 pythonw.exe（无控制台窗口），参数是 start_desktop.py。
图标优先用 assets/star-console.ico，没有就用 pythonw 自带图标。
"""
import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = '星海控制台'


def pythonw():
    """优先 pythonw（无黑窗），退回当前解释器。

    `.venv-runtime` 按 AGENTS.md 的约定在外层工作区（本项目根是 infinity-nikki，
    venv 在它的父目录），所以两处都要找。
    """
    candidates = []
    for base in (ROOT / '.venv-runtime', ROOT.parent / '.venv-runtime'):
        candidates += [base / 'Scripts' / 'pythonw.exe', base / 'Scripts' / 'python.exe']
    import sysconfig
    scripts = Path(sysconfig.get_paths()['scripts'])
    candidates += [scripts / 'pythonw.exe', scripts / 'python.exe']
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return Path(sys.executable)


def icon():
    for rel in ('assets/star-console.ico', 'assets/icon.ico'):
        path = ROOT / rel
        if path.is_file():
            return path
    return None


def create(targets):
    interp = pythonw()
    script = ROOT / 'start_console_app.py'
    ico = icon()
    made = []
    for folder in targets:
        folder.mkdir(parents=True, exist_ok=True)
        link = folder / f'{NAME}.lnk'
        ps = [
            '$ws = New-Object -ComObject WScript.Shell;',
            f'$s = $ws.CreateShortcut("{link}");',
            f'$s.TargetPath = "{interp}";',
            f'$s.Arguments = \'"{script}"\';',
            f'$s.WorkingDirectory = "{ROOT}";',
            f'$s.Description = "{NAME} · 无限暖暖自动化只读面板";',
            '$s.WindowStyle = 1;',
        ]
        if ico:
            ps.append(f'$s.IconLocation = "{ico}";')
        ps.append('$s.Save();')
        result = subprocess.run(['powershell', '-NoProfile', '-Command', ' '.join(ps)],
                                capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or '创建快捷方式失败')
        made.append(link)
    return made


def remove(targets):
    removed = []
    for folder in targets:
        link = folder / f'{NAME}.lnk'
        if link.is_file():
            link.unlink()
            removed.append(link)
    return removed


def main():
    parser = argparse.ArgumentParser(description=f'创建 {NAME} 快捷方式')
    parser.add_argument('--start-menu', action='store_true', help='同时创建开始菜单项')
    parser.add_argument('--remove', action='store_true', help='删除已创建的快捷方式')
    args = parser.parse_args()

    home = Path.home()
    desktop = home / 'Desktop'
    if not desktop.is_dir():
        desktop = home / 'OneDrive' / 'Desktop'
    targets = [desktop]
    if args.start_menu:
        appdata = Path.home() / 'AppData' / 'Roaming'
        targets.append(appdata / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs')

    if args.remove:
        for path in remove(targets):
            print(f'已删除 {path}')
        return 0

    for path in create(targets):
        print(f'已创建 {path}')
    print(f'目标：{pythonw()} "{ROOT / "start_console_app.py"}"')
    return 0


if __name__ == '__main__':
    sys.exit(main())
