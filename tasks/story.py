"""剧情/对话推进：识别对话框、选项、跳过按钮，按优先级推进，并带看门狗。

两类入口：
  StoryTrigger(TriggerTask) —— 挂后台，检测到对话框就推一下，没有就放过。
  StoryRun(BaseTask)        —— 一次性把当前剧情推到"需要玩家战斗/没有对话"为止。

状态机只有五个状态：
  ADVANCE  有对话框文字，按空格/F 推进
  CHOICE   出现 2 行以上可点选项，按优先级选，选不到取第一个
  SKIP     出现"跳过"，点掉并确认二次弹窗
  WAIT     没有对话框（加载、过场、战斗），什么都不做
  STUCK    连续多次推进画面签名不变，抛错交上层恢复
"""
import re

from ok import TriggerTask

from tasks.daily import DailyTask

DIALOGUE = dict(x=.10, y=.70, to_x=.90, to_y=.97)
CHOICES = dict(x=.30, y=.28, to_x=.78, to_y=.80)
SKIP_AREA = dict(x=.80, y=0, to_x=1, to_y=.14)
CONFIRM_AREA = dict(x=.30, y=.55, to_x=.75, to_y=.85)

SKIP = r'^跳过$|跳过剧情|跳过本段'
CONFIRM = r'^确认$|^确定$|^是$|^跳过$'
ADVANCE_KEYS = ('space', 'f')
STUCK_LIMIT = 12


def dialogue_signature(task):
    """对话区像素均值，用来判断"按了键但画面没变"。"""
    frame = task.executor.next_frame()
    height, width = frame.shape[:2]
    band = frame[int(height * .70):int(height * .97), int(width * .10):int(width * .90)]
    return round(float(band.mean()), 2)


def choice_rows(task):
    """选项按钮：对话框上方 2 行以上、等宽、短文本的堆叠。"""
    words = task.read(r'^[^\s]{2,24}$', **CHOICES)
    rows = {}
    for box in words:
        key = round(box.y / max(1, task.height * .035))
        rows.setdefault(key, []).append(box)
    # 同一行只保留最左的那个（选项文字可能被拆成多段）
    stacked = [min(group, key=lambda b: b.x) for group in rows.values() if len(group) == 1]
    return sorted(stacked, key=lambda b: b.y) if len(stacked) >= 2 else []


class StoryMixin:
    """给任意 DailyTask 子类加剧情推进能力。"""

    choice_priority = ()

    def story_state(self):
        if self.read(SKIP, **SKIP_AREA):
            return 'SKIP', None
        choices = choice_rows(self)
        if choices:
            return 'CHOICE', choices
        if self.read(r'^[\u4e00-\u9fff]{2,}$', **DIALOGUE):
            return 'ADVANCE', None
        return 'WAIT', None

    def click_skip(self):
        self.text(SKIP, wait=1, **SKIP_AREA)
        if self.read(CONFIRM, **CONFIRM_AREA):
            self.text(CONFIRM, wait=1.5, **CONFIRM_AREA)
        self.sleep(1)

    def pick_choice(self, choices):
        for pattern in self.choice_priority:
            for box in choices:
                if re.search(pattern, box.name):
                    self.tap(box, wait=1.2)
                    self.log_info(f'剧情选项命中 {pattern}: {box.name}')
                    return box.name
        first = choices[0]
        self.tap(first, wait=1.2)
        self.log_info(f'剧情选项取第一项: {first.name}')
        return first.name

    def advance(self):
        for key in ADVANCE_KEYS:
            self.send_key(key, down_time=.05, after_sleep=.32)
            if self.story_state()[0] != 'ADVANCE':
                return True
        return False

    def story_tick(self):
        """推进一帧剧情。返回是否做了动作。"""
        state, payload = self.story_state()
        if state == 'SKIP':
            self.click_skip()
            return True
        if state == 'CHOICE':
            self.pick_choice(payload)
            return True
        if state == 'ADVANCE':
            self.advance()
            return True
        return False

    def story_until_idle(self, max_ticks=400, idle_ticks=8):
        """一直推到连续 idle_ticks 帧都没有对话为止。"""
        signature, same, idle = None, 0, 0
        for tick in range(max_ticks):
            if not self.story_tick():
                idle += 1
                if idle >= idle_ticks:
                    self.log_info(f'剧情推进结束：{tick} 帧，最后 {idle} 帧无对话')
                    return True
                self.sleep(1)
                continue
            idle = 0
            current = dialogue_signature(self)
            same = same + 1 if current == signature else 0
            signature = current
            if same >= STUCK_LIMIT:
                self.evidence('story_stuck')
                raise AssertionError('剧情连续多帧画面未变化，可能卡在需要战斗或特殊交互')
        raise AssertionError(f'剧情推进超过 {max_ticks} 帧仍未结束')


class StoryTrigger(StoryMixin, DailyTask, TriggerTask):
    """后台触发器：只在检测到对话框/选项/跳过时动作一次。"""

    choice_priority = (r'^是$|^好$|^可以', )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '剧情自动推进（后台）'
        self.description = '检测到对话、选项或跳过按钮时自动推进；不影响其他任务'
        self.trigger_interval = 1.0
        self.default_config.update({'_enabled': False})
        self.config_description.update({
            '_enabled': '是否常驻推进剧情。推进主线时再打开。',
        })

    def run(self):
        if not self.world_visible():
            return False
        return self.story_tick()


class StoryRun(StoryMixin, DailyTask):
    """一次性：把当前剧情推到需要战斗或没有对话为止。"""

    choice_priority = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '过剧情：推进当前对话'
        self.description = '前台运行；自动推进对话与选项，遇战斗或特殊交互即停止并保留截图'

    def reset_to_start(self):
        # 不能复用 DailyTask.world()：它在识别不到 HUD 时会连按 Esc，
        # 那正好会把要推进的对话关掉。剧情任务只准备目录和截图能力。
        from datetime import datetime
        from pathlib import Path as _Path
        from tasks.daily import ROOT as _ROOT
        if not getattr(self, 'artifact_directory', None):
            self.artifact_directory = str(
                _ROOT / 'logs' / 'story' / datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
        _Path(self.artifact_directory).mkdir(parents=True, exist_ok=True)
        self.focus()

    def verify_start_state(self):
        # 大世界、对话中、选项界面都算合法起点；只有加载画面不合法。
        return self.world_visible() or self.story_state()[0] != 'WAIT'

    def run(self):
        assert self.verify_start_state(), '当前不是大世界或对话界面'
        self.story_until_idle()
        self.evidence('story_result')
