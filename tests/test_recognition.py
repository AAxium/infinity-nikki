"""Real OCR regression fixtures: world recovery must reject other screens."""
import json
from copy import deepcopy
from pathlib import Path

from ok.test.TaskTestCase import TaskTestCase
from config import config
from tasks.daily import DailyTask

ROOT = Path(__file__).resolve().parents[1]
TEST_CONFIGS = ROOT.parent / 'work' / 'recognition-runtime' / 'configs'
TEST_CONFIGS.mkdir(parents=True, exist_ok=True)
(TEST_CONFIGS / 'Basic Options.json').write_text(json.dumps({
    'Create Desktop Shortcut': False, 'Create Start Menu Shortcut': False,
    'Enable MCP Server': False, 'Auto Resize Game Window': False}), encoding='utf-8')
SETTINGS = deepcopy(config)
SETTINGS.update(gui=None, windows=None, config_folder=str(TEST_CONFIGS))
SETTINGS['mcp']['enabled'] = False


class RecognitionTest(TaskTestCase):
    task_class = DailyTask
    config = SETTINGS

    def test_recovery_recognizes_only_world(self):
        self.set_image(str(ROOT / 'tests/images/world.png'))
        self.assertTrue(self.task.verify_start_state())
        for name in ('map', 'dig', 'photo'):
            with self.subTest(name=name):
                self.set_image(str(ROOT / 'tests/images' / (name + '.png')))
                self.assertFalse(self.task.verify_start_state())

    def test_running_dig_has_four_timers(self):
        self.set_image(str(ROOT / 'tests/images/dig.png'))
        self.assertEqual(4, len(self.task.read(r'\d{1,2}:\d{2}:\d{2}')))
