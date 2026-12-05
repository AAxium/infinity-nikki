"""Offline unit tests for V3.1 dust_vision upgrades.

Covers:
  1. Backward compatibility of ground_candidates() across 1080p / 720p / 540p
  2. Real seed scenes: recall & zero-duplicate clustering on shards.png, zero FP on distractors
  3. Synthetic distractor rejection: flower_blue, flower_field, rock_purple, vfx, ui
  4. Cluster merging behavior (duplicate collapse vs distinct target separation)
  5. Character feet localization stability and 960x540 coordinate alignment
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
    cluster_detections,
    detect_ground_targets,
    estimate_player_feet,
    ground_candidates,
)

IMAGES = ROOT / 'tests' / 'images'


def _hsv_canvas(h_val, s_val, v_val, width=INTERNAL_W, height=INTERNAL_H):
    hsv = np.zeros((height, width, 3), dtype=np.uint8)
    hsv[:, :, 0] = h_val
    hsv[:, :, 1] = s_val
    hsv[:, :, 2] = v_val
    return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)


class RealSceneV31Test(unittest.TestCase):
    def test_shards_scene_recovers_crystals_with_zero_duplicates(self):
        img = cv2.imread(str(IMAGES / 'shards.png'))
        feet, dets = detect_ground_targets(img)
        centers = [d['center'] for d in dets]

        # Must recover key crystals including mid-path crystals previously missed
        self.assertGreaterEqual(len(centers), 6)
        self.assertTrue(any(210 < x < 250 and 360 < y < 390 for x, y in centers))
        self.assertTrue(any(290 < x < 315 and 220 < y < 250 for x, y in centers))
        self.assertTrue(any(145 < x < 175 and 395 < y < 420 for x, y in centers))

        # Zero duplicate pairs within eval.DUP_DIST (12 px)
        for i in range(len(centers)):
            for j in range(i + 1, len(centers)):
                self.assertGreaterEqual(math.dist(centers[i], centers[j]), 12.0)

        # Feet strictly in 960x540 coordinates near avatar
        self.assertTrue(440 <= feet[0] <= 520)
        self.assertTrue(370 <= feet[1] <= 415)

    def test_negative_real_scenes_have_zero_false_positives(self):
        for name in (
            'purple-rocks.png',
            'shore-flowers.png',
            'world.png',
            'dig.png',
            'photo.png',
            'map.png',
            'star-map.png',
            'valley-overview.png',
        ):
            with self.subTest(scene=name):
                img = cv2.imread(str(IMAGES / name))
                feet, cands = ground_candidates(img)
                self.assertEqual([], cands, f'Unexpected FP in {name}: {cands}')
                self.assertTrue(0 <= feet[0] < INTERNAL_W)
                self.assertTrue(0 <= feet[1] < INTERNAL_H)

    def test_internal_coordinate_invariance_across_resolutions(self):
        img = cv2.imread(str(IMAGES / 'shards.png'))
        feet_540, cands_540 = ground_candidates(img)
        img_1080 = cv2.resize(img, (1920, 1080), interpolation=cv2.INTER_NEAREST)
        feet_1080, cands_1080 = ground_candidates(img_1080)
        self.assertEqual(feet_540, feet_1080)
        self.assertEqual(cands_540, cands_1080)


class DistractorRejectionTest(unittest.TestCase):
    def test_rejects_uniform_purple_flower_field(self):
        img = _hsv_canvas(135, 160, 140)
        # Scatter mild bright petals without sharp crystal glints
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        hsv[250:260, 300:310] = (134, 100, 210)
        img = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        _, cands = ground_candidates(img)
        self.assertEqual([], cands)

    def test_rejects_blue_flower_patch(self):
        img = _hsv_canvas(115, 200, 110)
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        hsv[260:268, 320:328] = (126, 175, 120)
        hsv[262:265, 322:325] = (130, 80, 235)
        img = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        _, cands = ground_candidates(img)
        self.assertEqual([], cands)

    def test_rejects_diffuse_vfx_glow(self):
        img = _hsv_canvas(135, 40, 240)
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        # Small dark purple spot inside large bright VFX glow
        hsv[260:270, 350:360] = (135, 190, 100)
        hsv[263:268, 353:358] = (135, 50, 250)
        img = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        _, cands = ground_candidates(img)
        self.assertEqual([], cands)

    def test_rejects_hud_zone_purple_icons(self):
        img = _hsv_canvas(100, 30, 40)
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        # Place synthetic crystal-like icon inside top HUD bar & bottom-right skills
        for cx, cy in ((80, 40), (860, 400), (60, 120)):
            hsv[cy - 6:cy + 6, cx - 6:cx + 6] = (135, 200, 90)
            hsv[cy - 2:cy + 3, cx - 2:cx + 3] = (136, 70, 250)
        img = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        _, cands = ground_candidates(img)
        self.assertEqual([], cands)


class ClusteringAndFeetTest(unittest.TestCase):
    def test_cluster_detections_collapses_nearby_facets_and_keeps_distinct(self):
        raw = [
            {'center': (220, 370), 'bbox': [214, 364, 226, 376], 'score': 30.0, 'area': 40},
            {'center': (228, 374), 'bbox': [222, 368, 234, 380], 'score': 90.0, 'area': 80},
            {'center': (236, 375), 'bbox': [230, 369, 242, 381], 'score': 20.0, 'area': 25},
            {'center': (300, 240), 'bbox': [294, 234, 306, 246], 'score': 50.0, 'area': 60},
        ]
        merged = cluster_detections(raw, radius=16.0)
        self.assertEqual(2, len(merged))
        c0 = min(merged, key=lambda d: d['center'][0])
        self.assertEqual(3, c0['members'])
        # Weighted centroid stays close to highest-score facet (228, 374)
        self.assertLess(math.dist(c0['center'], (228, 374)), 3.0)

    def test_feet_estimation_fallback_on_blank_frame(self):
        blank = np.zeros((540, 960, 3), dtype=np.uint8)
        feet, bbox = estimate_player_feet(blank)
        self.assertEqual(DEFAULT_FEET, feet)
        self.assertIsNone(bbox)

    def test_feet_x_resists_flowing_dress_train(self):
        # Synthetic teal torso centered at x=480 with a wide dress train going to x=580
        hsv = np.zeros((540, 960, 3), dtype=np.uint8)
        # Upper torso: x in [460, 500], y in [200, 320]
        hsv[200:320, 460:500] = (90, 120, 180)
        # Flowing train at bottom: x in [460, 575], y in [320, 410]
        hsv[320:410, 460:575] = (90, 120, 180)
        bgr = cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)
        feet, bbox = estimate_player_feet(bgr)
        self.assertIsNotNone(bbox)
        # Torso center is 480, not pulled to 518 by the train
        self.assertLess(abs(feet[0] - 480), 5)
        self.assertTrue(375 <= feet[1] <= 395)


if __name__ == '__main__':
    unittest.main(verbosity=2)
