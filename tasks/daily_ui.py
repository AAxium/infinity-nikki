"""日常界面的实测坐标与导航（2026-12-03 校准）。

本模块把实机测到的按键、坐标、界面判据集中在一处，
避免散落在各任务里导致不一致。

实测按键映射（游戏当前版本）：
  M          -> 星海地图（再按一次关闭）
  Tab        -> 回大世界
  Esc        -> **美鸭梨主菜单**；在子界面里是逐层返回
  F          -> 交互/确认
  X          -> 技能/召唤
  CapsLock   -> 折叠/展开顶部图标栏（**不是**菜单键）

界面层级（重要）：
  大世界 --Esc--> 美鸭梨菜单 --点「美鸭梨挖掘」--> 挖掘界面
  挖掘界面 --Esc--> 美鸭梨菜单 --Esc--> 大世界

2026-12-04 更正（推翻了 12-03 的结论）：
  12-03 曾把菜单键从 Esc 改成 CapsLock，那是错的，正是「美鸭梨打不开」的根因。
  证据来自 HUD 实机截图 tests/images/world.png 的键位标签本身：
    * 左上角美鸭梨吉祥物图标下方的键位标签是 `ESC`
    * 右侧 `<<` 折叠箭头下方的键位标签才是 `CapsLock`
  所以 CapsLock 只是折叠顶部图标栏，连按 8 次画面状态当然是 world，
  与「按键没送到」无关。diag_keys.py 当年「成功过一次」是误判。
  tasks/daily.py 的 pearpal() 原本就用 esc，是**对的**，不要改成 CapsLock。

挖掘界面右上角 X 点击无效（1714,22 实测落在空白处），用 Esc 更可靠。
"""
import time

# 界面判据（OCR 关键字）
WORLD_KEYS = ('CapsLock', '心誓', '失控的变奏曲', 'L.Shift')
MAP_KEYS = ('地图', '标记点筛选', '创建标记点')
PEARPAL_KEYS = ('美鸭梨', '搭配师课题', '美鸭梨挖掘')
DIG_KEYS = ('挖掘队列', '选择物资', '采集物资')


def classify(texts):
    """根据 OCR 文字判断当前界面。"""
    joined = ' '.join(texts) if isinstance(texts, (list, tuple)) else str(texts)
    if any(k in joined for k in DIG_KEYS):
        return 'dig'
    if any(k in joined for k in MAP_KEYS):
        return 'map'
    if any(k in joined for k in PEARPAL_KEYS):
        return 'pearpal'
    if any(k in joined for k in WORLD_KEYS):
        return 'world'
    return 'unknown'


# 实测像素坐标（1920x1080 基准），使用时按实际分辨率换算
COORDS = {
    'pearpal_close': (1714, 22),      # 美鸭梨主界面右上角 X（未实测命中，优先用 Esc）
    'dig_close': (1714, 22),          # 挖掘界面右上角 X（实测落在空白处，别用，用 Esc）
    'pearpal_dig_entry': (930, 570),  # 「美鸭梨挖掘」按钮中心
    'dig_button': (1210, 964),        # 挖掘界面底部「挖掘」按钮（由 dig.png 轮廓实测）
    'map_close': (60, 30),            # 地图左上角「地图」标题区
}


def to_rel(point, width=1920, height=1080):
    """像素坐标 -> 相对坐标（0-1）。"""
    return (point[0] / width, point[1] / height)


class DailyUI:
    """把界面操作封装成方法，供任务复用。

    可以接受两种宿主：
      * ok-script 的 BaseTask 实例（有 ocr/click_relative/send_key/width/height）
      * 轻量适配器（见 DeviceUI），直接包 DeviceManager，便于诊断脚本使用
    """

    def __init__(self, task):
        self.task = task

    # ---------- 基础 ----------

    def read(self, frame=None):
        if frame is not None:
            return self.task.ocr(frame=frame)
        return self.task.ocr()

    def texts(self, frame=None):
        boxes = self.read(frame)
        return [getattr(b, 'name', b) for b in boxes]

    def state(self, frame=None):
        return classify(self.texts(frame))

    def tap_px(self, point, wait=1.5, down_time=0.18):
        """按 1920x1080 基准的像素坐标点击。

        down_time 显式传给底层 click：PynputInteraction.click 的默认值是 0.01s，
        对游戏 UI 按钮太短，容易点不动。0.18s 接近人类点击。
        """
        rx, ry = to_rel(point, self.task.width, self.task.height)
        self.task.click_relative(rx, ry, after_sleep=wait, down_time=down_time)

    def key(self, name, wait=1.5):
        """发按键。

        PynputInteraction.send_key 第一行检查 clickable()，
        而 clickable() 依赖 hwnd_window.is_foreground()。
        游戏一旦失焦，按键会**静默失败**（不报错），
        所以每次按键前都要确认前台，否则后面全是空操作。
        """
        self.ensure_foreground()
        self.task.send_key(name, down_time=0.12, after_sleep=wait)

    def ensure_foreground(self, tries=3):
        """确保游戏在前台。返回是否成功。"""
        w = getattr(self.task, 'hwnd_window', None)
        if w is None:
            return True
        for _ in range(tries):
            try:
                if w.is_foreground():
                    return True
                if w.bring_to_front():
                    time.sleep(0.35)
                    if w.is_foreground():
                        return True
            except Exception:
                pass
            time.sleep(0.25)
        self.log('ensure_foreground: 无法把游戏切到前台')
        return False

    def log(self, msg):
        try:
            self.task.log_info(msg)
        except Exception:
            print(msg, flush=True)

    # ---------- 界面切换 ----------

    def to_world(self, attempts=8):
        """回到大世界。按层级逐层 Esc 返回，Tab 兜底。

        实测层级：挖掘界面 --Esc--> 美鸭梨菜单 --Esc--> 大世界
        按键响应不稳定，每层都要重试。
        """
        for i in range(attempts):
            st = self.state()
            if st == 'world':
                return True
            self.log(f'to_world: 当前 {st}，第 {i + 1} 次尝试')
            if st in ('dig', 'pearpal'):
                self.key('esc', wait=1.5)
            elif st == 'map':
                self.key('m', wait=1.5)
            else:
                self.key('tab', wait=1.5)
        # 最后用 Tab 强退
        for _ in range(3):
            if self.state() == 'world':
                return True
            self.key('tab', wait=1.6)
        return self.state() == 'world'

    def _press_until(self, key, target_states, retries=8, wait=1.4):
        """按同一个键直到进入目标状态。

        实测：游戏对单次按键的响应不稳定（同一键可能前几次无效），
        必须重试到状态真的变化为止，不能按 1 次就判断。
        """
        if isinstance(target_states, str):
            target_states = (target_states,)
        for i in range(retries):
            st = self.state()
            if st in target_states:
                return True
            self.key(key, wait=wait)
            st = self.state()
            if st in target_states:
                return True
            self.log(f'  {key} 第 {i + 1} 次未生效（{st}）')
        return False

    def open_pearpal(self, retries=8):
        """打开美鸭梨菜单（实测用 Esc，需重试）。

        Esc 只在大世界有效；如果在地图/其他界面会一直失败，
        所以先回大世界再按。

        注意：不要改成 CapsLock。CapsLock 是折叠顶部图标栏的键，
        按它永远不会进菜单（2026-12-04 用 HUD 截图键位标签确认）。
        """
        st = self.state()
        if st in ('pearpal', 'dig'):
            return True
        if st != 'world':
            self.to_world()
        return self._press_until('esc', ('pearpal', 'dig'), retries=retries)

    def close_pearpal(self):
        """关闭美鸭梨菜单（Esc 逐层返回）。"""
        if self.state() not in ('pearpal', 'dig'):
            return True
        for _ in range(3):
            if self.state() == 'world':
                break
            self.key('esc', wait=1.6)
        return self.state() == 'world'

    def open_map(self, retries=8):
        """打开星海地图（实测用 M，需重试）。

        M 只在大世界有效，其他界面先退回。
        """
        if self.state() == 'map':
            return True
        if self.state() != 'world':
            self.to_world()
        return self._press_until('m', ('map',), retries=retries)

    def close_map(self, retries=6):
        """关闭地图。M 可切换，Tab 兜底。"""
        if self.state() != 'map':
            return True
        if self._press_until('m', ('world', 'pearpal'), retries=retries):
            return True
        self.key('tab', wait=1.8)
        return self.state() != 'map'

    # ---------- 挖掘 ----------

    def open_dig(self):
        """从大世界进入挖掘界面。"""
        if not self.open_pearpal():
            return False
        self.tap_px(COORDS['pearpal_dig_entry'], wait=2.5)
        return self.state() == 'dig'

    def dig_status(self):
        """读挖掘状态：队列数、倒计时、采集物资。"""
        import re
        texts = self.texts()
        joined = ' | '.join(texts)
        queues = re.search(r'挖掘队列[（(](\d+)/(\d+)[）)]', joined)
        timers = re.findall(r'\d{1,2}:\d{2}:\d{2}', joined)
        goods = re.search(r'采集物资[：:]\s*(\d+)/(\d+)', joined)
        return dict(
            queues_full=bool(queues and queues.group(1) == queues.group(2)),
            queues=(int(queues.group(1)), int(queues.group(2))) if queues else None,
            running_timers=len(timers),
            timers=timers[:4],
            goods=(int(goods.group(1)), int(goods.group(2))) if goods else None,
        )

    def redeploy(self):
        """队列空了就重新挖。"""
        st = self.dig_status()
        if st['queues_full']:
            self.log('挖掘队列已满，跳过')
            return True
        self.tap_px(COORDS['dig_button'], wait=3.0)
        after = self.dig_status()
        return after['queues_full']


class DeviceUI:
    """轻量适配器：直接包 DeviceManager，供诊断脚本使用。

    不构造 BaseTask（那会拉起整套 TaskExecutor，慢且容易卡），
    只实现 DailyUI 需要的四个接口。
    """

    def __init__(self, device_manager, ocr_lib):
        self.dm = device_manager
        self.cap = device_manager.capture_method
        self.inter = device_manager.interaction
        self.hwnd_window = device_manager.hwnd_window
        self._ocr = ocr_lib

    @property
    def width(self):
        return self.cap.width or 1920

    @property
    def height(self):
        return self.cap.height or 1080

    def ocr(self, frame=None):
        """返回带 name 属性的轻量对象列表。"""
        if frame is None:
            frame = self.cap.get_frame()
        if frame is None:
            return []
        raw = self._ocr.ocr(frame)
        out = []

        class _Box:
            __slots__ = ('name', 'x', 'y', 'width', 'height', 'confidence')

            def __init__(self, name, x, y, w, h, conf):
                self.name = name
                self.x = x
                self.y = y
                self.width = w
                self.height = h
                self.confidence = conf

        def walk(node):
            if isinstance(node, (list, tuple)):
                if (len(node) == 2 and isinstance(node[1], (list, tuple))
                        and len(node[1]) == 2 and isinstance(node[1][0], str)):
                    box, (text, score) = node
                    xs = [p[0] for p in box]
                    ys = [p[1] for p in box]
                    out.append(_Box(text, int(min(xs)), int(min(ys)),
                                    int(max(xs) - min(xs)), int(max(ys) - min(ys)),
                                    float(score)))
                    return
                for child in node:
                    walk(child)

        walk(raw)
        return out

    def click_relative(self, rx, ry, after_sleep=1.5, down_time=0.18):
        self.inter.click(int(rx * self.width), int(ry * self.height), down_time=down_time)
        time.sleep(after_sleep)

    def send_key(self, name, down_time=0.12, after_sleep=1.5):
        """发按键；Pynput 在非前台时会静默失败，所以先确认前台。

        down_time 必须往下传：PynputInteraction.send_key 的默认值是 0.01s，
        对游戏而言太短，按下-抬起几乎同帧，常常被判为「没按」。
        以前这里收了 down_time 却没传，等于所有按键都在用 0.01s。
        """
        w = self.hwnd_window
        for _ in range(3):
            try:
                if w.is_foreground():
                    break
                w.bring_to_front()
                time.sleep(0.3)
            except Exception:
                time.sleep(0.2)
        if not w.is_foreground():
            print('send_key: 游戏不在前台，按键可能无效', flush=True)
        self.inter.send_key(name, down_time=down_time)
        time.sleep(after_sleep)

    def log_info(self, msg):
        print(msg, flush=True)

    def frame(self):
        return self.cap.get_frame()
