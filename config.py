from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
config = {
    'version': '0.1.0',
    'gui_title': '无限暖暖日常助手 · ok-script',
    'game_name': '无限暖暖',
    'gui': {'type': 'qt'},
    'debug': False,
    'config_folder': str(ROOT / 'configs'),
    'screenshots_folder': str(ROOT / 'screenshots'),
    'windows': {
        'exe': ['X6Game-Win64-Shipping.exe'],
        'title': re.compile(r'^无限暖暖\s*$'),
        'hwnd_class': 'UnrealWindow',
        'capture_method': ['ForegroundBitBlt'],
        # 无限暖暖屏蔽 PostMessage 注入（实测返回 Access Denied），
        # 只能用 Pynput 走前台真实键鼠；游戏必须在前台且不被遮挡。
        'interaction': 'Pynput',
        'start_exe': False,
    },
    'onetime_tasks': [
        ('tasks.daily', 'Task'),
        ('tasks.starlight', 'Task'),
        ('tasks.stardust', 'Task'),
        ('tasks.stardust_route', 'Task'),
        ('tasks.route_runner', 'RouteRunner'),
        ('tasks.story', 'StoryRun'),
        ('tasks.calibrate', 'CalibrateMap'),
    ],
    'trigger_tasks': [('tasks.story', 'StoryTrigger')],
    'ocr': {'default': {'lib': 'onnxocr', 'params': {'use_openvino': False, 'use_npu': False}}},
    'mcp': {
        'enabled': False,
        'port': 0,
        'artifact_directory': str(ROOT / 'logs' / 'mcp'),
    },
}
