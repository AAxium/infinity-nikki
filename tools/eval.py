"""数据集评估工具：脚底误差、检测 P/R、假阳性、重复检测、聚类效果、分场景/分类统计。

坐标约定：`dataset/labels.json` 里一律是**原图像素**；
本工具负责换算到 960×540 内部坐标（与 tasks/dust_vision.py 一致）。

用法：
    python tools/eval.py                    # 全量报告
    python tools/eval.py --split test       # 只跑测试集
    python tools/eval.py --check-leak       # 只检查划分泄漏
    python tools/eval.py --detector legacy  # 用现有 ground_candidates 当基线
    python tools/eval.py --json out.json    # 同时输出机器可读结果

默认不跑检测器，只统计**标注本身**的质量（样本量、分布、泄漏）。
加 --detector 才会跑真实检测并与标注比对。
"""
import argparse
import json
import math
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DATASET = ROOT / 'dataset'
LABELS = DATASET / 'labels.json'
SPLITS = DATASET / 'splits.json'

INTERNAL_W, INTERNAL_H = 960, 540
TARGET_KINDS = ('dust', 'crystal', 'soul')

# 判定「同一目标」的 IoU 阈值
IOU_MATCH = 0.30
# 两个检测框中心距离小于此值视为重复检测（960×540 系）
DUP_DIST = 12.0


# ---------------- 基础 ----------------

def load_json(path, default):
    if path.is_file():
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except Exception:
            pass
    return default


def to_internal(bbox, w, h):
    """原图 bbox -> 960×540 内部坐标 bbox。"""
    sx, sy = INTERNAL_W / w, INTERNAL_H / h
    x1, y1, x2, y2 = bbox
    return [x1 * sx, y1 * sy, x2 * sx, y2 * sy]


def to_internal_point(pt, w, h):
    return (pt[0] * INTERNAL_W / w, pt[1] * INTERNAL_H / h)


def bbox_center(b):
    return ((b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0)


def iou(a, b):
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def median(xs):
    if not xs:
        return None
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def percentile(xs, p):
    if not xs:
        return None
    s = sorted(xs)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return s[int(k)]
    return s[lo] * (hi - k) + s[hi] * (k - lo)


# ---------------- 划分 ----------------

def is_annotated(entry):
    """是否真的人工标注过。

    用 `annotated_at` 判定，不用「targets 为空」——空 targets 可能是
    合法的纯背景负样本帧，与「忘了标注」必须区分开。

    额外防护：`annotated_at` 存在但仍有 `proposal` 标记的条目，
    说明提案没审完就被保存了，按「未标注」处理，避免提案混进指标。
    """
    if not entry.get('annotated_at'):
        return False
    if any(t.get('proposal') for t in entry.get('targets', [])):
        return False
    if (entry.get('player') or {}).get('proposal'):
        return False
    return True


def default_splits(labels):
    """按 (scene, session) 分组分配，整组只落一个集合。

    - 按 scene 分层：避免同一场景的相邻帧跨集合。
    - 再按 session 细分：同一场景多次采集时，同批次的高度相似帧也要
      整体落一个集合，否则仍会泄漏。
    - 没有 session_id 的老数据，退化为只按 scene 分组。
    """
    groups = defaultdict(list)
    for e in labels.get('images', []):
        scene = e.get('scene', 'unknown')
        session = e.get('session_id') or '_nosession'
        groups[(scene, session)].append(e['file'])
    if not groups:
        return {'version': 2, 'strategy': 'by_scene_session',
                'train': [], 'val': [], 'test': []}

    target = {'train': 0.5, 'val': 0.2, 'test': 0.3}
    buckets = {'train': [], 'val': [], 'test': []}
    total = sum(len(v) for v in groups.values())

    # 大组先分，避免小组抢位后大组无处可放
    for key, files in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        files = sorted(files)

        def deficit(name):
            current = len(buckets[name]) / total if total else 0
            return target[name] - current

        pick = max(buckets, key=deficit)
        buckets[pick].extend(files)

    return {'version': 2, 'strategy': 'by_scene_session',
            'train': sorted(buckets['train']),
            'val': sorted(buckets['val']),
            'test': sorted(buckets['test'])}


def check_leak(labels, splits):
    """校验：同一 (scene, session) 不能跨集合；同一文件不能重复。"""
    problems = []
    scene_of = {e['file']: e.get('scene', 'unknown') for e in labels.get('images', [])}
    session_of = {e['file']: (e.get('session_id') or '_nosession')
                  for e in labels.get('images', [])}
    seen = {}
    for name in ('train', 'val', 'test'):
        for f in splits.get(name, []):
            if f in seen:
                problems.append(f'{f} 同时出现在 {seen[f]} 和 {name}')
            seen[f] = name

    # 同一 scene 跨集合
    scenes = defaultdict(set)
    for name in ('train', 'val', 'test'):
        for f in splits.get(name, []):
            scenes[scene_of.get(f, 'unknown')].add(name)
    for scene, names in scenes.items():
        if len(names) > 1:
            problems.append(f'场景 {scene} 跨越了多个集合: {sorted(names)}')

    # 同一 session 跨集合（更严格：同批次相似帧）
    sessions = defaultdict(set)
    for name in ('train', 'val', 'test'):
        for f in splits.get(name, []):
            sessions[(scene_of.get(f, 'unknown'), session_of.get(f, '_nosession'))].add(name)
    for key, names in sessions.items():
        if len(names) > 1:
            problems.append(f'批次 {key[0]}/{key[1]} 跨越了多个集合: {sorted(names)}')

    unknown = [f for f in seen if f not in scene_of]
    for f in unknown:
        problems.append(f'{f} 在划分里但不在标注里')
    return problems


# ---------------- 检测器适配 ----------------

def run_legacy_detector(path):
    """用现有 tasks/dust_vision.ground_candidates 当基线。

    **重要**：`ground_candidates` 内部第一行就把画面 resize 到 960×540，
    它返回的 feet 与候选点**已经是内部坐标系**，不要再乘缩放因子。
    （早先版本在这里又换算了一次，导致 1920 宽的图误差虚高到 300px。）

    返回 (feet 内部坐标|None, [bbox 内部坐标], 备注)。
    """
    import cv2
    from tasks.dust_vision import ground_candidates

    img = cv2.imread(str(path))
    if img is None:
        return None, [], '读不出图片'
    try:
        feet, cands = ground_candidates(img)
    except Exception as exc:
        return None, [], f'{type(exc).__name__}: {exc}'

    # 已经是 960×540 内部坐标，直接用
    feet_i = (float(feet[0]), float(feet[1])) if feet else None
    # 现有检测只给中心点，没有 bbox。造一个固定尺寸的框用于 IoU 比对，
    # 尺寸取现有过滤器的上界中值（宽高各 ~12），避免虚高或虚低。
    boxes = []
    for cx, cy in cands:
        boxes.append([float(cx) - 6, float(cy) - 6, float(cx) + 6, float(cy) + 6])
    return feet_i, boxes, 'legacy ground_candidates'


def run_v31_detector(path):
    """用 V3.1 tasks/dust_vision.detect_ground_targets（带真实聚类框与优化脚底）。

    返回 (feet 内部坐标|None, [bbox 内部坐标], 备注)。
    """
    import cv2
    from tasks.dust_vision import detect_ground_targets

    img = cv2.imread(str(path))
    if img is None:
        return None, [], '读不出图片'
    try:
        feet, dets = detect_ground_targets(img)
    except Exception as exc:
        return None, [], f'{type(exc).__name__}: {exc}'

    feet_i = (float(feet[0]), float(feet[1])) if feet else None
    boxes = [list(map(float, d['bbox'])) for d in dets]
    return feet_i, boxes, 'v31 detect_ground_targets'


def evaluate_camera_motion_pairs(labels, splits, split_name=None):
    """在同 (scene, session_id) 相邻帧上离线评估相机运动补偿（仅输出相对位移统计）。"""
    import cv2
    from tasks.camera_motion import estimate_camera_motion

    images = labels.get('images', [])
    if split_name and split_name in splits:
        allowed = set(splits[split_name])
        images = [e for e in images if e['file'] in allowed]

    groups = defaultdict(list)
    for e in images:
        key = (e.get('scene', 'unknown'), e.get('session_id') or '_nosession')
        groups[key].append(e)

    stats = dict(
        pairs=0,
        ok=0,
        degraded=0,
        degraded_reasons=defaultdict(int),
        disp_norms=[],
        inlier_ratios=[],
        coordinate_mode='relative_displacement',
    )
    for key in sorted(groups):
        entries = sorted(groups[key], key=lambda item: item['file'])
        for prev_e, curr_e in zip(entries, entries[1:]):
            p1, p2 = ROOT / prev_e['file'], ROOT / curr_e['file']
            if not (p1.is_file() and p2.is_file()):
                continue
            img1, img2 = cv2.imread(str(p1)), cv2.imread(str(p2))
            if img1 is None or img2 is None:
                continue
            res = estimate_camera_motion(img1, img2)
            stats['pairs'] += 1
            if res.ok:
                stats['ok'] += 1
                stats['disp_norms'].append(math.hypot(*res.relative_displacement))
                stats['inlier_ratios'].append(res.inlier_ratio)
            else:
                stats['degraded'] += 1
                stats['degraded_reasons'][res.reason] += 1
    stats['disp_median'] = median(stats['disp_norms'])
    stats['inlier_ratio_median'] = median(stats['inlier_ratios'])
    return stats


def cluster_boxes(boxes, radius=DUP_DIST):
    """把中心距离 < radius 的框合并成一个（取坐标均值）。用于测「聚类合并效果」。"""
    if not boxes:
        return []
    centers = [bbox_center(b) for b in boxes]
    parent = list(range(len(boxes)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            if math.dist(centers[i], centers[j]) < radius:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[rj] = ri
    groups = defaultdict(list)
    for i in range(len(boxes)):
        groups[find(i)].append(i)
    merged = []
    for idxs in groups.values():
        xs1 = sum(boxes[i][0] for i in idxs) / len(idxs)
        ys1 = sum(boxes[i][1] for i in idxs) / len(idxs)
        xs2 = sum(boxes[i][2] for i in idxs) / len(idxs)
        ys2 = sum(boxes[i][3] for i in idxs) / len(idxs)
        merged.append([xs1, ys1, xs2, ys2])
    return merged


# ---------------- 主评估 ----------------

def evaluate(labels, splits, split_name=None, detector=None):
    images = labels.get('images', [])
    if split_name and split_name in splits:
        allowed = set(splits[split_name])
        images = [e for e in images if e['file'] in allowed]

    report = {
        'images_total': len(images),
        'split': split_name or 'all',
        # 三种统计单位分开记，禁止混用
        'units': {
            'frames_total': 0,        # 图片帧数
            'frames_annotated': 0,    # 已人工标注的帧
            'frames_unannotated': 0,  # 未标注帧（不可计入任何样本统计）
            'pos_instances': 0,       # 正样本目标实例数
            'neg_instances': 0,       # 负样本干扰实例数
            'pos_boxes': 0,           # 正样本标注框数
            'neg_boxes': 0,           # 负样本标注框数
        },
        'counts': defaultdict(int),
        'by_scene': defaultdict(lambda: defaultdict(int)),
        'by_kind': defaultdict(lambda: defaultdict(int)),
        'feet_errors': [],
        'feet_missing': 0,
        'detection': None,
    }

    units = report['units']

    for e in images:
        w, h = e.get('width'), e.get('height')
        if not w or not h:
            continue
        scene = e.get('scene', 'unknown')
        annotated = is_annotated(e)

        units['frames_total'] += 1
        if annotated:
            units['frames_annotated'] += 1
        else:
            units['frames_unannotated'] += 1

        report['by_scene'][scene]['images'] += 1
        if annotated:
            report['by_scene'][scene]['annotated'] += 1

        # 未标注帧的目标不计入实例统计，否则会把「没标」算成「没有目标」
        if annotated:
            for t in e.get('targets', []):
                if t.get('bbox'):
                    units['pos_boxes'] += 1
                units['pos_instances'] += 1
                report['counts']['targets'] += 1
                report['by_kind'][t.get('kind', '?')]['targets'] += 1
                report['by_scene'][scene]['targets'] += 1
            for n in e.get('negatives', []):
                if n.get('bbox'):
                    units['neg_boxes'] += 1
                units['neg_instances'] += 1
                report['counts']['negatives'] += 1
                report['by_kind'][n.get('kind', '?')]['negatives'] += 1
                report['by_scene'][scene]['negatives'] += 1
            if len(e.get('targets', [])) >= 3:
                report['counts']['multi_target_frames'] += 1

        p = e.get('player') or {}
        # 提案脚底不算已标注：只有人工确认过（无 proposal 标记）才计入
        if p.get('feet') and not p.get('proposal') and annotated:
            report['counts']['feet_labeled'] += 1
        else:
            report['feet_missing'] += 1

    # 实例数 vs 框数不一致 = 漏标或错标
    units['pos_missing_box'] = units['pos_instances'] - units['pos_boxes']
    units['neg_missing_box'] = units['neg_instances'] - units['neg_boxes']

    if detector:
        from tasks.dust_vision import _legacy_color_feet
        import cv2
        det_fn = run_v31_detector if detector == 'v31' else run_legacy_detector
        det = dict(tp=0, fp=0, fn=0, dup_raw=0, dup_merged=0,
                   frames=0, feet_err=[], legacy_color_feet_err=[],
                   outfit_feet_err=[], legacy_outfit_feet_err=[],
                   feet_fail=0, notes=[],
                   detector_name=detector,
                   by_scene=defaultdict(lambda: dict(tp=0, fp=0, fn=0, frames=0, feet_err=[])),
                   by_outfit=defaultdict(lambda: dict(frames=0, feet_err=[], legacy_feet_err=[])),
                   by_kind=defaultdict(lambda: dict(tp=0, fn=0)))
        # 检测器只在**已标注**帧上评估，未标注帧没有真值可比
        for e in images:
            if not is_annotated(e):
                continue
            path = ROOT / e['file']
            if not path.is_file():
                continue
            w, h = e['width'], e['height']
            scene = e.get('scene', 'unknown')
            gt_items = [(to_internal(t['bbox'], w, h), t.get('kind', '?'))
                        for t in e.get('targets', []) if t.get('bbox')]
            gt_boxes = [item[0] for item in gt_items]
            feet_i, det_boxes, note = det_fn(path)
            det['frames'] += 1
            det['by_scene'][scene]['frames'] += 1
            if '读不出' in note or 'Error' in note or (':' in note and 'legacy' not in note and 'v31' not in note):
                det['notes'].append(f'{e["file"]}: {note}')

            # 脚底误差（同时对比旧版单一青绿色度定位器在换装样本上的表现）
            gt_feet = (e.get('player') or {}).get('feet')
            outfit_tag = e.get('outfit')
            if gt_feet and feet_i:
                gx, gy = to_internal_point(gt_feet, w, h)
                err = math.dist((gx, gy), feet_i)
                det['feet_err'].append(err)
                det['by_scene'][scene]['feet_err'].append(err)
                raw_img = cv2.imread(str(path))
                leg_feet, _ = _legacy_color_feet(raw_img) if raw_img is not None else (None, None)
                leg_err = math.dist((gx, gy), leg_feet) if leg_feet else None
                if leg_err is not None:
                    det['legacy_color_feet_err'].append(leg_err)
                if outfit_tag:
                    det['by_outfit'][outfit_tag]['frames'] += 1
                    det['by_outfit'][outfit_tag]['feet_err'].append(err)
                    if leg_err is not None:
                        det['by_outfit'][outfit_tag]['legacy_feet_err'].append(leg_err)
                if e.get('source') == 'v341_real_outfit_capture' or (outfit_tag and outfit_tag != 'teal_gown'):
                    det['outfit_feet_err'].append(err)
                    if leg_err is not None:
                        det['legacy_outfit_feet_err'].append(leg_err)
            elif gt_feet and not feet_i:
                det['feet_fail'] += 1

            # 重复检测：原始框里有多少对中心距 < DUP_DIST
            raw_centers = [bbox_center(b) for b in det_boxes]
            for i in range(len(raw_centers)):
                for j in range(i + 1, len(raw_centers)):
                    if math.dist(raw_centers[i], raw_centers[j]) < DUP_DIST:
                        det['dup_raw'] += 1
            merged = cluster_boxes(det_boxes)
            m_centers = [bbox_center(b) for b in merged]
            for i in range(len(m_centers)):
                for j in range(i + 1, len(m_centers)):
                    if math.dist(m_centers[i], m_centers[j]) < DUP_DIST:
                        det['dup_merged'] += 1

            # 匹配（用合并后的框，避免重复检测直接压垮 precision）
            matched_gt = set()
            for b in merged:
                best, best_iou = -1, 0.0
                for gi, g in enumerate(gt_boxes):
                    if gi in matched_gt:
                        continue
                    v = iou(b, g)
                    if v > best_iou:
                        best_iou, best = v, gi
                if best >= 0 and best_iou >= IOU_MATCH:
                    det['tp'] += 1
                    det['by_scene'][scene]['tp'] += 1
                    det['by_kind'][gt_items[best][1]]['tp'] += 1
                    matched_gt.add(best)
                else:
                    det['fp'] += 1
                    det['by_scene'][scene]['fp'] += 1
            for gi, (_, kind) in enumerate(gt_items):
                if gi not in matched_gt:
                    det['by_kind'][kind]['fn'] += 1
            fn_count = len(gt_boxes) - len(matched_gt)
            det['fn'] += fn_count
            det['by_scene'][scene]['fn'] += fn_count

        det['feet_median'] = median(det['feet_err'])
        det['feet_p95'] = percentile(det['feet_err'], 95)
        det['legacy_feet_median'] = median(det['legacy_color_feet_err'])
        det['legacy_feet_p95'] = percentile(det['legacy_color_feet_err'], 95)
        det['outfit_feet_median'] = median(det['outfit_feet_err'])
        det['outfit_feet_p95'] = percentile(det['outfit_feet_err'], 95)
        det['legacy_outfit_feet_median'] = median(det['legacy_outfit_feet_err'])
        det['legacy_outfit_feet_p95'] = percentile(det['legacy_outfit_feet_err'], 95)
        precision = det['tp'] / (det['tp'] + det['fp']) if (det['tp'] + det['fp']) else None
        recall = det['tp'] / (det['tp'] + det['fn']) if (det['tp'] + det['fn']) else None
        det['precision'] = precision
        det['recall'] = recall
        det['f1'] = (2 * precision * recall / (precision + recall)
                     if precision and recall else None)
        det['fpr'] = (det['fp'] / (det['fp'] + det['tp'])
                      if (det['fp'] + det['tp']) else None)
        det['dup_rate_raw'] = det['dup_raw'] / det['frames'] if det['frames'] else None
        det['dup_rate_merged'] = det['dup_merged'] / det['frames'] if det['frames'] else None
        report['detection'] = det

    return report


def fmt(v, digits=3):
    if v is None:
        return '—'
    if isinstance(v, float):
        return f'{v:.{digits}f}'
    return str(v)


def print_report(report, splits):
    print('=' * 72)
    print(f'数据集评估报告  (split={report["split"]})')
    print('=' * 72)
    u = report['units']
    print('【单位：图片帧数 frames】')
    print(f'  总帧数        : {u["frames_total"]}')
    print(f'  已人工标注    : {u["frames_annotated"]}')
    print(f'  未标注        : {u["frames_unannotated"]}'
          + ('   ← 未标注帧不计入样本统计' if u["frames_unannotated"] else ''))
    print()
    print('【单位：目标实例数 instances】')
    print(f'  正样本(目标)  : {u["pos_instances"]}')
    print(f'  负样本(干扰)  : {u["neg_instances"]}')
    print()
    print('【单位：标注框数 boxes】')
    print(f'  正样本框      : {u["pos_boxes"]}')
    print(f'  负样本框      : {u["neg_boxes"]}')
    if u['pos_missing_box'] or u['neg_missing_box']:
        print(f'  ⚠ 实例与框不一致：正 {u["pos_missing_box"]:+d}  负 {u["neg_missing_box"]:+d}'
              f'  （漏标或错标）')
    print()

    c = report['counts']
    annotated = u['frames_annotated']
    cover = (c.get('feet_labeled', 0) / annotated * 100) if annotated else 0.0
    print(f'脚底标注覆盖    : {c.get("feet_labeled", 0)}/{annotated} = {cover:.0f}%'
          f'  (门槛 90%)')
    print(f'多目标帧(≥3)    : {c.get("multi_target_frames", 0)} frames  (门槛 20)')
    print(f'场景种类        : {len(report["by_scene"])} 种  (门槛 8)')
    print()

    print('-' * 72)
    print('按场景（frames / annotated / 目标 instances / 干扰 instances）')
    print('-' * 72)
    print(f'  {"场景":<16}{"帧":>6}{"已标":>6}{"目标":>8}{"干扰":>8}')
    for scene in sorted(report['by_scene']):
        d = report['by_scene'][scene]
        print(f'  {scene:<16}{d.get("images", 0):>6}{d.get("annotated", 0):>6}'
              f'{d.get("targets", 0):>8}{d.get("negatives", 0):>8}')
    print()

    print('-' * 72)
    print('按类别（instances）')
    print('-' * 72)
    if report['by_kind']:
        for kind in sorted(report['by_kind']):
            d = report['by_kind'][kind]
            print(f'  {kind:<16} 目标 {d.get("targets", 0):>4}   干扰 {d.get("negatives", 0):>4}')
    else:
        print('  （还没有任何标注）')
    print()

    print('-' * 72)
    print('划分（按 scene+session 整体分配）')
    print('-' * 72)
    for name in ('train', 'val', 'test'):
        print(f'  {name:<6} {len(splits.get(name, [])):>5} frames')

    det = report.get('detection')
    if det:
        det_label = det.get('detector_name', 'legacy')
        print()
        print('-' * 72)
        print(f'检测器评估（{det_label}）')
        print('-' * 72)
        print(f'  评估帧数      : {det["frames"]}')
        print(f'  TP/FP/FN      : {det["tp"]}/{det["fp"]}/{det["fn"]}')
        print(f'  Precision     : {fmt(det["precision"])}')
        print(f'  Recall        : {fmt(det["recall"])}')
        print(f'  F1            : {fmt(det["f1"])}')
        print(f'  假阳性率      : {fmt(det["fpr"])}')
        print(f'  脚底中位误差  : {fmt(det["feet_median"], 1)} px'
              f'  (旧色度基线: {fmt(det.get("legacy_feet_median"), 1)} px)')
        print(f'  脚底 P95 误差 : {fmt(det["feet_p95"], 1)} px'
              f'  (旧色度基线: {fmt(det.get("legacy_feet_p95"), 1)} px)')
        if det.get('outfit_feet_err'):
            print(f'  换装集脚底中位: {fmt(det.get("outfit_feet_median"), 1)} px'
                  f'  (旧色度基线: {fmt(det.get("legacy_outfit_feet_median"), 1)} px)')
            print(f'  换装集脚底P95 : {fmt(det.get("outfit_feet_p95"), 1)} px'
                  f'  (旧色度基线: {fmt(det.get("legacy_outfit_feet_p95"), 1)} px)')
        print(f'  脚底失败帧    : {det["feet_fail"]}')
        print(f'  重复检测(原始): {det["dup_raw"]} 对, 每帧 {fmt(det["dup_rate_raw"], 2)}')
        print(f'  重复检测(合并): {det["dup_merged"]} 对, 每帧 {fmt(det["dup_rate_merged"], 2)}')
        if det.get('by_outfit'):
            print('  分服装脚底误差 (V3.4.1 去色度 vs 旧色度模板):')
            for of_name in sorted(det['by_outfit']):
                o = det['by_outfit'][of_name]
                print(f'    - {of_name:<20} frames={o["frames"]:>2}'
                      f'  new_med={fmt(median(o["feet_err"]), 1):>5}px'
                      f'  old_med={fmt(median(o["legacy_feet_err"]), 1):>5}px')
        if det.get('by_scene'):
            print('  分场景检测:')
            for sc in sorted(det['by_scene']):
                s = det['by_scene'][sc]
                print(f'    - {sc:<16} frames={s["frames"]} TP/FP/FN={s["tp"]}/{s["fp"]}/{s["fn"]}'
                      f' feet_med={fmt(median(s["feet_err"]), 1)}px')
        if det.get('by_kind'):
            print('  分类别召回:')
            for kd in sorted(det['by_kind']):
                k = det['by_kind'][kd]
                rec = k['tp'] / (k['tp'] + k['fn']) if (k['tp'] + k['fn']) else None
                print(f'    - {kd:<16} TP={k["tp"]} FN={k["fn"]} Recall={fmt(rec)}')
        if det['notes']:
            print('  备注:')
            for n in det['notes'][:10]:
                print(f'    - {n}')

    cm = report.get('camera_motion')
    if cm:
        print()
        print('-' * 72)
        print('相机运动补偿评估（仅相对位移，非世界绝对坐标）')
        print('-' * 72)
        print(f'  坐标口径      : {cm["coordinate_mode"]}')
        print(f'  相邻帧对数    : {cm["pairs"]}')
        print(f'  成功 / 降级   : {cm["ok"]} / {cm["degraded"]}')
        print(f'  中位相对位移  : {fmt(cm["disp_median"], 2)} px')
        print(f'  中位内点率    : {fmt(cm["inlier_ratio_median"], 3)}')
        if cm['degraded_reasons']:
            print(f'  降级原因      : {dict(cm["degraded_reasons"])}')


def check_gate(report, splits):
    """V3.1 硬门禁。返回 (是否通过, [(项目, 实际, 门槛, 通过)])。"""
    u = report['units']
    c = report['counts']
    annotated = u['frames_annotated']

    def ratio(num, den):
        return (num / den) if den else 0.0

    gates = [
        ('正样本 instances', u['pos_instances'], '≥170',
         u['pos_instances'] >= 170),
        ('负样本 instances', u['neg_instances'], '≥330',
         u['neg_instances'] >= 330),
        ('脚底标注覆盖', f'{ratio(c.get("feet_labeled", 0), annotated) * 100:.0f}%',
         '≥90%', ratio(c.get('feet_labeled', 0), annotated) >= 0.90),
        ('已标注帧数', annotated, '≥1',
         annotated >= 1),
        ('划分三集非空',
         f'{len(splits.get("train", []))}/{len(splits.get("val", []))}/{len(splits.get("test", []))}',
         '均≥1',
         all(len(splits.get(k, [])) >= 1 for k in ('train', 'val', 'test'))),
    ]
    det = report.get('detection')
    if det and det.get('feet_median') is not None:
        gates.append((
            '脚底中位误差(全集)',
            f'{det["feet_median"]:.1f}px',
            '≤12.0px',
            det['feet_median'] <= 12.0,
        ))
        gates.append((
            '脚底P95误差(全集)',
            f'{det["feet_p95"]:.1f}px',
            '≤26.0px',
            det['feet_p95'] <= 26.0,
        ))
        if det.get('outfit_feet_median') is not None:
            gates.append((
                '换装样本脚底中位',
                f'{det["outfit_feet_median"]:.1f}px',
                '≤10.0px',
                det['outfit_feet_median'] <= 10.0,
            ))
    return all(g[3] for g in gates), gates


def print_gate(report, splits):
    ok, gates = check_gate(report, splits)
    print()
    print('=' * 72)
    print(f'V3.1 硬门禁：{"通过" if ok else "不通过"}')
    print('=' * 72)
    for name, actual, need, passed in gates:
        print(f'  [{"PASS" if passed else "FAIL"}] {name:<18} 实际 {actual}  门槛 {need}')
    print('=' * 72)
    return ok


def main():
    ap = argparse.ArgumentParser(description='V3 数据集评估')
    ap.add_argument('--split', choices=('train', 'val', 'test'), default=None)
    ap.add_argument('--check-leak', action='store_true', help='只检查划分泄漏')
    ap.add_argument('--detector', choices=('none', 'legacy', 'v31'), default='none',
                    help='legacy = ground_candidates; v31 = detect_ground_targets')
    ap.add_argument('--camera-motion', action='store_true',
                    help='在同批次相邻帧上统计相机运动补偿（仅相对位移）')
    ap.add_argument('--json', default=None, help='把结果写成 JSON')
    ap.add_argument('--gate', action='store_true',
                    help='只检查 V3.1 硬门禁，通过返回 0，不通过返回 1')
    ap.add_argument('--write-splits', action='store_true',
                    help='按 scene+session 重新生成 splits.json')
    args = ap.parse_args()

    labels = load_json(LABELS, {'version': 1, 'images': []})
    if not labels.get('images'):
        print(f'没有标注数据：{LABELS}')
        print('先用 tools/capture_dataset.py 采集，再用 tools/annotate.py 标注。')
        return 2

    splits = load_json(SPLITS, {})
    if args.write_splits or not splits:
        splits = default_splits(labels)
        SPLITS.write_text(json.dumps(splits, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'已写入划分：{SPLITS}')

    problems = check_leak(labels, splits)
    if problems:
        print(f'划分泄漏/不一致：{len(problems)} 处')
        for p in problems[:20]:
            print('  -', p)
        if args.check_leak:
            return 1
    elif args.check_leak:
        print('划分无泄漏。')
        return 0

    report = evaluate(labels, splits, args.split,
                      detector=None if args.detector == 'none' else args.detector)
    if args.camera_motion:
        report['camera_motion'] = evaluate_camera_motion_pairs(labels, splits, args.split)

    if args.gate:
        ok = print_gate(report, splits)
        return 0 if ok else 1

    print_report(report, splits)
    print_gate(report, splits)

    if args.json:
        out = Path(args.json)
        serializable = json.loads(json.dumps(report, default=str))
        out.write_text(json.dumps(serializable, ensure_ascii=False, indent=2), encoding='utf-8')
        print(f'\nJSON 已写入 {out}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
