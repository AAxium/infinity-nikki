"""预标注：用现有检测器生成**提案**，供人工审阅。

## 这不是自动标注，不是真值

提案来自 `tasks/dust_vision` 的现有检测器，而 V3.1 正是要评估/替换这些
检测器。如果把提案直接当标注，评估就变成「用 A 评 A」的循环论证，
指标毫无意义。

所以本工具产出的每一帧都带：
  - `proposal: true`     明确标记是提案
  - `annotated_at: null` 不计入「已标注」，不参与任何指标

`tools/eval.py` 只统计 `annotated_at` 非空的帧，提案帧一律忽略。
`tools/annotate.py --from-proposals` 会把提案加载成**待审状态**，
人工逐帧接受/修改/删除后才写 `annotated_at`。

## 为什么值得做

从零画一个框约 3-5 秒，审阅一个提案约 0.5 秒。330 个负样本 + 170 个正样本
从 40 分钟降到 5 分钟。且提案错的地方正是检测器弱点，审阅时最容易注意到。

用法：
    python tools/preannotate.py                      # 全部帧
    python tools/preannotate.py --dir dataset/frames/xxx
    python tools/preannotate.py --preview            # 额外输出带框预览图
    python tools/preannotate.py --clear              # 清掉所有提案
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DATASET = ROOT / 'dataset'
LABELS = DATASET / 'labels.json'
PREVIEW = ROOT / 'logs' / 'preannotate'

# 检测器给的是中心点，这里造框的半边长（960×540 内部坐标）
DUST_HALF = 8
STAR_HALF = 10


def load_labels():
    if LABELS.is_file():
        try:
            return json.loads(LABELS.read_text(encoding='utf-8'))
        except Exception:
            pass
    return {'version': 1, 'images': []}


def save_labels(data):
    LABELS.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def is_rejected(path):
    return any(p.startswith('_rejected') for p in path.parts)


def collect_frames(target_dir=None):
    base = Path(target_dir) if target_dir else (DATASET / 'frames')
    if not base.is_absolute():
        base = ROOT / base
    if not base.is_dir():
        return []
    out = []
    for p in sorted(base.rglob('*.png')):
        if not is_rejected(p):
            out.append(p)
    return out


def propose_map(frame):
    """地图帧：用 map_stars 提星之魄。返回 (targets, feet)。"""
    from tasks.dust_vision import map_stars

    stars = map_stars(frame)
    targets = []
    for i, (cx, cy) in enumerate(stars, 1):
        targets.append(dict(
            id=i, kind='soul',
            bbox=[cx - STAR_HALF, cy - STAR_HALF, cx + STAR_HALF, cy + STAR_HALF],
            visible=True, proposal=True,
        ))
    return targets, None


def propose_world(frame):
    """大世界帧：用 ground_candidates 提微尘与脚底。"""
    from tasks.dust_vision import ground_candidates

    feet, cands = ground_candidates(frame)
    targets = []
    for i, (cx, cy) in enumerate(cands, 1):
        targets.append(dict(
            id=i, kind='dust',
            bbox=[cx - DUST_HALF, cy - DUST_HALF, cx + DUST_HALF, cy + DUST_HALF],
            visible=True, proposal=True,
        ))
    return targets, feet


def to_original(bbox, w, h):
    """960×540 内部坐标 -> 原图像素。"""
    sx, sy = w / 960.0, h / 540.0
    return [round(bbox[0] * sx), round(bbox[1] * sy),
            round(bbox[2] * sx), round(bbox[3] * sy)]


def draw_preview(frame, targets, feet, out_path, w, h):
    """画提案框，供人工快速审阅。"""
    import cv2

    vis = frame.copy()
    sx, sy = w / 960.0, h / 540.0

    for t in targets:
        b = to_original(t['bbox'], w, h)
        color = (0, 220, 0) if t['kind'] == 'soul' else (0, 165, 255)
        cv2.rectangle(vis, (b[0], b[1]), (b[2], b[3]), color, 2)
        cv2.putText(vis, f"{t['id']}:{t['kind']}", (b[0], max(12, b[1] - 4)),
                    cv2.FONT_HERSHEY_SIMPLEX, .45, color, 1)
    if feet:
        fx, fy = int(feet[0] * sx), int(feet[1] * sy)
        cv2.drawMarker(vis, (fx, fy), (0, 0, 255), cv2.MARKER_CROSS, 30, 2)
        cv2.putText(vis, 'feet?', (fx + 12, fy),
                    cv2.FONT_HERSHEY_SIMPLEX, .5, (0, 0, 255), 1)
    cv2.putText(vis, f'PROPOSAL  {len(targets)} targets',
                (10, 28), cv2.FONT_HERSHEY_SIMPLEX, .8, (255, 255, 255), 2)
    cv2.putText(vis, f'PROPOSAL  {len(targets)} targets',
                (10, 28), cv2.FONT_HERSHEY_SIMPLEX, .8, (0, 0, 0), 1)
    cv2.imwrite(str(out_path), vis)


def main():
    ap = argparse.ArgumentParser(description='生成预标注提案（非真值）')
    ap.add_argument('--dir', default=None, help='只处理该目录')
    ap.add_argument('--preview', action='store_true', help='输出带框预览图')
    ap.add_argument('--clear', action='store_true', help='清除所有提案后退出')
    ap.add_argument('--overwrite', action='store_true',
                    help='覆盖已有提案（默认跳过已有提案的帧）')
    args = ap.parse_args()

    labels = load_labels()

    if args.clear:
        n = 0
        for e in labels['images']:
            if any(t.get('proposal') for t in e.get('targets', [])):
                e['targets'] = [t for t in e.get('targets', []) if not t.get('proposal')]
                n += 1
        save_labels(labels)
        print(f'已清除 {n} 帧的提案')
        return 0

    frames = collect_frames(args.dir)
    if not frames:
        print('没有可处理的图片。')
        return 2

    import cv2

    by_file = {e['file']: e for e in labels['images']}
    if args.preview:
        PREVIEW.mkdir(parents=True, exist_ok=True)

    stats = dict(frames=0, with_targets=0, with_feet=0, targets=0, skipped=0)
    map_like = ('map_overview', 'star-map', 'valley')

    for p in frames:
        rel = str(p.relative_to(ROOT)).replace('\\', '/')
        entry = by_file.get(rel)
        if entry is None:
            print(f'  跳过（不在 labels.json）: {rel}')
            continue

        # 已人工标注的帧不动
        if entry.get('annotated_at'):
            stats['skipped'] += 1
            continue
        # 已有提案且没要求覆盖
        if any(t.get('proposal') for t in entry.get('targets', [])) and not args.overwrite:
            stats['skipped'] += 1
            continue

        img = cv2.imread(str(p))
        if img is None:
            print(f'  跳过（读不出）: {rel}')
            continue
        h, w = img.shape[:2]

        scene = entry.get('scene', '')
        if scene in map_like or 'map' in Path(rel).parent.name:
            targets, feet = propose_map(img)
        else:
            targets, feet = propose_world(img)

        # 提案坐标转回原图（labels 一律存原图坐标）
        for t in targets:
            t['bbox'] = to_original(t['bbox'], w, h)

        entry['targets'] = targets
        if feet:
            entry['player']['feet'] = [round(feet[0] * w / 960.0),
                                       round(feet[1] * h / 540.0)]
            entry['player']['proposal'] = True
        entry['proposal_source'] = 'tools/preannotate.py'
        # 关键：不写 annotated_at，提案不算已标注
        entry['annotated_at'] = None

        stats['frames'] += 1
        stats['targets'] += len(targets)
        if targets:
            stats['with_targets'] += 1
        if feet:
            stats['with_feet'] += 1

        if args.preview:
            draw_preview(img, targets, feet, PREVIEW / f'{p.stem}_proposal.png', w, h)

    save_labels(labels)

    print('=' * 60)
    print('预标注完成（提案，非真值）')
    print('=' * 60)
    print(f'  处理帧数      : {stats["frames"]}')
    print(f'  跳过（已标注/已有提案）: {stats["skipped"]}')
    print(f'  有目标提案的帧: {stats["with_targets"]}')
    print(f'  有脚底提案的帧: {stats["with_feet"]}')
    print(f'  目标提案总数  : {stats["targets"]}')
    if args.preview:
        print(f'  预览图        : {PREVIEW}')
    print()
    print('提案不计入「已标注」，也不会进入任何指标。')
    print('下一步：python tools/annotate.py --from-proposals')
    print('       逐帧审阅，接受/修改/删除后按 s 保存，才会写 annotated_at。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
