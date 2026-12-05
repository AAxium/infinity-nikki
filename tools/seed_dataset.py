"""把现有 tests/images 里的实机截图导入数据集，作为 V3.0 的初始种子。

这些图是历史回归夹具，不是专门采集的，场景标签只能粗略推断。
**不做任何自动标注**——脚底和目标位置必须人工用 tools/annotate.py 标。

用法：
    python tools/seed_dataset.py            # 复制并登记
    python tools/seed_dataset.py --dry-run  # 只看会做什么
"""
import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'tests' / 'images'
DATASET = ROOT / 'dataset'
DEST = DATASET / 'frames' / 'seed_2026-12-05'
LABELS = DATASET / 'labels.json'
MANIFEST = DATASET / 'manifest.json'

# 依据文件名与已知内容推断的场景标签
SEED_SCENE = {
    'world.png': 'shore_day',
    'shards.png': 'shore_night',
    'shore-flowers.png': 'flower_field',
    'purple-rocks.png': 'rock_area',
    'star-map.png': 'map_overview',
    'valley-overview.png': 'map_overview',
    'map.png': 'map_overview',
    'dig.png': 'unknown',
    'photo.png': 'unknown',
}


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true')
    args = ap.parse_args()

    if not SRC.is_dir():
        print(f'找不到源目录：{SRC}')
        return 2

    files = sorted(p for p in SRC.glob('*.png'))
    if not files:
        print('源目录没有 PNG')
        return 2

    import cv2

    print(f'源：{SRC}')
    print(f'目标：{DEST}')
    print()

    entries = []
    for p in files:
        img = cv2.imread(str(p))
        if img is None:
            print(f'  跳过（读不出）: {p.name}')
            continue
        h, w = img.shape[:2]
        scene = SEED_SCENE.get(p.name, 'unknown')
        print(f'  {p.name:24} {w}x{h}  scene={scene}')
        if args.dry_run:
            continue
        DEST.mkdir(parents=True, exist_ok=True)
        target = DEST / p.name
        shutil.copy2(p, target)
        entries.append(dict(
            file=str(target.relative_to(ROOT)).replace('\\', '/'),
            width=w, height=h, scene=scene,
            session_id='seed_2026-12-05',
            sha256=sha256_of(target),
            camera_pitch='level', lighting='day',
            player=dict(feet=None, bbox=None, occluded=False, note=''),
            targets=[], negatives=[], annotated_at=None,
            source='tests/images seed',
        ))

    if args.dry_run:
        print('\n--dry-run：没有写任何文件')
        return 0

    # labels.json：合并，不覆盖已有标注
    labels = {'version': 1, 'images': []}
    if LABELS.is_file():
        try:
            labels = json.loads(LABELS.read_text(encoding='utf-8'))
        except Exception:
            pass
    have = {e['file'] for e in labels['images']}
    added = 0
    for e in entries:
        if e['file'] not in have:
            labels['images'].append(e)
            added += 1
    DATASET.mkdir(parents=True, exist_ok=True)
    LABELS.write_text(json.dumps(labels, ensure_ascii=False, indent=2), encoding='utf-8')

    # manifest.json
    manifest = {'version': 1, 'captures': []}
    if MANIFEST.is_file():
        try:
            manifest = json.loads(MANIFEST.read_text(encoding='utf-8'))
        except Exception:
            pass
    manifest['captures'].append(dict(
        scene='seed', directory=str(DEST.relative_to(ROOT)).replace('\\', '/'),
        started_at='2026-12-05', frame_count=len(entries),
        resolution=[entries[0]['width'], entries[0]['height']] if entries else [0, 0],
        frames=[{k: e[k] for k in ('file', 'width', 'height', 'scene', 'sha256')}
                for e in entries],
        note='从 tests/images 复制的历史夹具，仅作种子，需人工补标注'))
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')

    print()
    print(f'复制 {len(entries)} 张，labels.json 新增 {added} 条')
    print(f'注意：脚底与目标全部未标注，需要人工用 tools/annotate.py 补。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
