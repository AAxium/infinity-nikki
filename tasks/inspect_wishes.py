"""Read today's six wishes without claiming or spending resources."""
import json
from pathlib import Path
import cv2
from tasks.daily import DailyTask

class Task(DailyTask):
    def reset_to_start(self):
        self.focus()
        for _ in range(7):
            if self.read('^美鸭梨$'):
                return
            self.key('esc', wait=3)
        raise AssertionError('未能恢复美鸭梨菜单')

    def verify_start_state(self):
        return bool(self.read('^美鸭梨$'))

    def run(self):
        if not self.read('每日灵感'):
            self.require('美鸭梨挖掘')
            self.tap(.552,.48,wait=3)
        self.text('^每日灵感$', wait=3)
        self.await_text('朝夕心愿')
        records=[]
        for i, (x,y) in enumerate(((.145,.38),(.28,.55),(.426,.38),(.585,.37),(.70,.60),(.81,.36))):
            self.tap(x,y,wait=.8)
            frame=self.executor.next_frame()
            words=self.ocr(frame=frame,x=.18,y=.82,to_x=.85,to_y=.98)
            hsv=cv2.cvtColor(frame,cv2.COLOR_BGR2HSV)
            h,w=frame.shape[:2]
            roi=hsv[int(h*.87):int(h*.98),int(w*.75):int(w*.84)]
            green=int(cv2.countNonZero(cv2.inRange(roi,(35,80,60),(85,255,255))))
            record={'index':i+1,'text':' | '.join(b.name for b in words),'completed_green_pixels':green}
            records.append(record)
            cv2.imwrite(str(Path(self.artifact_directory)/f'wish-{i+1}.png'),frame)
            self.log_info('WISH '+json.dumps(record,ensure_ascii=False))
        (Path(self.artifact_directory)/'wishes.json').write_text(json.dumps(records,ensure_ascii=False,indent=2),encoding='utf-8')
        self.evidence('wishes_overview')
