"""Claim the 500-point daily rewards after observing the required score."""
from tasks.inspect_wishes import Task as InspectTask

class Task(InspectTask):
    def run(self):
        if not self.read('每日灵感'):
            self.require('美鸭梨挖掘')
            self.tap(.552,.48,wait=3)
        self.text('^每日灵感$',wait=3)
        self.await_text('朝夕心愿')
        score=self.number(.91,.75,.96,.80)
        assert score>=500, f'积分只有{score}，尚未达到满奖'
        self.evidence('full_score')
        self.tap(.936,.248,wait=2)
        self.evidence('claim_result')
