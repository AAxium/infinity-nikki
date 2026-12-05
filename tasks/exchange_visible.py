"""Exchange bubbles from the already verified visible material table."""
import json
from pathlib import Path
from tasks.daily import DailyTask

class Task(DailyTask):
    def reset_to_start(self):
        self.focus()
        self.require('^素材激化$')
        self.require('^闪亮泡泡$')
        self.require('预计获得')

    def verify_start_state(self):
        return bool(self.read('预计获得')) and bool(self.read('^闪亮泡泡$'))

    def run(self):
        before_energy=self.energy()
        before_bubbles=self.bubbles()
        assert before_energy>=10
        self.tap(.326,.64,wait=1)
        self.require('请选择放入珠链蝶的数量')
        self.tap(.584,.435,wait=.5)
        quantity=self.number(.47,.41,.53,.46)
        assert 0<quantity<=self.energy()//10
        self.evidence('confirmed_quantity')
        self.text('^确认$',wait=1)
        self.require('^闪亮泡泡$')
        self.text('^激化材料$',wait=2)
        self.await_text('恭喜获得',timeout=70,x=.35,y=.17,to_x=.65,to_y=.34)
        self.evidence('bubble_reward')
        self.key('f')
        self.await_text('预计获得')
        after_energy=self.energy()
        after_bubbles=self.bubbles()
        assert after_bubbles>before_bubbles and after_energy<before_energy
        result=dict(energy_before=before_energy,energy_after=after_energy,
                    material='珠链蝶',quantity=quantity,energy_spent=quantity*10,
                    bubbles_before=before_bubbles,bubbles_after=after_bubbles,
                    bubbles_gained=after_bubbles-before_bubbles)
        (Path(self.artifact_directory)/'exchange.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
        self.evidence('exchange_done')
