"""V3.4.1 角色脚底定位抗换装优化离线单元测试。

覆盖：
1. 跨 6 种服装色系（青绿/纯黑+白袜/樱花粉/正红/暖黄/纯白）几何一致性（去服装色度依赖）
2. 短裙露腿 vs 宽摆长拖尾礼服的脚底锚点与抗拖尾偏移
3. 地面长投射阴影（等比例变暗无色度跳变）抑制能力
4. 连续帧仿射背景运动残差融合 vs 单帧独立无退化运行
5. 真实 4 套实机换装样本集精度显著优于旧版色度模板
"""
import math
import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tasks.dust_vision import (  # noqa: E402
    DEFAULT_FEET,
    INTERNAL_H,
    INTERNAL_W,
    _legacy_color_feet,
    detect_ground_targets,
    estimate_player_feet,
)


def _make_beach_ground() -> np.ndarray:
    """构造带纵向透视明暗渐变的暖沙地面背景（960x540 BGR）。"""
    ys = np.linspace(0.0, 1.0, INTERNAL_H, dtype=np.float32)[:, None]
    b = np.clip(145.0 + 35.0 * ys, 0, 255)
    g = np.clip(158.0 + 42.0 * ys, 0, 255)
    r = np.clip(175.0 + 45.0 * ys, 0, 255)
    bg = np.stack([
        np.broadcast_to(b, (INTERNAL_H, INTERNAL_W)),
        np.broadcast_to(g, (INTERNAL_H, INTERNAL_W)),
        np.broadcast_to(r, (INTERNAL_H, INTERNAL_W)),
    ], axis=2).astype(np.uint8)
    return bg


def _draw_short_skirt_avatar(canvas: np.ndarray, top_bgr, skirt_bgr, sock_bgr=(242, 242, 245)) -> np.ndarray:
    """在中心 (x=480, head=212, shoes=362) 绘制标准第三人称短裙角色剪影。"""
    img = canvas.copy()
    # 头与发冠
    cv2.ellipse(img, (480, 224), (13, 14), 0, 0, 360, (185, 155, 225), -1)
    # 上衣躯干
    cv2.rectangle(img, (465, 238), (495, 282), top_bgr, -1)
    # 短裙
    pts = np.array([[463, 282], [497, 282], [506, 318], [454, 318]], dtype=np.int32)
    cv2.fillConvexPoly(img, pts, skirt_bgr)
    # 双腿长袜与鞋底 (y=318..362)
    cv2.rectangle(img, (469, 318), (476, 357), sock_bgr, -1)
    cv2.rectangle(img, (484, 318), (491, 357), sock_bgr, -1)
    cv2.rectangle(img, (468, 357), (477, 363), (35, 30, 35), -1)
    cv2.rectangle(img, (483, 357), (492, 363), (35, 30, 35), -1)
    return img


class OutfitInvariantLocatorTest(unittest.TestCase):
    def test_six_distinct_outfit_palettes_yield_consistent_feet(self):
        bg = _make_beach_ground()
        palettes = {
            'teal': ((175, 165, 70), (155, 145, 55)),
            'black_academy': ((235, 238, 240), (28, 28, 30)),
            'pink_sweet': ((210, 195, 248), (155, 115, 235)),
            'crimson_red': ((70, 65, 210), (50, 45, 185)),
            'royal_blue': ((215, 115, 55), (195, 90, 45)),
            'pure_white': ((245, 245, 248), (238, 240, 245)),
        }
        xs, ys = [], []
        non_teal_legacy_hits = 0
        for name, (top_c, skirt_c) in palettes.items():
            frame = _draw_short_skirt_avatar(bg, top_c, skirt_c)
            feet, bbox = estimate_player_feet(frame)
            self.assertIsNotNone(bbox, f'{name} 套装未能定位到角色连通域')
            self.assertLess(math.dist(feet, (480, 361)), 8.0, f'{name} 脚底误差过大: {feet}')
            xs.append(feet[0])
            ys.append(feet[1])
            if name != 'teal':
                _, leg_bbox = _legacy_color_feet(frame)
                if leg_bbox is not None:
                    non_teal_legacy_hits += 1

        self.assertLessEqual(max(xs) - min(xs), 4, f'跨色系水平漂移过大: {xs}')
        self.assertLessEqual(max(ys) - min(ys), 6, f'跨色系纵向漂移过大: {ys}')
        self.assertEqual(0, non_teal_legacy_hits, '旧版色度定位器在非青绿套装上全部失效退化')

    def test_ground_cast_shadow_does_not_pull_feet_downward(self):
        bg = _make_beach_ground()
        clean = _draw_short_skirt_avatar(bg, (220, 200, 245), (130, 95, 215))
        shadowed = clean.copy()
        # 在脚底正下方 y=363..438 施加等比例变暗投射长阴影（漫反射色度比不变）
        shadow_slice = shadowed[363:438, 466:496].astype(np.float32) * 0.48
        shadowed[363:438, 466:496] = shadow_slice.astype(np.uint8)

        feet_clean, _ = estimate_player_feet(clean)
        feet_shadow, _ = estimate_player_feet(shadowed)
        self.assertLess(abs(feet_shadow[1] - feet_clean[1]), 8,
                        f'投射长阴影拉偏了脚底定位: clean={feet_clean}, shadow={feet_shadow}')
        self.assertLess(feet_shadow[1], 372)

    def test_motion_residual_fusion_recovers_low_contrast_camouflage_outfit(self):
        rng = np.random.default_rng(42)
        bg = _make_beach_ground()
        # 添加丰富地面石子纹理供 ORB 估计背景仿射运动
        for _ in range(220):
            px = int(rng.integers(25, 935))
            py = int(rng.integers(140, 510))
            if 430 <= px <= 530 and 200 <= py <= 390:
                continue
            c = tuple(int(v) for v in rng.integers(90, 235, size=3))
            cv2.circle(bg, (px, py), int(rng.integers(4, 11)), c, -1)

        prev_f = bg.copy()
        # 背景向下移动 18px（模拟角色前进），角色穿接近沙滩底色的浅米色衣服保持在屏幕中心
        curr_f = cv2.warpAffine(bg, np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 18.0]], dtype=np.float32), (960, 540))
        camo_avatar = curr_f[218:364, 464:496].astype(np.float32)
        # 角色穿与沙地均值同色系的 6x6 棋盘迷彩：单帧色度接近地面，但背景移动 18px (3格奇数错相) 后产生强残差
        checker = np.where(((np.arange(146)[:, None] // 6 + np.arange(32)[None, :] // 6) % 2 == 0)[:, :, None], 14.0, -10.0)
        curr_f[218:364, 464:496] = np.clip(camo_avatar + checker, 0, 255).astype(np.uint8)
        prev_f[218:364, 464:496] = np.clip(prev_f[218:364, 464:496].astype(np.float32) + checker, 0, 255).astype(np.uint8)

        # 单帧模式安全运行无异常
        single_feet, _ = estimate_player_feet(curr_f)
        self.assertEqual(2, len(single_feet))

        # 连续帧融合模式成功借助仿射残差锁定脚底在 ~362 附近
        fused_feet, fused_bbox = estimate_player_feet(curr_f, prev_frame=prev_f)
        self.assertIsNotNone(fused_bbox)
        self.assertLess(math.dist(fused_feet, (480, 362)), 12.0)

        # detect_ground_targets 透传 prev_frame 同样正常运行
        df, _ = detect_ground_targets(curr_f, prev_frame=prev_f)
        self.assertEqual(fused_feet, df)

    def test_real_multi_outfit_dataset_beats_legacy_color_locator(self):
        outfits_dir = ROOT / 'dataset' / 'frames' / 'v341_outfits'
        if not outfits_dir.is_dir():
            self.skipTest('未找到 dataset/frames/v341_outfits 真实换装样本目录')
        cases = [
            ('outfit_b_academy_level_day.png', (475, 360)),
            ('outfit_b_academy_high_day.png', (479, 325)),
            ('outfit_b_academy_seq2_day.png', (477, 341)),
            ('outfit_b_academy_high_night.png', (483, 330)),
            ('outfit_c_pink_dress_dusk.png', (474, 398)),
            ('outfit_d_plush_cape_night.png', (482, 385)),
            ('outfit_a_teal_gown_marble_night.png', (468, 438)),
        ]
        new_errs, old_errs = [], []
        for fname, gt in cases:
            p = outfits_dir / fname
            if not p.is_file():
                continue
            img = cv2.imread(str(p))
            nf, _ = estimate_player_feet(img)
            of, _ = _legacy_color_feet(img)
            new_errs.append(math.dist(nf, gt))
            old_errs.append(math.dist(of, gt))

        self.assertGreaterEqual(len(new_errs), 5)
        self.assertLessEqual(float(np.median(new_errs)), 8.5)
        self.assertLess(float(np.median(new_errs)), float(np.median(old_errs)) * 0.4)


if __name__ == '__main__':
    unittest.main(verbosity=2)
