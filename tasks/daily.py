"""Infinity Nikki daily routine, using only visible UI and ok-script input."""
import json
import re
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import cv2
from ok import BaseTask
from ok.device.interaction_methods.pynput import PynputInteraction

ROOT = Path(__file__).resolve().parents[1]


class DailyTask(BaseTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '清日常：挖掘、拍照、泡泡、心愿奖励'
        self.description = '前台运行；现有体力全部兑换泡泡，不补充体力。请先登录大世界。'
        self._prepared = False

    def read(self, pattern=None, **kwargs):
        return self.ocr(match=re.compile(pattern) if pattern else None, **kwargs)

    def require(self, pattern, message=None, **kwargs):
        boxes = self.read(pattern, **kwargs)
        assert boxes, message or '未识别到预期界面：' + pattern
        return boxes

    def await_text(self, pattern, timeout=40, **kwargs):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            boxes = self.read(pattern, **kwargs)
            if boxes:
                return boxes
            self.sleep(1)
        self.evidence('wait_failed')
        raise AssertionError('等待界面超时：' + pattern)

    def evidence(self, name):
        frame = self.executor.next_frame()
        folder = Path(self.artifact_directory)
        folder.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(folder / (name + '.png')), frame)
        boxes = self.ocr(frame=frame)
        (folder / (name + '.json')).write_text(json.dumps(
            [{'text': b.name, 'box': [b.x, b.y, b.width, b.height]} for b in boxes],
            ensure_ascii=False, indent=2), encoding='utf-8')
        self.log_info(name + ': ' + ' | '.join(b.name for b in boxes))
        return boxes

    def focus(self):
        window = self.executor.device_manager.hwnd_window
        if not window.is_foreground():
            assert window.bring_to_front(), 'Windows 阻止切回游戏，请单击暖暖窗口再重试'
        self.sleep(.3)
        assert window.is_foreground(), '游戏未在前台，已停止'

    @contextmanager
    def mouse(self):
        manager = self.executor.device_manager
        assert manager.hwnd_window.is_foreground(), '焦点已离开游戏，已停止输入'
        previous = manager.interaction
        manager.interaction = PynputInteraction(manager.capture_method, manager.hwnd_window)
        try:
            yield
        finally:
            manager.interaction = previous

    def tap(self, x, y=None, wait=1.5):
        with self.mouse():
            self.click(x, -1 if y is None else y, down_time=.12, after_sleep=wait)

    def text(self, pattern, wait=1.5, **kwargs):
        self.tap(self.require(pattern, **kwargs)[0], wait=wait)

    def key(self, key, wait=1.5):
        assert self.executor.device_manager.hwnd_window.is_foreground(), '焦点已离开游戏，已停止输入'
        self.send_key(key, down_time=.12, after_sleep=wait)

    def world(self):
        self.focus()
        for _ in range(7):
            if self.world_visible():
                return
            # Escape closes normal UI and reward previews; it does not confirm spending.
            self.key('esc')
        self.evidence('recovery_failed')
        raise AssertionError('无法恢复大世界；请关闭对话或进入游戏后重试')

    def reset_to_start(self):
        if not getattr(self, 'artifact_directory', None):
            self.artifact_directory = str(ROOT / 'logs' / 'daily' / datetime.now().strftime('%Y%m%d-%H%M%S'))
        self.world()
        self._prepared = True

    def verify_start_state(self):
        return self.world_visible()

    def world_visible(self):
        return bool(self.read('无限之心|CapsLock', x=.68, y=0, to_x=1, to_y=.24))

    def pearpal(self, page=1):
        self.world()
        self.key('esc')
        self.await_text('每日灵感|美鸭梨挖掘', timeout=12)
        if self.read('每日灵感'):
            if page == 1:
                self.tap(.048, .48)
        elif self.read('美鸭梨挖掘'):
            if page == 2:
                self.tap(.552, .48)
        else:
            self.evidence('unknown_pearpal')
            raise AssertionError('美鸭梨菜单布局未识别')
        self.await_text('美鸭梨挖掘' if page == 1 else '每日灵感', timeout=12)

    def open_wishes(self):
        self.pearpal(2)
        self.text('^每日灵感$', wait=3)
        self.await_text('朝夕心愿')

    def dig(self):
        self.pearpal()
        self.text('美鸭梨挖掘', wait=3)
        self.require('挖掘队列')
        if len(self.read(r'\d{1,2}:\d{2}:\d{2}')) >= 4:
            self.log_info('挖掘：4 个队列仍在进行')
            self.evidence('dig_running')
            return
        self.tap(.946, .709, wait=2)
        self.require('挖掘产出')
        self.text('再次挖掘', wait=3)
        self.require('挖掘队列')
        assert len(self.read(r'\d{1,2}:\d{2}:\d{2}')) >= 4, '未确认4个挖掘倒计时'
        self.evidence('dig_redeployed')

    def photo(self):
        self.world()
        self.key('p', wait=2)
        self.require('大喵相机')
        self.tap(.938, .5, wait=3)
        self.require('编辑照片|趣拼海报|照片已保存')
        self.evidence('photo_saved')
        self.world()

    def run(self):
        try:
            if not self._prepared:
                self.artifact_directory = str(ROOT / 'logs' / 'daily' / datetime.now().strftime('%Y%m%d-%H%M%S'))
                self.reset_to_start()
                assert self.verify_start_state(), '大世界验证失败'
            plan = json.loads((ROOT / 'daily_plan.json').read_text(encoding='utf-8'))
            if plan.get('starlight', True):
                from tasks.starlight import run_starlight
                star_report = run_starlight(self)
                self.info['星海已领奖励'] = star_report['rewards_top_to_bottom'].count('claimed')
            self.dig()
            self.photo()
            self.exchange_bubbles()
            self.claim_wishes()
            self.world()
            self.evidence('daily_complete')
            self.log_info('日常运行结束，星海已领 {} 档'.format(self.info.get('星海已领奖励', 0)), notify=True)
        except Exception:
            self.evidence('daily_failed')
            raise
        finally:
            self._prepared = False

    def exchange_bubbles(self):
        self.world()
        self.key('m', wait=2)
        self.await_text('^地图$')
        energy = self.energy()
        if energy < 10:
            self.evidence('energy_under_10')
            self.key('esc')
            return
        self.open_wishes()
        self.text('^朝夕心愿$', x=.23, y=0, to_x=.60, to_y=.10)
        for x, y in ((.28, .55), (.585, .37), (.70, .60), (.426, .38), (.81, .36)):
            self.tap(x, y, wait=.8)
            if (self.read('活跃能量|素材激化幻境', x=.26, y=.82, to_x=.86, to_y=.92)
                    and self.read('^立即前往$', x=.68, y=.87, to_x=.91, to_y=.99)):
                self.text('^立即前往$', wait=2)
                break
        else:
            self.world()
            self.key('m', wait=2)
            self.await_text('^地图$')
            self.tap(.154, .882, wait=3)
        self.await_text('^幻境挑战$')
        self.text('^素材激化幻境$', wait=2)
        self.require('^素材激化幻境$')
        self.text('^前往$', wait=3)
        self.await_text('无限之心', timeout=70, x=.68, y=0, to_x=1, to_y=.22)
        for _ in range(3):
            if self.read('打开素材激化台'):
                break
            self.send_key('w', down_time=1, after_sleep=1)
        self.require('打开素材激化台')
        self.key('f', wait=3)
        self.await_text('选择产物')
        self.text('^闪亮泡泡$', wait=2)
        self.await_text('预计获得')
        for _ in range(2):
            before = self.energy()
            if before < 10:
                break
            bubble_before = self.bubbles()
            # Only consider abundant stacks; the quantity dialog must identify
            # the allowed material before any selection is confirmed.
            candidates = [b for b in self.read(r'^\d+$', x=0, y=.18, to_x=.53, to_y=.85)
                          if b.name.isdigit() and int(b.name) >= before // 10 + 100]
            candidates.sort(key=lambda b: int(b.name), reverse=True)
            selected = False
            for candidate in candidates[:8]:
                self.tap(candidate, wait=1)
                self.await_text('选择材料', x=.28, y=.25, to_x=.72, to_y=.73)
                if self.read('请选择放入珠链蝶的数量', x=.35, y=.34, to_x=.65, to_y=.42):
                    selected = True
                    break
                self.key('esc')
            assert selected, '未找到库存充足的珠链蝶；停止体力兑换'
            self.tap(.584, .435, wait=1)
            quantity = self.number(.47, .41, .53, .46)
            assert quantity == before // 10, '最大数量与现有体力不符；停止确认'
            self.text('^确认$', wait=1)
            self.require('^闪亮泡泡$', x=.70, y=.20, to_x=.88, to_y=.32)
            self.evidence('bubbles_before_exchange')
            self.text('^激化材料$', wait=2)
            self.await_text('恭喜获得', timeout=60, x=.35, y=.17, to_x=.65, to_y=.34)
            self.evidence('bubbles_reward')
            self.key('f')
            if self.read('恭喜获得'):
                self.await_text('空白区域继续', timeout=15, x=.7, y=.88, to_x=1, to_y=1)
                self.tap(.52, .82)
            self.await_text('预计获得')
            after = self.energy()
            assert after < 10 and after < before, '未确认体力已消耗至不足10点'
            bubble_after = self.bubbles()
            assert bubble_after > bubble_before, '未确认闪亮泡泡库存增长'
            self.evidence('bubbles_exchanged')
            self.info['体力消耗'] = quantity * 10
            self.info['泡泡增加'] = bubble_after - bubble_before
            result = dict(energy_before=before, energy_after=after, energy_spent=quantity * 10,
                          material='珠链蝶', quantity=quantity, bubbles_before=bubble_before,
                          bubbles_after=bubble_after, bubbles_gained=bubble_after - bubble_before)
            (Path(self.artifact_directory) / 'exchange.json').write_text(
                json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
            break
        self.world()
        self.key('backspace', wait=4)
        self.await_text('无限之心', timeout=70, x=.68, y=0, to_x=1, to_y=.22)

    def number(self, x, y, to_x, to_y):
        boxes = self.read(r'^\d+$', x=x, y=y, to_x=to_x, to_y=to_y)
        assert len(boxes) == 1 and boxes[0].name.isdigit(), '数值识别不唯一，已停止'
        return int(boxes[0].name)

    def energy(self):
        boxes = self.read(r'\d+/350', x=.875, y=0, to_x=.97, to_y=.075)
        assert len(boxes) == 1, '活跃能量识别失败'
        return int(re.search(r'(\d+)/350', boxes[0].name).group(1))

    def bubbles(self):
        return self.number(.806, 0, .863, .075)

    def claim_wishes(self):
        from tasks.starlight import reward_states
        self.open_wishes()
        self.text('^朝夕心愿$')
        score = self.number(.91, .75, .96, .80)
        rows = (268, 373, 479, 584, 689)
        states = reward_states(self.executor.next_frame(), rows)
        available = [i for i, state in enumerate(states) if state == 'available']
        if available:
            self.tap(.936, rows[min(available)] / 1080)
            self.await_text('恭喜获得', timeout=12)
            self.evidence('wishes_reward')
            self.key('f')
            self.await_text('^朝夕心愿$')
            states = reward_states(self.executor.next_frame(), rows)
        self.info['朝夕心愿积分'] = score
        self.evidence('wishes_result')
        assert score >= 500 and states == ['claimed'] * 5, f'朝夕心愿 {score} 分，五档奖励尚未全部确认'


class Task(DailyTask):
    """The permanent implementation is also directly executable through MCP."""
    pass
