"""Visible ground shards and temporary bell markers, normalized to the game HUD.

All internal coordinates are strictly aligned to the 960x540 convention.
"""
import math

import cv2
import numpy as np

INTERNAL_W, INTERNAL_H = 960, 540
DEFAULT_FEET = (480, 374)
CLUSTER_RADIUS = 16.0


def _hud_exclusion_mask(shape=(INTERNAL_H, INTERNAL_W)):
    """Return a uint8 mask (255 = valid playfield, 0 = HUD/border/sky)."""
    h, w = shape[:2]
    mask = np.full((h, w), 255, dtype=np.uint8)
    # Exclude top HUD bar + high-altitude sky/far-horizon unreachable targets (y < 130)
    mask[:130, :] = 0
    mask[455:, :] = 0
    mask[:209, :203] = 0
    mask[340:, :125] = 0
    mask[:, 903:] = 0
    mask[336:, 824:] = 0
    return mask


def estimate_player_feet(image, hsv=None):
    """Estimate character feet in 960x540 coordinates and avatar bounding box.

    Uses the upper-torso horizontal centroid (robust against a swinging dress
    train) and optionally extends downward through partial grass occlusion to
    reduce pitch/occlusion feet error. Falls back safely to DEFAULT_FEET.

    Returns:
        (feet_xy, avatar_bbox_xywh_or_None)
    """
    if image.shape[1] != INTERNAL_W or image.shape[0] != INTERNAL_H:
        image = cv2.resize(image, (INTERNAL_W, INTERNAL_H), interpolation=cv2.INTER_AREA)
        hsv = None
    if hsv is None:
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)

    roi_x0, roi_y0 = 370, 150
    roi_x1, roi_y1 = 590, 455
    centre_roi = hsv[roi_y0:roi_y1, roi_x0:roi_x1]
    outfit = cv2.inRange(centre_roi, (70, 30, 45), (105, 220, 255))
    outfit = cv2.morphologyEx(outfit, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
    num_labels, labels, components, _ = cv2.connectedComponentsWithStats(outfit)

    if num_labels <= 1:
        return DEFAULT_FEET, None

    best_idx = None
    best_size = 0
    for idx in range(1, num_labels):
        x, y, w, h, size = components[idx]
        abs_x = roi_x0 + int(x)
        if 900 < size < 24000 and w > 28 and h > 35 and abs_x < 525 and abs_x + w > 435:
            if size > best_size:
                best_size = int(size)
                best_idx = idx

    if best_idx is None:
        return DEFAULT_FEET, None

    x, y, w, h, _ = [int(v) for v in components[best_idx]]
    abs_x = roi_x0 + x
    abs_y = roi_y0 + y

    # Upper-torso (top 40%) horizontal median avoids bias from a flowing dress train.
    comp_mask = labels[y:y + h, x:x + w] == best_idx
    torso_h = max(12, int(h * 0.40))
    torso_xs = np.where(comp_mask[:torso_h, :])[1]
    if torso_xs.size > 0:
        raw_fx = abs_x + float(np.median(torso_xs))
    else:
        raw_fx = abs_x + w * 0.5
    feet_x = int(round(max(435.0, min(525.0, raw_fx))))

    # Check pale/silver-teal lower-skirt continuation directly below the torso
    # when grass partially occludes the bottom of the outfit.
    effective_bottom = abs_y + h
    if h >= 120 and effective_bottom < 410:
        strip_x0 = max(0, feet_x - 24)
        strip_x1 = min(INTERNAL_W, feet_x + 25)
        strip_y0 = effective_bottom
        strip_y1 = min(445, effective_bottom + 65)
        if strip_y1 > strip_y0 and strip_x1 > strip_x0:
            strip = hsv[strip_y0:strip_y1, strip_x0:strip_x1]
            pale_skirt = cv2.inRange(strip, (70, 15, 110), (130, 95, 255))
            row_density = np.mean(pale_skirt > 0, axis=1)
            extra = 0
            for d in row_density:
                if d >= 0.18:
                    extra += 1
                else:
                    break
            effective_bottom += extra

    effective_h = effective_bottom - abs_y
    feet_y = int(round(abs_y + effective_h * 0.87))
    feet_y = max(250, min(445, feet_y))
    return (feet_x, feet_y), (abs_x, abs_y, w, h)


def cluster_detections(detections, radius=CLUSTER_RADIUS):
    """Merge nearby raw facet detections into single target clusters.

    Uses single-linkage union-find with score-weighted centroids so multi-facet
    shards/crystals collapse into one stable detection without merging distinct
    nearby targets.
    """
    if not detections:
        return []
    n = len(detections)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        ci = detections[i]['center']
        for j in range(i + 1, n):
            if math.dist(ci, detections[j]['center']) <= radius:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[rj] = ri

    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(detections[i])

    merged = []
    for members in groups.values():
        weights = [max(1.0, float(m.get('score', 1.0))) for m in members]
        total_w = sum(weights)
        cx = sum(m['center'][0] * w for m, w in zip(members, weights)) / total_w
        cy = sum(m['center'][1] * w for m, w in zip(members, weights)) / total_w
        x1 = min(m['bbox'][0] for m in members)
        y1 = min(m['bbox'][1] for m in members)
        x2 = max(m['bbox'][2] for m in members)
        y2 = max(m['bbox'][3] for m in members)
        # Ensure a minimum 12x12 box centered on the merged centroid for small shards
        cx_i, cy_i = int(round(cx)), int(round(cy))
        bx1 = min(float(x1), cx - 6.0)
        by1 = min(float(y1), cy - 6.0)
        bx2 = max(float(x2), cx + 6.0)
        by2 = max(float(y2), cy + 6.0)
        merged.append({
            'center': (cx_i, cy_i),
            'bbox': [bx1, by1, bx2, by2],
            'score': sum(float(m.get('score', 1.0)) for m in members),
            'area': sum(int(m.get('area', 0)) for m in members),
            'members': len(members),
        })
    return merged


def detect_ground_targets(frame, cluster_radius=CLUSTER_RADIUS):
    """Detect ground shards/crystals with anti-distractor filtering & clustering.

    Returns:
        (feet_xy, detections) in 960x540 internal coordinates, sorted by
        weighted distance from feet. Each detection is a dict with keys:
        'center', 'bbox', 'score', 'area', 'members'.
    """
    image = cv2.resize(frame, (INTERNAL_W, INTERNAL_H), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)

    # V3.3.1: 双分支兼容暗夜微尘与白天强光沙滩微尘，同时保持对花朵/紫岩/地图 0 误检
    shine = cv2.inRange(hsv, (122, 24, 175), (160, 195, 255))
    core_strict = cv2.inRange(hsv, (122, 155, 48), (148, 255, 185))
    core_day = cv2.inRange(hsv, (132, 95, 120), (156, 180, 215))
    core_any = core_strict | core_day
    # A faceted shard has bright lavender edges beside compact purple facets.
    shine &= cv2.dilate(core_any, np.ones((7, 7), np.uint8))
    shine &= _hud_exclusion_mask((INTERNAL_H, INTERNAL_W))

    feet, avatar_bbox = estimate_player_feet(image, hsv)
    if avatar_bbox is not None:
        ax, ay, aw, ah = avatar_bbox
        y0 = max(0, ay - 6)
        y1 = min(INTERNAL_H, ay + ah + 7)
        x0 = max(0, ax - 7)
        x1 = min(INTERNAL_W, ax + aw + 7)
        shine[y0:y1, x0:x1] = 0
    else:
        # 紧凑角色躯干回退遮罩（避免宽大遮罩把角色正前方近身微尘/结晶抹掉）
        shine[215:390, 452:508] = 0

    _, _, stats, _ = cv2.connectedComponentsWithStats(
        cv2.dilate(shine, np.ones((3, 3), np.uint8))
    )

    raw_detections = []
    for x, y, w, h, area in stats[1:]:
        if not (9 <= area <= 480 and 3 <= w <= 38 and 3 <= h <= 34):
            continue
        px, py = int(x + w // 2), int(y + h // 2)
        if px < 15 or px > 899 or py < 130 or py > 453:
            continue

        ry0, ry1 = max(0, py - 8), min(INTERNAL_H, py + 9)
        rx0, rx1 = max(0, px - 8), min(INTERNAL_W, px + 9)
        region = hsv[ry0:ry1, rx0:rx1]
        if region.size == 0:
            continue

        c_strict = cv2.countNonZero(core_strict[ry0:ry1, rx0:rx1])
        c_day = cv2.countNonZero(core_day[ry0:ry1, rx0:rx1])
        if c_strict < 3 and c_day < 25:
            continue

        # 2. Sharp local luminance contrast (allow lower vspan >= 65 on bright neutral daytime sand)
        reg_v = region[:, :, 2]
        peak_v = int(reg_v.max())
        vspan = peak_v - int(reg_v.min())
        if vspan < 65:
            continue

        # 3. Outer-annulus context analysis (29x29 minus inner 13x13)
        sy0, sy1 = max(0, py - 14), min(INTERNAL_H, py + 15)
        sx0, sx1 = max(0, px - 14), min(INTERNAL_W, px + 15)
        surround = hsv[sy0:sy1, sx0:sx1]
        sh, sw = surround.shape[:2]
        ring_mask = np.ones((sh, sw), dtype=bool)
        iy0, iy1 = max(0, (py - 6) - sy0), min(sh, (py + 7) - sy0)
        ix0, ix1 = max(0, (px - 6) - sx0), min(sw, (px + 7) - sx0)
        ring_mask[iy0:iy1, ix0:ix1] = False

        if np.any(ring_mask):
            ring_h = surround[:, :, 0][ring_mask]
            ring_s = surround[:, :, 1][ring_mask]
            ring_v = surround[:, :, 2][ring_mask]
            ring_median_v = float(np.median(ring_v))
            ring_bright_ratio = float(np.mean(ring_v >= 215))
            ring_purple_ratio = float(
                np.mean((ring_h >= 122) & (ring_h <= 152) & (ring_s >= 86))
            )
            ring_blue_ratio = float(
                np.mean((ring_h >= 104) & (ring_h <= 123) & (ring_s >= 130))
            )
            ring_pink_ratio = float(
                np.mean((ring_h >= 148) & (ring_h <= 175) & (ring_s >= 60) & (ring_v >= 125))
            )
        else:
            ring_median_v = 0.0
            ring_bright_ratio = 0.0
            ring_purple_ratio = 0.0
            ring_blue_ratio = 0.0
            ring_pink_ratio = 0.0

        # 4. Two-regime specular glint validation:
        #    (a) Standard/night branch (strict dark-purple core >= 3)
        #    (b) Bright daytime branch (strong glint V>=235 + rich daytime purple body)
        glints_223 = cv2.countNonZero(cv2.inRange(region, (121, 18, 223), (158, 165, 255)))
        glints_235 = cv2.countNonZero(cv2.inRange(region, (121, 18, 235), (160, 160, 255)))
        glints_mid = cv2.countNonZero(cv2.inRange(region, (121, 25, 180), (160, 185, 255)))
        peak_over_bg = peak_v - ring_median_v

        pass_standard = (c_strict >= 3) and (vspan >= 95) and (
            glints_223 >= 4
            or (ring_median_v < 100.0 and c_strict >= 15 and glints_mid >= 6 and vspan >= 115 and peak_over_bg >= 80.0)
        )
        pass_daytime = (
            c_day >= 25
            and (glints_223 >= 4 or (glints_223 >= 3 and ring_purple_ratio < 0.05 and ring_pink_ratio < 0.05))
            and ring_purple_ratio < 0.25
            and ring_pink_ratio < 0.25
        )
        if not (pass_standard or pass_daytime):
            continue
        glints = max(glints_223, glints_235, glints_mid if pass_standard else 0)

        # Reject large diffuse VFX glow / bright lamps / white shells
        if ring_bright_ratio > 0.42:
            continue
        # Reject blue flower patches unless backed by strong crystal glints + contrast
        if ring_blue_ratio > 0.55 and (glints_223 < 12 or vspan < 150):
            continue
        # Reject pink-magenta crystal rocks (e.g. purple-rocks boulders)
        if ring_pink_ratio > 0.42 and (glints_223 < 12 or peak_over_bg < 85.0):
            continue
        # Uniform purple rock/leaf vs real crystal next to a purple flower bed
        if ring_purple_ratio > 0.78:
            if not (glints_223 >= 8 and vspan >= 145 and peak_over_bg >= 95.0):
                continue
        elif ring_purple_ratio > 0.67:
            if not (glints_223 >= 8 and vspan >= 140 and peak_over_bg >= 80.0):
                continue

        score = float(glints) * (1.0 + vspan / 255.0) + float(area) * 0.15
        raw_detections.append({
            'center': (px, py),
            'bbox': [float(x), float(y), float(x + w), float(y + h)],
            'score': score,
            'area': int(area),
            'glints': int(glints),
            'vspan': int(vspan),
        })

    merged = cluster_detections(raw_detections, radius=cluster_radius)
    merged.sort(key=lambda d: math.hypot((d['center'][0] - feet[0]) * 0.70, d['center'][1] - feet[1]))
    return feet, merged


def ground_candidates(frame):
    feet, detections = detect_ground_targets(frame)
    return feet, [d['center'] for d in detections]


def map_stars(frame):
    image = cv2.resize(frame, (960, 540), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    lilac = cv2.inRange(hsv, (125, 34, 195), (162, 190, 255))
    gold = cv2.inRange(hsv, (17, 35, 227), (36, 180, 255))
    _, _, stats, centres = cv2.connectedComponentsWithStats(
        cv2.dilate(lilac, np.ones((3, 3), np.uint8)))
    stars = []
    for (_, _, w, h, area), (x, y) in zip(stats[1:], centres[1:]):
        if not (4 <= w <= 26 and 4 <= h <= 26 and 22 <= area <= 360):
            continue
        if not (25 < x < 920 and 20 < y < 475) or (x > 770 and y < 169):
            continue
        x, y = round(x), round(y)
        if np.count_nonzero(gold[y-7:y+8, x-7:x+8]) >= 3:
            stars.append((x, y))
    # A pulsing gold ring can split one violet glyph into separate facets.
    merged = []
    for point in stars:
        for i, other in enumerate(merged):
            if math.dist(point, other) <= 12:
                merged[i] = tuple(round((a+b)/2) for a, b in zip(point, other))
                break
        else:
            merged.append(point)
    return merged


def minimap_heading(frame):
    image = cv2.resize(frame, (1920, 1080), interpolation=cv2.INTER_AREA)[14:226, 74:286]
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    cyan = cv2.inRange(hsv, (78, 30, 200), (103, 145, 255))
    contours, _ = cv2.findContours(cyan, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    arrow = None
    for contour in contours:
        x,y,w,h = cv2.boundingRect(contour)
        if 10 <= w <= 31 and 10 <= h <= 31 and math.hypot(x+w/2-106,y+h/2-110) < 8:
            arrow = contour
            break
    if arrow is None:
        return None
    m = cv2.moments(arrow)
    if not m['m00']:
        return None
    centre = np.array([m['m10']/m['m00'],m['m01']/m['m00']])
    hull = cv2.convexHull(arrow, returnPoints=False)
    defects = cv2.convexityDefects(arrow, hull) if len(hull) >= 3 else None
    if defects is None:
        return None
    start, end, _, depth = max(defects.reshape(-1, 4), key=lambda d:d[3])
    if depth < 2*256:
        return None
    points = arrow.reshape(-1, 2)
    back = (points[start].astype(float)+points[end])/2
    heading = centre-back
    heading /= max(.001,np.linalg.norm(heading))
    return heading


def movement_direction(vector, heading):
    return (float(np.dot(vector, [-heading[1], heading[0]])),
            float(np.dot(vector, heading)))


