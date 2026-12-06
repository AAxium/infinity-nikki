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


def _legacy_color_feet(image, hsv=None):
    """V3.1 legacy teal-outfit HSV locator (kept for before/after outfit benchmark)."""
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

    best_idx, best_size = None, 0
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
    abs_x, abs_y = roi_x0 + x, roi_y0 + y
    comp_mask = labels[y:y + h, x:x + w] == best_idx
    torso_xs = np.where(comp_mask[:max(12, int(h * 0.40)), :])[1]
    raw_fx = (abs_x + float(np.median(torso_xs))) if torso_xs.size > 0 else (abs_x + w * 0.5)
    feet_x = int(round(max(435.0, min(525.0, raw_fx))))

    effective_bottom = abs_y + h
    if h >= 120 and effective_bottom < 410:
        strip = hsv[effective_bottom:min(445, effective_bottom + 65),
                    max(0, feet_x - 24):min(INTERNAL_W, feet_x + 25)]
        if strip.size > 0:
            pale_skirt = cv2.inRange(strip, (70, 15, 110), (130, 95, 255))
            for d in np.mean(pale_skirt > 0, axis=1):
                if d >= 0.18:
                    effective_bottom += 1
                else:
                    break
    feet_y = max(250, min(445, int(round(abs_y + (effective_bottom - abs_y) * 0.87))))
    return (feet_x, feet_y), (abs_x, abs_y, w, h)


def estimate_player_feet(image, hsv=None, prev_frame=None, motion=None):
    """Outfit-invariant character feet locator in 960x540 internal coordinates.

    V3.4.1 upgrade:
    - Eliminates hard dependency on specific outfit hue/luminance templates by
      modeling row-wise flanking ground strips in Lab + normalized-RGB space.
    - Suppresses ground cast shadows via illumination-invariant chromaticity
      checks and lower-corridor pinch cutting.
    - Fuses third-person camera pivot geometric priors with ankle-band silhouette
      width to handle both short skirts (visible legs/boots) and floor-length gowns.
    - Optionally fuses background affine motion residuals (`prev_frame` / `motion`)
      during continuous tracking while remaining 100% standalone on single frames.

    Returns:
        (feet_xy, avatar_bbox_xywh_or_None)
    """
    if image.shape[1] != INTERNAL_W or image.shape[0] != INTERNAL_H:
        image = cv2.resize(image, (INTERNAL_W, INTERNAL_H), interpolation=cv2.INTER_AREA)
        hsv = None
    if hsv is None:
        hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)

    # Automatically exclude 21:9 letterbox black bars; reject blank frames cleanly
    row_means = np.mean(image[:, 200:760], axis=(1, 2))
    active_rows = np.where(row_means > 4.5)[0]
    if active_rows.size < 120:
        return DEFAULT_FEET, None
    y0 = max(172, int(active_rows[0]) + 4)
    y1 = min(474, int(active_rows[-1]) - 3)
    if y1 - y0 < 120:
        return DEFAULT_FEET, None

    x0, x1 = 425, 535
    sub_bgr = image[y0:y1].astype(np.float32)
    lab = cv2.cvtColor(image[y0:y1], cv2.COLOR_BGR2LAB).astype(np.float32)
    roi_hsv = hsv[y0:y1, x0:x1]

    bgr_sum = np.maximum(16.0, np.sum(sub_bgr, axis=2, keepdims=True))
    norm_rg = sub_bgr[:, :, 1:3] / bgr_sum

    # Independent left & right ground strips outside the avatar/dress-train corridor
    l_lab, r_lab = lab[:, 310:375], lab[:, 585:650]
    l_bgr, r_bgr = sub_bgr[:, 310:375], sub_bgr[:, 585:650]
    l_rg, r_rg = norm_rg[:, 310:375], norm_rg[:, 585:650]

    med_l = cv2.GaussianBlur(np.median(l_lab, axis=1)[:, None, :], (1, 17), 0)
    med_r = cv2.GaussianBlur(np.median(r_lab, axis=1)[:, None, :], (1, 17), 0)
    mbgr_l = cv2.GaussianBlur(np.median(l_bgr, axis=1)[:, None, :], (1, 17), 0)
    mbgr_r = cv2.GaussianBlur(np.median(r_bgr, axis=1)[:, None, :], (1, 17), 0)
    mrg_l = cv2.GaussianBlur(np.median(l_rg, axis=1)[:, None, :], (1, 17), 0)
    mrg_r = cv2.GaussianBlur(np.median(r_rg, axis=1)[:, None, :], (1, 17), 0)

    lit_L = np.maximum(med_l[:, :, 0], med_r[:, :, 0])
    dark_ground_L = np.minimum(med_l[:, :, 0], med_r[:, :, 0])
    lit_rg = np.where(med_r[:, :, 0:1] >= med_l[:, :, 0:1], mrg_r, mrg_l)

    std_l = np.minimum(
        20.0,
        cv2.GaussianBlur(
            np.minimum(np.std(l_lab[:, :, 0], axis=1), np.std(r_lab[:, :, 0], axis=1))[:, None],
            (1, 17), 0,
        ),
    )
    std_ab = np.minimum(
        13.0,
        cv2.GaussianBlur(
            np.minimum(
                np.linalg.norm(np.std(l_lab[:, :, 1:], axis=1), axis=1),
                np.linalg.norm(np.std(r_lab[:, :, 1:], axis=1), axis=1),
            )[:, None],
            (1, 17), 0,
        ),
    )

    roi_lab = lab[:, x0:x1]
    roi_bgr = sub_bgr[:, x0:x1]
    roi_rg = norm_rg[:, x0:x1]

    dab = np.minimum(
        np.linalg.norm(roi_lab[:, :, 1:] - med_l[:, :, 1:], axis=2),
        np.linalg.norm(roi_lab[:, :, 1:] - med_r[:, :, 1:], axis=2),
    )
    dbgr = np.minimum(
        np.linalg.norm(roi_bgr - mbgr_l, axis=2),
        np.linalg.norm(roi_bgr - mbgr_r, axis=2),
    )
    dL_min = np.minimum(
        np.abs(roi_lab[:, :, 0] - med_l[:, :, 0]),
        np.abs(roi_lab[:, :, 0] - med_r[:, :, 0]),
    )
    dL_lit = roi_lab[:, :, 0] - lit_L
    drg_lit = np.linalg.norm(roi_rg - lit_rg, axis=2)

    gx_c = np.max(np.abs(cv2.Sobel(roi_bgr, cv2.CV_32F, 1, 0, ksize=3)), axis=2) / 4.0
    gy_c = np.max(np.abs(cv2.Sobel(roi_bgr, cv2.CV_32F, 0, 1, ksize=3)), axis=2) / 4.0
    vert_edge = cv2.GaussianBlur(np.maximum(0.0, gx_c - 0.55 * gy_c), (3, 3), 0)

    abs_y_grid = (np.arange(y1 - y0) + y0)[:, None]
    cast_shadow = (
        (dL_lit < -7.0)
        & (
            ((drg_lit < 0.050) & (dab < np.maximum(10.0, std_ab * 1.85)) & (roi_lab[:, :, 0] > lit_L * 0.24))
            | ((abs_y_grid > 345) & (roi_lab[:, :, 0] < dark_ground_L - 6.0) & (roi_hsv[:, :, 1] < 95) & (dab < 16.0))
        )
    )

    th_ab = np.maximum(7.5, std_ab * 1.75)
    th_l = np.maximum(14.5, std_l * 1.85)
    s_chroma = np.where(cast_shadow, 0.0, dab / th_ab)
    s_lum = np.where(cast_shadow, 0.0, dL_min / th_l)
    s_bgr = np.where(cast_shadow, 0.0, dbgr / np.maximum(25.0, std_l * 2.6 + 15.0))
    s_edge = vert_edge / np.maximum(13.0, std_l * 1.0 + 9.0)

    score = np.maximum(np.maximum(s_chroma, s_bgr), s_lum * 0.90) + 0.38 * s_edge

    dark_bg = lit_L < 44.0
    if np.any(dark_bg):
        not_darker_shadow = (dL_lit > -2.0) | (dab >= 6.5)
        d_rescue = np.where(not_darker_shadow, (dbgr / 15.0) + (dab / 5.8) + (vert_edge / 9.5), 0.0)
        score = np.where(dark_bg, np.maximum(score, d_rescue * 0.76), score)

    score = np.where(cast_shadow, score * 0.05, score)

    # Optional continuous-frame affine background motion residual fusion
    if prev_frame is not None:
        prev_small = (
            cv2.resize(prev_frame, (INTERNAL_W, INTERNAL_H), interpolation=cv2.INTER_AREA)
            if (prev_frame.shape[1] != INTERNAL_W or prev_frame.shape[0] != INTERNAL_H)
            else prev_frame
        )
        if motion is None:
            from tasks.camera_motion import estimate_camera_motion
            motion = estimate_camera_motion(prev_small, image)
        aff = getattr(motion, 'affine_matrix', None)
        if aff is None:
            aff = getattr(motion, 'matrix', None)
        if getattr(motion, 'ok', False) and aff is not None:
            if math.hypot(*motion.relative_displacement) >= 2.0:
                mat = np.asarray(aff, dtype=np.float32)
                warped = cv2.warpAffine(prev_small, mat, (INTERNAL_W, INTERNAL_H), flags=cv2.INTER_LINEAR)
                diff = np.mean(np.abs(roi_bgr - warped[y0:y1, x0:x1].astype(np.float32)), axis=2)
                res = np.clip((diff - 7.0) / 14.0, 0.0, 1.8)
                res = np.where(cast_shadow, res * 0.05, res)
                score = score + 0.90 * res

    raw_fg = (score >= 1.05).astype(np.uint8) * 255

    # Suppress horizontal scene bands (stairs, curbs) spanning both edges unless matching torso chroma
    p_r0, p_r1 = max(0, 240 - y0), min(y1 - y0, 305 - y0)
    mask = raw_fg.copy()
    if p_r1 > p_r0:
        torso_patch = roi_lab[p_r0:p_r1, 458 - x0:502 - x0]
        torso_med_ab = np.median(torso_patch[:, :, 1:], axis=(0, 1))
        dist_to_torso_ab = np.linalg.norm(roi_lab[:, :, 1:] - torso_med_ab[None, None, :], axis=2)
        span_rows = (np.mean(mask[:, :10] > 0, axis=1) > 0.42) & (np.mean(mask[:, -10:] > 0, axis=1) > 0.42)
        if np.any(span_rows):
            keep = (dist_to_torso_ab < 9.5) & (~cast_shadow)
            mask[span_rows] = np.where(keep[span_rows], mask[span_rows], 0)

    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    # Clear wide overhead banners / canopy leaves in head zone (y < 222): a real head is < 65px wide
    head_zone_end = max(0, min(y1 - y0, 222 - y0))
    for r in range(head_zone_end):
        r_xs = np.where(mask[r] > 0)[0]
        if r_xs.size > 0 and int(np.ptp(r_xs)) > 74:
            mask[r, :] = 0
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))

    num_labels, labels, comps, _ = cv2.connectedComponentsWithStats(mask)
    if num_labels <= 1:
        return DEFAULT_FEET, None

    piv_r0, piv_r1 = max(0, 238 - y0), min(y1 - y0, 318 - y0)
    piv_c0, piv_c1 = 452 - x0, 508 - x0
    best_idx, best_val = None, 0.0
    for idx in range(1, num_labels):
        cx, cy, cw, ch, area = [int(v) for v in comps[idx]]
        abs_cx = x0 + cx
        if not (340 < area < 28000 and cw >= 16 and ch >= 36 and abs_cx < 518 and abs_cx + cw > 442):
            continue
        ov = int(np.count_nonzero(labels[piv_r0:piv_r1, piv_c0:piv_c1] == idx)) if piv_r1 > piv_r0 else 0
        if ov < 55:
            continue
        val = ov * 4.0 + min(area, 10000) * 0.25
        if val > best_val:
            best_val = val
            best_idx = idx

    if best_idx is None:
        return DEFAULT_FEET, None

    comp = labels == best_idx
    cx, cy, cw, ch, _ = [int(v) for v in comps[best_idx]]

    # Reject full-width UI panels / map screens pressing against both corridor borders in upper torso
    ub_h = max(12, int(ch * 0.38))
    ub_slice = comp[cy:cy + ub_h, :]
    if float(np.mean(ub_slice[:, :4])) > 0.30 and float(np.mean(ub_slice[:, -4:])) > 0.30:
        return DEFAULT_FEET, None

    hs_r0, hs_r1 = max(0, 205 - y0), min(y1 - y0, 255 - y0)
    if hs_r1 > hs_r0:
        head_sh_slice = comp[hs_r0:hs_r1, :]
        hs_widths = [int(np.ptp(np.where(head_sh_slice[r])[0]))
                     for r in range(head_sh_slice.shape[0]) if np.any(head_sh_slice[r])]
        if hs_widths and float(np.median(hs_widths)) > 82.0:
            return DEFAULT_FEET, None

    core_c0, core_c1 = 442 - x0, 518 - x0
    torso_xs = np.where(ub_slice[:, core_c0:core_c1])[1]
    if torso_xs.size > 0:
        raw_fx = 442.0 + float(np.median(torso_xs))
    else:
        all_ub_xs = np.where(ub_slice)[1]
        raw_fx = x0 + (float(np.median(all_ub_xs)) if all_ub_xs.size > 0 else (cx + cw * 0.5))
    feet_x = int(round(max(444.0, min(516.0, raw_fx))))

    # Bridge visible socks/boots directly below dark short-skirt hems
    bot_r = cy + ch
    leg_c0 = max(0, (feet_x - x0) - 24)
    leg_c1 = min(x1 - x0, (feet_x - x0) + 25)
    s_r0, s_r1 = bot_r, min(y1 - y0, bot_r + 24)
    if s_r1 > s_r0 and (y0 + bot_r) < 420:
        cand_ids = [int(i) for i in np.unique(labels[s_r0:s_r1, leg_c0:leg_c1]) if i != 0 and i != best_idx]
        for cid in cand_ids:
            ccx, ccy, ccw, cch, carea = [int(v) for v in comps[cid]]
            if 20 <= carea <= 1800 and ccw <= 52 and cch <= 72 and abs((x0 + ccx + ccw * 0.5) - feet_x) <= 24:
                c_mask = labels == cid
                if float(np.mean(dL_lit[c_mask])) > 4.0 or float(np.mean(dab[c_mask])) > 12.0:
                    comp |= c_mask
                    bot_r = max(bot_r, ccy + cch)

    # Pinch-cut thin shadow/reflection filaments below y=300
    ys_all, xs_all = np.where(comp)
    top_r, bot_r = int(ys_all.min()), int(ys_all.max())
    pc0, pc1 = max(0, (feet_x - x0) - 26), min(x1 - x0, (feet_x - x0) + 27)
    pinch_start = max(top_r + 35, 300 - y0)
    thin_run = 0
    for r in range(pinch_start, bot_r + 1):
        valid_px = int(np.count_nonzero(comp[r, pc0:pc1] & (~cast_shadow[r, pc0:pc1]) & (raw_fg[r, pc0:pc1] > 0)))
        if valid_px <= 2:
            thin_run += 1
            if thin_run >= 3:
                bot_r = r - thin_run
                comp[bot_r + 1:, :] = False
                break
        else:
            thin_run = 0

    ys_all, xs_all = np.where(comp)
    if ys_all.size == 0:
        return DEFAULT_FEET, None
    top_r, bot_r = int(ys_all.min()), int(ys_all.max())
    abs_top = y0 + top_r
    abs_bot = y0 + bot_r
    eff_w = int(xs_all.max() - xs_all.min() + 1)
    eff_h = abs_bot - abs_top

    ank_r0 = max(top_r, int(top_r + eff_h * 0.82))
    ank_widths = []
    for r in range(ank_r0, bot_r + 1):
        r_xs = np.where(comp[r] > 0)[0]
        if r_xs.size > 0:
            ank_widths.append(int(np.ptp(r_xs)) + 1)
    ankle_w = float(np.median(ank_widths)) if ank_widths else float(eff_w)

    # Grass occlusion rescue when high-head close camera silhouette is truncated early by tall grass
    occluded_grass = False
    if eff_h >= 115 and abs_top <= 196 and abs_bot < 402:
        below_r0, below_r1 = min(y1 - y0 - 2, bot_r), min(y1 - y0, bot_r + 32)
        if below_r1 > below_r0 + 4 and float(np.mean(gx_c[below_r0:below_r1, pc0:pc1])) > 6.5:
            prior_close_fy = 284.0 + 1.45 * (284.0 - float(abs_top))
            abs_bot = int(round(max(float(abs_bot), min(435.0, prior_close_fy))))
            eff_h = abs_bot - abs_top
            occluded_grass = True

    if occluded_grass:
        feet_y = int(round(abs_bot))
    elif ankle_w >= 58.0 and eff_h >= 140:
        feet_y = int(round(abs_top + eff_h * 0.88))
    else:
        feet_y = int(round(abs_bot - 2.0))

    feet_y = max(250, min(468, feet_y))
    abs_x = x0 + int(xs_all.min())
    return (feet_x, feet_y), (abs_x, abs_top, eff_w, max(36, abs_bot - abs_top))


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


def detect_ground_targets(frame, cluster_radius=CLUSTER_RADIUS, prev_frame=None, motion=None):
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

    feet, avatar_bbox = estimate_player_feet(image, hsv, prev_frame=prev_frame, motion=motion)
    if avatar_bbox is not None:
        ax, ay, aw, ah = avatar_bbox
        # 紧贴角色躯干与裙摆核心遮罩，避免过宽遮罩吞噬正前方/侧旁近身微尘
        y0 = max(0, ay - 4)
        y1 = min(INTERNAL_H, min(ay + ah + 5, feet[1] + 18))
        x0 = max(0, max(ax - 6, feet[0] - 48))
        x1 = min(INTERNAL_W, min(ax + aw + 6, feet[0] + 50))
        if y1 > y0 and x1 > x0:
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


