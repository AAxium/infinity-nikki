import unittest
from tasks.planner import fastest_plan


class PlannerTest(unittest.TestCase):
    def test_overlapping_energy_credit_is_counted_once(self):
        actions = [dict(name='扫荡', seconds=20, covers=['boss','energy'], energy=40),
                   dict(name='泡泡', seconds=30, covers=['energy'])]
        plans = fastest_plan({'boss':200,'energy':200},100,actions,mandatory=['泡泡'])
        self.assertEqual(500, plans[0]['score'])
        self.assertEqual(['扫荡','泡泡'], plans[0]['actions'])

    def test_fastest_combination_can_differ_from_highest_points(self):
        actions = [dict(name='小游戏',seconds=180,covers=['game']),
                   dict(name='拍照',seconds=10,covers=['photo']),
                   dict(name='挖掘',seconds=15,covers=['dig'])]
        best = fastest_plan({'game':200,'photo':100,'dig':100},300,actions)[0]
        self.assertEqual(['拍照','挖掘'],best['actions'])

    def test_unaffordable_sweep_is_excluded(self):
        actions = [dict(name='扫荡',seconds=5,covers=['boss'],energy=40)]
        self.assertEqual([],fastest_plan({'boss':200},300,actions,energy=39))
