"""V3.0 数据集与工具链的离线回归。

不依赖游戏、不依赖 GUI，只验证：
  1. 坐标转换（原图 <-> 960×540 内部坐标）
  2. IoU / 聚类合并
  3. 划分不泄漏
  4. 标注 schema 校验能抓到坏数据
  5. 工具脚本可编译、CLI 参数正确

跑法：
    .venv-runtime\\Scripts\\python.exe -m unittest tests.test_dataset_tools -v
"""
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tools'))

import eval as evalmod  # noqa: E402


class CoordinateTest(unittest.TestCase):
    """标注写原图坐标，评估换算到 960×540。"""

    def test_1080p_bbox_scales_to_internal(self):
        # 1920x1080 的全屏框 -> 960x540 全屏框
        out = evalmod.to_internal([0, 0, 1920, 1080], 1920, 1080)
        self.assertEqual([0, 0, 960, 540], out)

    def test_540p_bbox_is_unchanged(self):
        out = evalmod.to_internal([10, 20, 110, 220], 960, 540)
        self.assertEqual([10, 20, 110, 220], out)

    def test_point_conversion_matches_bbox_conversion(self):
        pt = evalmod.to_internal_point([960, 540], 1920, 1080)
        self.assertAlmostEqual(480.0, pt[0])
        self.assertAlmostEqual(270.0, pt[1])

    def test_non_uniform_aspect_is_handled_per_axis(self):
        # 1280x720 也是 16:9，换算后应保持比例
        out = evalmod.to_internal([640, 360, 960, 540], 1280, 720)
        self.assertAlmostEqual(480.0, out[0])
        self.assertAlmostEqual(270.0, out[1])
        self.assertAlmostEqual(720.0, out[2])
        self.assertAlmostEqual(405.0, out[3])


class IouTest(unittest.TestCase):
    def test_identical_boxes(self):
        self.assertAlmostEqual(1.0, evalmod.iou([0, 0, 10, 10], [0, 0, 10, 10]))

    def test_disjoint_boxes(self):
        self.assertEqual(0.0, evalmod.iou([0, 0, 10, 10], [20, 20, 30, 30]))

    def test_half_overlap(self):
        # 两个 10x10，重叠 5x10=50，并集 150
        self.assertAlmostEqual(50 / 150, evalmod.iou([0, 0, 10, 10], [5, 0, 15, 10]))

    def test_zero_area_does_not_crash(self):
        self.assertEqual(0.0, evalmod.iou([5, 5, 5, 5], [5, 5, 5, 5]))


class ClusterTest(unittest.TestCase):
    """聚类合并是修「一个目标检出 2-3 个点」的关键。"""

    def test_nearby_boxes_merge_into_one(self):
        boxes = [[0, 0, 12, 12], [5, 3, 17, 15], [6, 2, 18, 14]]
        merged = evalmod.cluster_boxes(boxes, radius=12)
        self.assertEqual(1, len(merged))

    def test_far_boxes_stay_separate(self):
        boxes = [[0, 0, 12, 12], [100, 100, 112, 112]]
        merged = evalmod.cluster_boxes(boxes, radius=12)
        self.assertEqual(2, len(merged))

    def test_empty_input(self):
        self.assertEqual([], evalmod.cluster_boxes([]))

    def test_merge_reduces_duplicate_pairs(self):
        # 模拟 shards.png 的真实情形：一个晶体被拆成 3 个点
        boxes = [[232, 370, 244, 382], [228, 368, 240, 380], [224, 368, 236, 380]]
        self.assertEqual(3, len(boxes))
        self.assertEqual(1, len(evalmod.cluster_boxes(boxes, radius=12)))


class MedianPercentileTest(unittest.TestCase):
    def test_median_odd(self):
        self.assertEqual(3, evalmod.median([1, 3, 5]))

    def test_median_even(self):
        # 偶数个元素取中间两个的均值：(3+5)/2 = 4
        self.assertEqual(4, evalmod.median([1, 3, 5, 5]))

    def test_median_empty(self):
        self.assertIsNone(evalmod.median([]))

    def test_percentile_bounds(self):
        xs = list(range(101))
        self.assertAlmostEqual(0, evalmod.percentile(xs, 0))
        self.assertAlmostEqual(100, evalmod.percentile(xs, 100))
        self.assertAlmostEqual(95, evalmod.percentile(xs, 95))


class SplitTest(unittest.TestCase):
    """划分必须按 scene 整体分配，禁止同场景跨集合。"""

    def _labels(self, scenes):
        images = []
        for scene, n in scenes.items():
            for i in range(n):
                images.append(dict(file=f'dataset/frames/{scene}_{i}.png',
                                   width=1920, height=1080, scene=scene))
        return {'version': 1, 'images': images}

    def test_whole_scene_lands_in_one_split(self):
        labels = self._labels({'a': 6, 'b': 6, 'c': 6})
        splits = evalmod.default_splits(labels)
        scene_of = {e['file']: e['scene'] for e in labels['images']}
        where = {}
        for name in ('train', 'val', 'test'):
            for f in splits[name]:
                where.setdefault(scene_of[f], set()).add(name)
        for scene, names in where.items():
            self.assertEqual(1, len(names), f'场景 {scene} 跨了 {names}')

    def test_no_file_appears_twice(self):
        labels = self._labels({'a': 5, 'b': 3})
        splits = evalmod.default_splits(labels)
        allf = splits['train'] + splits['val'] + splits['test']
        self.assertEqual(len(allf), len(set(allf)))

    def test_all_files_are_assigned(self):
        labels = self._labels({'a': 4, 'b': 4})
        splits = evalmod.default_splits(labels)
        assigned = set(splits['train'] + splits['val'] + splits['test'])
        expected = {e['file'] for e in labels['images']}
        self.assertEqual(expected, assigned)

    def test_leak_check_catches_cross_split_scene(self):
        labels = self._labels({'a': 2})
        bad = {'train': ['dataset/frames/a_0.png'],
               'val': [],
               'test': ['dataset/frames/a_1.png']}
        problems = evalmod.check_leak(labels, bad)
        self.assertTrue(any('跨越' in p for p in problems))

    def test_leak_check_passes_on_good_split(self):
        labels = self._labels({'a': 2, 'b': 2})
        good = evalmod.default_splits(labels)
        self.assertEqual([], evalmod.check_leak(labels, good))

    def test_leak_check_catches_duplicate_file(self):
        labels = self._labels({'a': 1})
        bad = {'train': ['dataset/frames/a_0.png'],
               'val': ['dataset/frames/a_0.png'], 'test': []}
        problems = evalmod.check_leak(labels, bad)
        self.assertTrue(any('同时出现' in p for p in problems))


class AnnotationSchemaTest(unittest.TestCase):
    """annotate.py 的校验必须能抓出坏数据。"""

    def setUp(self):
        sys.path.insert(0, str(ROOT / 'tools'))
        import annotate
        self.annotate = annotate

    def test_valid_bbox_passes(self):
        self.assertEqual([], self.annotate._check_bbox('f.png', [0, 0, 10, 10], 100, 100, 't'))

    def test_inverted_bbox_is_rejected(self):
        problems = self.annotate._check_bbox('f.png', [10, 10, 0, 0], 100, 100, 't')
        self.assertTrue(problems)

    def test_out_of_bounds_bbox_is_rejected(self):
        problems = self.annotate._check_bbox('f.png', [0, 0, 200, 100], 100, 100, 't')
        self.assertTrue(problems)

    def test_wrong_length_is_rejected(self):
        problems = self.annotate._check_bbox('f.png', [0, 0, 10], 100, 100, 't')
        self.assertTrue(problems)

    def test_unknown_target_kind_is_rejected(self):
        problems = self.annotate.verify({'images': [dict(
            file='nope.png', width=1, height=1,
            targets=[dict(kind='banana', bbox=[0, 0, 1, 1])], negatives=[])]})
        self.assertTrue(any('不存在' in p or '类别非法' in p for p in problems))


class UnitSeparationTest(unittest.TestCase):
    """三种统计单位（frames / instances / boxes）必须分开，不能混算。"""

    def _labels(self, entries):
        return {'version': 1, 'images': entries}

    def test_unannotated_frames_are_not_counted_as_samples(self):
        """未标注帧不能被算成「没有目标的负样本」。"""
        labels = self._labels([
            dict(file='a.png', width=960, height=540, scene='s', annotated_at=None,
                 player={}, targets=[], negatives=[]),
        ])
        rep = evalmod.evaluate(labels, {}, None, None)
        u = rep['units']
        self.assertEqual(1, u['frames_total'])
        self.assertEqual(0, u['frames_annotated'])
        self.assertEqual(1, u['frames_unannotated'])
        # 关键：未标注不能贡献任何实例
        self.assertEqual(0, u['pos_instances'])
        self.assertEqual(0, u['neg_instances'])

    def test_annotated_empty_frame_is_valid_background_sample(self):
        """已标注但无目标 = 合法纯背景负样本，与「忘标」必须区分。"""
        labels = self._labels([
            dict(file='a.png', width=960, height=540, scene='s',
                 annotated_at='2026-12-05T00:00:00', player={}, targets=[], negatives=[]),
        ])
        rep = evalmod.evaluate(labels, {}, None, None)
        u = rep['units']
        self.assertEqual(1, u['frames_annotated'])
        self.assertEqual(0, u['frames_unannotated'])
        self.assertEqual(0, u['pos_instances'])

    def test_instances_counted_per_object_not_per_frame(self):
        """一帧 3 个目标 = 3 instances，不是 1。"""
        labels = self._labels([
            dict(file='a.png', width=960, height=540, scene='s',
                 annotated_at='2026-12-05T00:00:00', player={},
                 targets=[dict(id=1, kind='dust', bbox=[0, 0, 10, 10]),
                          dict(id=2, kind='dust', bbox=[20, 20, 30, 30]),
                          dict(id=3, kind='crystal', bbox=[40, 40, 50, 50])],
                 negatives=[]),
        ])
        rep = evalmod.evaluate(labels, {}, None, None)
        u = rep['units']
        self.assertEqual(1, u['frames_annotated'])
        self.assertEqual(3, u['pos_instances'])
        self.assertEqual(3, u['pos_boxes'])
        self.assertEqual(1, rep['counts']['multi_target_frames'])

    def test_instance_without_bbox_is_reported_as_missing(self):
        """有实例但没框 = 漏标，必须报告差值。"""
        labels = self._labels([
            dict(file='a.png', width=960, height=540, scene='s',
                 annotated_at='2026-12-05T00:00:00', player={},
                 targets=[dict(id=1, kind='dust', bbox=[0, 0, 10, 10]),
                          dict(id=2, kind='dust', bbox=None)],
                 negatives=[]),
        ])
        rep = evalmod.evaluate(labels, {}, None, None)
        u = rep['units']
        self.assertEqual(2, u['pos_instances'])
        self.assertEqual(1, u['pos_boxes'])
        self.assertEqual(1, u['pos_missing_box'])


class SessionSplitTest(unittest.TestCase):
    """同一采集批次不能跨集合。"""

    def _labels(self, entries):
        return {'version': 1, 'images': entries}

    def test_same_scene_same_session_stays_together(self):
        entries = [dict(file=f'f{i}.png', width=960, height=540,
                        scene='shore_day', session_id='s1') for i in range(6)]
        splits = evalmod.default_splits(self._labels(entries))
        where = set()
        for name in ('train', 'val', 'test'):
            if any(f.startswith('f') for f in splits[name]):
                where.add(name)
        self.assertEqual(1, len(where), f'同批次被拆到 {where}')

    def test_same_scene_different_sessions_may_differ(self):
        """不同批次可以进不同集合——它们不是相邻帧。"""
        entries = []
        for sess, n in (('s1', 4), ('s2', 4), ('s3', 4)):
            for i in range(n):
                entries.append(dict(file=f'{sess}_{i}.png', width=960, height=540,
                                    scene='shore_day', session_id=sess))
        splits = evalmod.default_splits(self._labels(entries))
        allf = splits['train'] + splits['val'] + splits['test']
        self.assertEqual(12, len(allf))
        self.assertEqual(12, len(set(allf)))

    def test_leak_check_catches_cross_split_session(self):
        # 同 scene、同 session、同 batch，被拆到 train/test
        entries = [dict(file='a.png', width=960, height=540,
                        scene='s', session_id='batch1'),
                   dict(file='b.png', width=960, height=540,
                        scene='s', session_id='batch1')]
        bad = {'train': ['a.png'], 'val': [], 'test': ['b.png']}
        problems = evalmod.check_leak(self._labels(entries), bad)
        self.assertTrue(any('批次' in p for p in problems),
                        f'应报批次跨越，实际: {problems}')

    def test_missing_session_degrades_gracefully(self):
        entries = [dict(file=f'f{i}.png', width=960, height=540, scene='s')
                   for i in range(3)]
        splits = evalmod.default_splits(self._labels(entries))
        allf = splits['train'] + splits['val'] + splits['test']
        self.assertEqual(3, len(allf))


class GateTest(unittest.TestCase):
    """V3.1 硬门禁必须能正确判定，不能因为空数据集就放行。"""

    def _report(self, pos=0, neg=0, annotated=0, feet=0):
        return {'units': dict(pos_instances=pos, neg_instances=neg,
                              frames_annotated=annotated,
                              frames_total=annotated, frames_unannotated=0,
                              pos_boxes=pos, neg_boxes=neg,
                              pos_missing_box=0, neg_missing_box=0),
                'counts': dict(feet_labeled=feet, multi_target_frames=0),
                'by_scene': {}, 'by_kind': {}}

    def test_empty_dataset_fails_gate(self):
        ok, gates = evalmod.check_gate(self._report(), {'train': ['a'], 'val': ['b'], 'test': ['c']})
        self.assertFalse(ok)
        failed = [g[0] for g in gates if not g[3]]
        self.assertIn('正样本 instances', failed)
        self.assertIn('负样本 instances', failed)

    def test_meeting_all_thresholds_passes(self):
        splits = {'train': ['a'], 'val': ['b'], 'test': ['c']}
        ok, gates = evalmod.check_gate(
            self._report(pos=170, neg=330, annotated=10, feet=10), splits)
        self.assertTrue(ok, [g for g in gates if not g[3]])

    def test_low_feet_coverage_fails(self):
        splits = {'train': ['a'], 'val': ['b'], 'test': ['c']}
        ok, gates = evalmod.check_gate(
            self._report(pos=170, neg=330, annotated=10, feet=5), splits)
        self.assertFalse(ok)
        self.assertTrue(any('脚底' in g[0] and not g[3] for g in gates))

    def test_empty_split_fails(self):
        ok, gates = evalmod.check_gate(
            self._report(pos=170, neg=330, annotated=10, feet=10),
            {'train': ['a'], 'val': [], 'test': ['c']})
        self.assertFalse(ok)
        self.assertTrue(any('划分' in g[0] and not g[3] for g in gates))


class RejectedDirTest(unittest.TestCase):
    """_rejected_* 目录必须被排除在标注流程外。"""

    def test_collect_frames_skips_rejected(self):
        sys.path.insert(0, str(ROOT / 'tools'))
        import annotate
        frames = annotate.collect_frames()
        for p in frames:
            with self.subTest(path=str(p)):
                self.assertFalse(
                    any(part.startswith('_rejected') for part in p.parts),
                    f'{p} 在 _rejected 目录里，不应被收集')

    def test_collect_frames_finds_real_frames(self):
        """工作区有帧时应该收集到；打包后没有 frames 目录也应合法返回空。

        打包规则刻意排除 dataset/frames（原始帧可重建、体积大），
        所以这个测试不能假设帧一定存在——否则从包里跑测试会失败。
        """
        sys.path.insert(0, str(ROOT / 'tools'))
        import annotate
        frames = annotate.collect_frames()
        base = ROOT / 'dataset' / 'frames'
        if base.is_dir():
            self.assertTrue(frames, '有 frames 目录时应该收集到帧')
        else:
            self.assertEqual([], frames, '没有 frames 目录时应返回空列表，不报错')

    def test_single_file_bypasses_dir_filter(self):
        sys.path.insert(0, str(ROOT / 'tools'))
        import annotate
        target = ROOT / 'dataset' / 'frames' / 'seed_2026-12-05' / 'world.png'
        if not target.is_file():
            self.skipTest('缺少 seed world.png')
        got = annotate.collect_frames(single=str(target))
        self.assertEqual([target], got)


class FrameDeltaTest(unittest.TestCase):
    """静止帧过滤的判定函数。"""

    def setUp(self):
        sys.path.insert(0, str(ROOT / 'tools'))
        import capture_dataset
        self.cd = capture_dataset

    def test_identical_frames_have_zero_delta(self):
        import numpy as np
        a = np.full((100, 100, 3), 128, dtype=np.uint8)
        self.assertAlmostEqual(0.0, self.cd.frame_delta(a, a.copy()))

    def test_no_previous_returns_max(self):
        import numpy as np
        a = np.zeros((10, 10, 3), dtype=np.uint8)
        self.assertEqual(255.0, self.cd.frame_delta(None, a))

    def test_shape_mismatch_returns_max(self):
        import numpy as np
        a = np.zeros((10, 10, 3), dtype=np.uint8)
        b = np.zeros((20, 20, 3), dtype=np.uint8)
        self.assertEqual(255.0, self.cd.frame_delta(a, b))

    def test_real_change_exceeds_threshold(self):
        import numpy as np
        a = np.zeros((100, 100, 3), dtype=np.uint8)
        b = np.full((100, 100, 3), 40, dtype=np.uint8)
        self.assertGreater(self.cd.frame_delta(a, b), 2.0)


class ProposalIsolationTest(unittest.TestCase):
    """预标注提案绝不能混进真值统计——否则就是用 A 评 A 的循环论证。"""

    def _labels(self, entry):
        return {'version': 1, 'images': [entry]}

    def test_proposal_without_timestamp_is_not_annotated(self):
        labels = self._labels(dict(
            file='a.png', width=960, height=540, scene='s',
            annotated_at=None,
            player=dict(feet=[480, 380], proposal=True),
            targets=[dict(id=1, kind='dust', bbox=[0, 0, 10, 10], proposal=True)],
            negatives=[]))
        rep = evalmod.evaluate(labels, {}, None, None)
        self.assertEqual(0, rep['units']['frames_annotated'])
        self.assertEqual(0, rep['units']['pos_instances'])

    def test_proposal_with_timestamp_still_not_annotated(self):
        """提案没审完就保存了 annotated_at，也必须按未标注处理。"""
        labels = self._labels(dict(
            file='a.png', width=960, height=540, scene='s',
            annotated_at='2026-12-05T00:00:00',
            player=dict(feet=[480, 380], proposal=True),
            targets=[dict(id=1, kind='dust', bbox=[0, 0, 10, 10], proposal=True)],
            negatives=[]))
        rep = evalmod.evaluate(labels, {}, None, None)
        self.assertEqual(0, rep['units']['frames_annotated'],
                         '带 proposal 标记的帧不算已标注')
        self.assertEqual(0, rep['units']['pos_instances'])

    def test_proposal_feet_not_counted_in_coverage(self):
        labels = self._labels(dict(
            file='a.png', width=960, height=540, scene='s',
            annotated_at=None,
            player=dict(feet=[480, 380], proposal=True),
            targets=[], negatives=[]))
        rep = evalmod.evaluate(labels, {}, None, None)
        self.assertEqual(0, rep['counts'].get('feet_labeled', 0))

    def test_accepted_proposal_becomes_real_annotation(self):
        """去掉 proposal 标记 + 写 annotated_at = 真标注。"""
        labels = self._labels(dict(
            file='a.png', width=960, height=540, scene='s',
            annotated_at='2026-12-05T00:00:00',
            player=dict(feet=[480, 380]),
            targets=[dict(id=1, kind='dust', bbox=[0, 0, 10, 10])],
            negatives=[]))
        rep = evalmod.evaluate(labels, {}, None, None)
        self.assertEqual(1, rep['units']['frames_annotated'])
        self.assertEqual(1, rep['units']['pos_instances'])
        self.assertEqual(1, rep['counts'].get('feet_labeled', 0))


class ToolCliTest(unittest.TestCase):
    """工具脚本必须能编译并响应 --help / 列表类参数。"""

    def _run(self, *args):
        py = sys.executable
        return subprocess.run([py] + list(args), cwd=str(ROOT),
                              capture_output=True, text=True, encoding='utf-8',
                              errors='replace', timeout=120)

    def test_tools_compile(self):
        for name in ('capture_dataset.py', 'annotate.py', 'eval.py',
                     'replay.py', 'seed_dataset.py'):
            with self.subTest(tool=name):
                r = self._run('-m', 'py_compile', f'tools/{name}')
                self.assertEqual(0, r.returncode, r.stderr)

    def test_capture_lists_scenes(self):
        r = self._run('tools/capture_dataset.py', '--list-scenes')
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn('shore_day', r.stdout)

    def test_annotate_lists_classes(self):
        r = self._run('tools/annotate.py', '--list-classes')
        self.assertEqual(0, r.returncode, r.stderr)
        for kind in ('dust', 'crystal', 'soul', 'flower_blue', 'rock_purple'):
            self.assertIn(kind, r.stdout)

    def test_eval_help_runs(self):
        r = self._run('tools/eval.py', '--help')
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn('--check-leak', r.stdout)


class DatasetFilesTest(unittest.TestCase):
    """数据集目录结构必须与 README 一致。"""

    def test_readme_exists(self):
        self.assertTrue((ROOT / 'dataset' / 'README.md').is_file())

    def test_labels_is_valid_json(self):
        path = ROOT / 'dataset' / 'labels.json'
        if not path.is_file():
            self.skipTest('还没有 labels.json')
        data = json.loads(path.read_text(encoding='utf-8'))
        self.assertIn('version', data)
        self.assertIn('images', data)

    def test_labels_are_utf8_without_bom(self):
        path = ROOT / 'dataset' / 'labels.json'
        if not path.is_file():
            self.skipTest('还没有 labels.json')
        self.assertNotEqual(b'\xef\xbb\xbf', path.read_bytes()[:3])

    def test_frame_resolutions_are_recorded(self):
        path = ROOT / 'dataset' / 'labels.json'
        if not path.is_file():
            self.skipTest('还没有 labels.json')
        data = json.loads(path.read_text(encoding='utf-8'))
        for e in data.get('images', []):
            with self.subTest(file=e.get('file')):
                self.assertIn(e.get('width'), (960, 1280, 1920, 2560))
                self.assertIn(e.get('height'), (540, 720, 1080, 1440))


if __name__ == '__main__':
    unittest.main(verbosity=2)
