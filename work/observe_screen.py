"""观测当前游戏界面：截屏 + OCR，不改任何状态。

用途：确认游戏停在哪一屏（大世界 / 登录 / 菜单 / 对话），为后续任务选择起点。
"""
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
from ok import BaseTask  # noqa: E402


class Task(BaseTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = '观测当前界面'
        self.description = '截屏并 OCR 全屏，判断游戏当前所处界面'

    def reset_to_start(self):
        # 只观测，不改状态
        if not getattr(self, 'artifact_directory', None):
            self.artifact_directory = str(
                ROOT / 'logs' / 'observe' / datetime.now().strftime('%Y%m%d-%H%M%S'))
        Path(self.artifact_directory).mkdir(parents=True, exist_ok=True)

    def verify_start_state(self):
        return True

    def run(self):
        folder = Path(self.artifact_directory)
        frame = self.executor.next_frame()
        assert frame is not None, '拿不到画面'
        h, w = frame.shape[:2]
        cv2.imwrite(str(folder / 'screen.png'), frame)
        self.log_info(f'画面 {w}x{h}')

        words = self.ocr(frame=frame)
        self.log_info(f'OCR 命中 {len(words)} 段')
        lines = sorted(words, key=lambda b: (round(b.y / 20), b.x))
        text = ' | '.join(b.name.strip() for b in lines if b.name.strip())
        self.log_info('全文: ' + text)
        (folder / 'ocr.json').write_text(json.dumps(
            [{'text': b.name, 'x': b.x, 'y': b.y, 'w': b.width, 'h': b.height} for b in lines],
            ensure_ascii=False, indent=2), encoding='utf-8')

        # 界面判据
        keys = {
            '大世界HUD': ['无限之心', 'CapsLock', '暂无追踪中的任务'],
            '地图': ['地图切换', '标记点筛选', '选择标记点'],
            '星海面板': ['星海拾光', '星光小铺', '每日灵感'],
            '美鸭梨菜单': ['美鸭梨挖掘', '每日灵感'],
            '登录': ['开始游戏', '登录', '用户协议'],
        }
        hits = {name: [k for k in ks if any(k in (b.name or '') for b in words)]
                for name, ks in keys.items()}
        hits = {k: v for k, v in hits.items() if v}
        self.log_info('界面判据: ' + json.dumps(hits, ensure_ascii=False))
        return hits
