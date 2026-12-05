"""打包项目：只收源码与文档，排除虚拟环境、日志、缓存、实机截图。

用法：
    python work/pack.py                     # 生成 ../infinity-nikki-<日期>.zip
    python work/pack.py --out D:\\x.zip      # 指定输出
    python work/pack.py --with-logs         # 附带 logs 里的文本记录（不含 png）
    python work/pack.py --list              # 只打印清单，不打包

排除规则写在 EXCLUDE_DIRS / EXCLUDE_FILES / EXCLUDE_PATTERNS 里，
改规则只改这里，不要在各个脚本里各写一份。
"""
import argparse
import fnmatch
import os
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PARENT = ROOT.parent

# 整个目录都不要（相对项目根）
EXCLUDE_DIRS = {
    '.venv', '.venv-runtime', '.venv313',
    '__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache',
    'cache',            # onnxruntime 优化后的模型，60 MB，可重建
    'screenshots',      # ok-script 运行期截图
    '.git', '.idea', '.vscode',
}

# 目录名前缀排除（V3.0 数据集）：_rejected_* 是被剔除的静止帧/分辨率不符帧，
# 体积大且无价值；dataset/frames 下的大批原始帧也默认不收，
# 因为采集脚本可重建，而包的主要用途是交接源码与工具。
EXCLUDE_DIR_PREFIXES = (
    '_rejected',
)
# dataset/frames 整目录默认排除（约 570 MB），加 --with-frames 才收
EXCLUDE_IF_NO_FRAMES = 'dataset/frames'

# 单个文件不要
EXCLUDE_FILES = {
    '.DS_Store', 'Thumbs.db', 'desktop.ini',
}

# 文件名模式不要
EXCLUDE_PATTERNS = [
    '*.pyc', '*.pyo', '*.pyd',
    '*.log',            # 运行日志（--with-logs 时放行文本）
    '*.tmp', '*.bak', '*.orig', '*.rej',
    '~$*',
    # ok-script 单实例锁：含本机绝对路径与 PID，进包会在新机器上误判「已有实例在跑」
    'ok-script-*.pid',
    '*.pid', '*.lock',
]

# logs 目录：默认整个跳过；--with-logs 时只收小体积文本
LOG_TEXT_PATTERNS = ['*.log', '*.json', '*.txt', '*.md']
LOG_TEXT_MAX_BYTES = 512 * 1024

# 实机截图夹具必须保留（测试要用），它们在 tests/images/ 下
KEEP_ALWAYS = {'tests/images'}

# 父目录里属于本项目的环境定义文件，一并收进包（放在包的根，与项目同级）
PARENT_FILES = [
    'requirements.txt',
    'requirements-lock.txt',
    '.python-version',
]


def _rel(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _excluded(rel: str, name: str) -> bool:
    for pat in EXCLUDE_PATTERNS:
        if fnmatch.fnmatch(name, pat):
            return True
    return name in EXCLUDE_FILES


def collect(with_logs: bool = False, with_frames: bool = False):
    """返回 (要打包的文件列表, 跳过的统计)。

    文件列表里的每个元素是 (源路径, 压缩包内相对路径) 二元组。

    with_frames=False 时排除 dataset/frames（原始采集帧，体积大且可重建），
    但保留 dataset/*.json 与 README，标注与划分是手工成果，不能丢。
    """
    files, skipped = [], {'dir': 0, 'file': 0, 'log': 0, 'frames': 0}

    for dirpath, dirnames, filenames in os.walk(ROOT):
        here = Path(dirpath)
        rel_dir = _rel(here) if here != ROOT else ''

        # 剪枝：整目录排除
        kept = []
        for d in sorted(dirnames):
            rel = f'{rel_dir}/{d}' if rel_dir else d
            if d in EXCLUDE_DIRS:
                skipped['dir'] += 1
                continue
            if any(d.startswith(p) for p in EXCLUDE_DIR_PREFIXES):
                skipped['dir'] += 1
                continue
            if d == 'logs' and not with_logs:
                skipped['dir'] += 1
                continue
            if rel == EXCLUDE_IF_NO_FRAMES and not with_frames:
                skipped['frames'] += 1
                continue
            kept.append(d)
        dirnames[:] = kept

        for name in sorted(filenames):
            path = here / name
            rel = f'{rel_dir}/{name}' if rel_dir else name
            if _excluded(rel, name):
                skipped['file'] += 1
                continue
            # 日志目录里只收文本
            if rel.startswith('logs/'):
                if not any(fnmatch.fnmatch(name, p) for p in LOG_TEXT_PATTERNS):
                    skipped['log'] += 1
                    continue
                try:
                    if path.stat().st_size > LOG_TEXT_MAX_BYTES:
                        skipped['log'] += 1
                        continue
                except OSError:
                    skipped['log'] += 1
                    continue
            files.append((path, rel))

    # 父目录的环境定义文件（requirements 等），放进包的项目根，便于单独还原环境
    for name in PARENT_FILES:
        src = PARENT / name
        if src.is_file():
            files.append((src, name))

    return files, skipped


def write_zip(files, out: Path, prefix: str = 'infinity-nikki'):
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path, rel in files:
            z.write(path, f'{prefix}/{rel}')
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default=None)
    ap.add_argument('--with-logs', action='store_true')
    ap.add_argument('--with-frames', action='store_true',
                    help='连 dataset/frames 的原始采集帧一起打包（体积大，默认不收）')
    ap.add_argument('--list', action='store_true')
    args = ap.parse_args()

    files, skipped = collect(args.with_logs, args.with_frames)
    total = sum(p.stat().st_size for p, _ in files if p.exists())

    if args.list:
        for p, rel in files:
            print(f'{p.stat().st_size:>9}  {rel}')
        print()
        print(f'文件 {len(files)} 个，原始 {total / 1024 / 1024:.2f} MB')
        print(f'跳过目录 {skipped["dir"]}，跳过文件 {skipped["file"]}，'
              f'跳过日志 {skipped["log"]}，跳过 frames 目录 {skipped["frames"]}')
        return 0

    stamp = datetime.now().strftime('%Y-%m-%d')
    out = Path(args.out) if args.out else PARENT / f'infinity-nikki-{stamp}.zip'
    write_zip(files, out)

    size = out.stat().st_size
    print(f'打包完成: {out}')
    print(f'文件 {len(files)} 个，原始 {total / 1024 / 1024:.2f} MB '
          f'→ 压缩后 {size / 1024 / 1024:.2f} MB')
    print(f'跳过目录 {skipped["dir"]}，跳过文件 {skipped["file"]}，'
          f'跳过日志 {skipped["log"]}，跳过 frames 目录 {skipped["frames"]}')
    if not args.with_frames:
        print('提示：dataset/frames 未打包（采集帧可重建）。'
              '需要时加 --with-frames')
    return 0


if __name__ == '__main__':
    sys.exit(main())
