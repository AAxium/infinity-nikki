"""回放工具：在数据集上批量跑检测器，输出逐帧可视化与统计。

用途：
  1. 改检测器后快速看效果，不用开游戏。
  2. 把标注框与检测框叠在一张图上，人工核对。
  3. 生成失败案例清单，供补标注/调参。

用法：
    python tools/replay.py                        # 全部帧，输出到 logs/replay/
    python tools/replay.py --split test
    python tools/replay.py --only-failures        # 只导出 IoU 未命中的帧
    python tools/replay.py --dir dataset/frames/xxx
    python tools/replay.py --no-detector          # 只画标注
"""
import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DATASET = ROOT / 'dataset'
LABELS = DATASET / 'labels.json'
SPLITS = DATASET / 'splits.json'
OUT = ROOT / 'logs' / 'replay'

INTERNAL_W, INTERNAL_H = 960, 540
IOU_MATCH = 0.30

GT_COLOR = (0, 220, 0)        # 标注：绿
DET_COLOR = (0, 165, 255)     # 检测：橙
FEET_GT = (0, 0, 255)         # 脚底标注：红
FEET_DET = (255, 0, 255)      # 脚底检测：品红


def load_json(path, default):
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except Exception:
            pass
    return default


def to_internal(bbox, w, h):
    sx, sy = INTERNAL_W / w, INTERNAL_H / h
    return [bbox[0] * sx, bbox[1] * sy, bbox[2] * sx, bbox[3] * sy]


def iou(a, b):
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    aa = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    bb = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    u = aa + bb - inter
    return inter / u if u > 0 else 0.0


def run_legacy(path):
    """跑现有 ground_candidates。

    **注意**：它内部已把画面 resize 到 960×540，返回的 feet / 候选点
    已经是内部坐标系，不要再乘缩放因子。
    """
    import cv2
    from tasks.dust_vision import ground_candidates

    img = cv2.imread(str(path))
    if img is None:
        return None, [], None, '读不出图片'
    try:
        feet, cands = ground_candidates(img)
    except Exception as exc:
        return None, [], img, f'{type(exc).__name__}: {exc}'
    feet_i = (float(feet[0]), float(feet[1])) if feet else None
    boxes = [[float(cx) - 6, float(cy) - 6, float(cx) + 6, float(cy) + 6]
             for cx, cy in cands]
    return feet_i, boxes, img, None


def draw(img, entry, det_feet, det_boxes, note, motion=None, nav_decision=None):
    """把标注与检测叠到原图上，返回可视化图。"""
    import cv2

    vis = img.copy()
    h, w = vis.shape[:2]
    sx, sy = w / INTERNAL_W, h / INTERNAL_H

    def box_px(b):
        return (int(b[0] * sx), int(b[1] * sy), int(b[2] * sx), int(b[3] * sy))

    # 标注目标
    for t in entry.get('targets', []):
        if t.get('bbox'):
            x1, y1, x2, y2 = box_px(to_internal(t['bbox'], w, h))
            cv2.rectangle(vis, (x1, y1), (x2, y2), GT_COLOR, 2)
            cv2.putText(vis, f"GT:{t.get('kind')}", (x1 + 2, y1 - 4),
                        cv2.FONT_HERSHEY_SIMPLEX, .45, GT_COLOR, 1)
    # 标注干扰物
    for n in entry.get('negatives', []):
        if n.get('bbox'):
            x1, y1, x2, y2 = box_px(to_internal(n['bbox'], w, h))
            cv2.rectangle(vis, (x1, y1), (x2, y2), (128, 128, 128), 1)
            cv2.putText(vis, f"N:{n.get('kind')}", (x1 + 2, y1 - 4),
                        cv2.FONT_HERSHEY_SIMPLEX, .38, (128, 128, 128), 1)
    # 标注脚底
    gt_feet = (entry.get('player') or {}).get('feet')
    if gt_feet:
        fx, fy = int(gt_feet[0] * sx), int(gt_feet[1] * sy)
        cv2.drawMarker(vis, (fx, fy), FEET_GT, cv2.MARKER_CROSS, 30, 2)
        cv2.putText(vis, 'GT feet', (fx + 10, fy + 4),
                    cv2.FONT_HERSHEY_SIMPLEX, .45, FEET_GT, 1)
    # 检测框
    for b in det_boxes or []:
        x1, y1, x2, y2 = box_px(b)
        cv2.rectangle(vis, (x1, y1), (x2, y2), DET_COLOR, 1)
    # 检测脚底
    if det_feet:
        fx, fy = int(det_feet[0] * sx), int(det_feet[1] * sy)
        cv2.drawMarker(vis, (fx, fy), FEET_DET, cv2.MARKER_TILTED_CROSS, 26, 2)
        cv2.putText(vis, 'DET feet', (fx + 10, fy - 6),
                    cv2.FONT_HERSHEY_SIMPLEX, .45, FEET_DET, 1)

    # 误差文本
    lines = []
    if gt_feet and det_feet:
        gx, gy = gt_feet[0] * INTERNAL_W / w, gt_feet[1] * INTERNAL_H / h
        lines.append(f'feet err {math.dist((gx, gy), det_feet):.1f}px')
    gt_boxes = [to_internal(t['bbox'], w, h) for t in entry.get('targets', []) if t.get('bbox')]
    if gt_boxes and det_boxes is not None:
        hits = sum(1 for g in gt_boxes if any(iou(d, g) >= IOU_MATCH for d in det_boxes))
        lines.append(f'targets GT {len(gt_boxes)} / hit {hits} / det {len(det_boxes)}')
    if note:
        lines.append(note)
    if motion is not None:
        if motion.ok:
            dx, dy = motion.relative_displacement
            lines.append(
                f'cam rel_disp=({dx:+.1f},{dy:+.1f})px rot={motion.rotation_deg:+.1f}deg '
                f's=({motion.scale_x:.2f},{motion.scale_y:.2f}) inl={motion.num_inliers}'
            )
            cx = int(motion.reference_center[0] * sx)
            cy = int(motion.reference_center[1] * sy)
            ex = int((motion.reference_center[0] + dx) * sx)
            ey = int((motion.reference_center[1] + dy) * sy)
            cv2.arrowedLine(vis, (cx, cy), (ex, ey), (255, 255, 0), 2, tipLength=0.25)
        else:
            lines.append(f'cam DEGRADED: {motion.reason}')
    if nav_decision is not None:
        nn_txt = ('inf' if nav_decision.nearest_neighbor_dist is None
                  or math.isinf(nav_decision.nearest_neighbor_dist)
                  else f'{nav_decision.nearest_neighbor_dist:.1f}px')
        lines.append(
            f'nav {nav_decision.state.value} [{nav_decision.action}] '
            f'nn={nn_txt} ({nav_decision.reason})'
        )
        if nav_decision.locked_target is not None:
            lx = int(nav_decision.locked_target[0] * sx)
            ly = int(nav_decision.locked_target[1] * sy)
            cv2.circle(vis, (lx, ly), int(14 * sx), (255, 255, 0), 2)
            cv2.putText(vis, f'LOCK:{nav_decision.state.value}', (lx + 10, ly - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, .45, (255, 255, 0), 1)
    for i, line in enumerate(lines):
        cv2.putText(vis, line, (10, 24 + i * 22),
                    cv2.FONT_HERSHEY_SIMPLEX, .6, (255, 255, 255), 2)
        cv2.putText(vis, line, (10, 24 + i * 22),
                    cv2.FONT_HERSHEY_SIMPLEX, .6, (0, 0, 0), 1)
    return vis


def main():
    ap = argparse.ArgumentParser(description='数据集回放')
    ap.add_argument('--split', choices=('train', 'val', 'test'), default=None)
    ap.add_argument('--dir', default=None, help='只回放该目录下的图片')
    ap.add_argument('--only-failures', action='store_true', help='只导出未命中/脚底失败的帧')
    ap.add_argument('--no-detector', action='store_true', help='不跑检测器，只画标注')
    ap.add_argument('--out', default=None, help='输出目录（默认 logs/replay）')
    ap.add_argument('--limit', type=int, default=0, help='最多处理多少帧（0=全部）')
    ap.add_argument('--camera-motion', action='store_true',
                    help='在同批次相邻帧上叠加相机运动补偿相对位移箭头')
    ap.add_argument('--nav-state', action='store_true',
                    help='叠加 V3.2 单目标拾取隔离状态机与锁定目标可视化')
    args = ap.parse_args()

    labels = load_json(LABELS, {'version': 1, 'images': []})
    images = labels.get('images', [])
    if not images:
        print(f'没有标注数据：{LABELS}')
        return 2

    if args.dir:
        prefix = str(Path(args.dir)).replace('\\', '/').rstrip('/') + '/'
        images = [e for e in images if e['file'].startswith(prefix)]
    elif args.split:
        splits = load_json(SPLITS, {})
        allowed = set(splits.get(args.split, []))
        if not allowed:
            print(f'splits.json 里没有 {args.split}，先跑 tools/eval.py --write-splits')
            return 2
        images = [e for e in images if e['file'] in allowed]

    if args.limit:
        images = images[:args.limit]
    if not images:
        print('没有匹配的帧。')
        return 2

    out_dir = Path(args.out) if args.out else OUT
    out_dir.mkdir(parents=True, exist_ok=True)

    import cv2

    stats = dict(frames=0, feet_ok=0, feet_fail=0, gt_targets=0, hit=0, det_total=0,
                 failures=[])
    prev_by_group = {}
    tracker_by_group = {}
    for e in images:
        path = ROOT / e['file']
        if not path.is_file():
            print(f'跳过（不存在）: {e["file"]}')
            continue
        w, h = e['width'], e['height']

        if args.no_detector:
            img = cv2.imread(str(path))
            det_feet, det_boxes, note = None, None, None
        else:
            det_feet, det_boxes, img, note = run_legacy(path)
        if img is None:
            print(f'跳过（读不出）: {e["file"]}')
            continue

        motion = None
        gkey = (e.get('scene', 'unknown'), e.get('session_id') or '_nosession')
        if args.camera_motion or args.nav_state:
            from tasks.camera_motion import estimate_camera_motion
            prev_img = prev_by_group.get(gkey)
            if prev_img is not None:
                motion = estimate_camera_motion(prev_img, img, reference_center=det_feet or (480.0, 270.0))
            prev_by_group[gkey] = img

        nav_decision = None
        if args.nav_state and det_feet is not None and det_boxes is not None:
            from tasks.navigator import SingleTargetPickupTracker
            from tasks.dust_vision import estimate_player_feet
            tracker = tracker_by_group.setdefault(gkey, SingleTargetPickupTracker())
            centers = [((b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0) for b in det_boxes]
            _, avatar_bbox = estimate_player_feet(img)
            nav_decision = tracker.step(det_feet, centers, motion=motion, avatar_bbox=avatar_bbox)

        vis = draw(img, e, det_feet, det_boxes, note, motion=motion, nav_decision=nav_decision)

        gt_feet = (e.get('player') or {}).get('feet')
        gt_boxes = [to_internal(t['bbox'], w, h) for t in e.get('targets', []) if t.get('bbox')]
        stats['frames'] += 1
        stats['gt_targets'] += len(gt_boxes)
        stats['det_total'] += len(det_boxes or [])

        hit = 0
        if gt_boxes and det_boxes is not None:
            hit = sum(1 for g in gt_boxes if any(iou(d, g) >= IOU_MATCH for d in det_boxes))
            stats['hit'] += hit
        feet_err = None
        if gt_feet and det_feet:
            gx, gy = gt_feet[0] * INTERNAL_W / w, gt_feet[1] * INTERNAL_H / h
            feet_err = math.dist((gx, gy), det_feet)
            stats['feet_ok'] += 1
        elif gt_feet:
            stats['feet_fail'] += 1

        failed = (gt_boxes and hit < len(gt_boxes)) or (gt_feet and not det_feet)
        if failed:
            stats['failures'].append(dict(file=e['file'], hit=hit, gt=len(gt_boxes),
                                          feet_err=feet_err))

        if args.only_failures and not failed:
            continue

        name = Path(e['file']).stem + '_replay.png'
        cv2.imwrite(str(out_dir / name), vis)

    print(f'回放完成：{stats["frames"]} 帧 -> {out_dir}')
    print(f'  脚底可比对 {stats["feet_ok"]} 帧，失败 {stats["feet_fail"]} 帧')
    print(f'  目标 GT {stats["gt_targets"]} 个，命中 {stats["hit"]} 个，'
          f'检测共 {stats["det_total"]} 框')
    if stats['failures']:
        print(f'  失败帧 {len(stats["failures"])} 个：')
        for f in stats['failures'][:10]:
            print(f'    - {f["file"]}  hit {f["hit"]}/{f["gt"]}  '
                  f'feet_err={f["feet_err"] if f["feet_err"] is None else round(f["feet_err"], 1)}')
        report = out_dir / 'failures.json'
        report.write_text(json.dumps(stats['failures'], ensure_ascii=False, indent=2),
                          encoding='utf-8')
        print(f'  失败清单：{report}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
