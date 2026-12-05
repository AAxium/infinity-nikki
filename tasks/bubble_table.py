"""Prepare the visibly entered material realm's exchange table."""
from tasks.daily import DailyTask

class Task(DailyTask):
    def reset_to_start(self):
        self.focus()
        self.await_text('无限之心|暂无追踪|打开素材激化台',timeout=70)

    def verify_start_state(self):
        return bool(self.read('无限之心|暂无追踪|打开素材激化台'))

    def run(self):
        for _ in range(3):
            if self.read('打开素材激化台'):
                break
            self.send_key('w',down_time=1,after_sleep=1)
        self.require('打开素材激化台')
        self.key('f',wait=3)
        self.await_text('选择产物')
        self.text('^闪亮泡泡$',wait=2)
        self.require('预计获得')
        self.evidence('bubble_inventory')
