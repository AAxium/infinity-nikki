import math
import unittest
from pathlib import Path

import cv2
import numpy as np
from tasks.dust_path import clear_segment, image_route, terrain, walk_grid
from tasks.dust_vision import ground_candidates, map_stars
from tasks.stardust_route import branch_route, player_arrow


class RouteTest(unittest.TestCase):
    def test_route_on_real_map_visits_each_detected_star_on_land(self):
        image = cv2.imread(str(Path(__file__).parent / 'images/star-map.png'))
        anchor = (538,375)
        stars = [(x-anchor[0], y-anchor[1]) for x,y in map_stars(image)]
        _, _, targets = branch_route(stars)
        route = image_route(image, anchor, (62,-181), targets)
        self.assertEqual(sum(label == '摇铃标记' for _,label in route), 3)
        costs = terrain(image)
        def grid(p):
            return tuple(round((v+a)/2) for v,a in zip(p, anchor))
        previous = grid((62,-181))
        for point,_ in route:
            self.assertTrue(clear_segment(costs, previous, grid(point)))
            previous = grid(point)

    def test_diagonal_cannot_cross_two_water_cells(self):
        with self.assertRaises(ValueError):
            walk_grid(np.array([[1., np.inf], [np.inf, 1.]]), (0,0), (1,1))
    def test_bell_map_selects_straight_shore_branch(self):
        image = cv2.imread(str(Path(__file__).parent / 'images/star-map.png'))
        markers = map_stars(image)
        self.assertEqual(len(markers), 3)
        station, branch, targets = branch_route([(x-538, y-375) for x, y in markers])
        self.assertEqual((station, branch), ('繁星之滨', '繁星之滨·直线到纸鹤'))
        self.assertEqual(targets, sorted(targets, reverse=True))

    def test_triangular_shore_markers_and_empty_survey(self):
        self.assertEqual(branch_route([(15,-147), (-25,-113), (-30,-165)])[1], '繁星之滨·三角')
        with self.assertRaises(ValueError):
            branch_route([])

    def test_visible_shards_and_empty_purple_rocks(self):
        folder = Path(__file__).parent / 'images'
        _, shards = ground_candidates(cv2.imread(str(folder / 'shards.png')))
        self.assertTrue(any(210 < x < 250 and 360 < y < 390 for x, y in shards))
        for scene in ('purple-rocks.png', 'shore-flowers.png'):
            with self.subTest(scene=scene):
                _, false_positives = ground_candidates(cv2.imread(str(folder / scene)))
                self.assertEqual(false_positives, [])

    def test_valley_map_clamps_camera_away_from_player(self):
        path = Path(__file__).parent / 'images' / 'valley-overview.png'
        frame = cv2.imread(str(path))
        for width in (1920, 1280):
            with self.subTest(width=width):
                scaled = cv2.resize(frame, (width, width * 9 // 16))
                self.assertLess(math.dist(player_arrow(scaled), (480, 210)), 2)

    def test_missing_player_is_not_treated_as_map_centre(self):
        path = Path(__file__).parent / 'images' / 'valley-overview.png'
        frame = cv2.imread(str(path))
        frame[395:440, 930:990] = 0
        with self.assertRaises(AssertionError):
            player_arrow(frame)
