"""任务控制 API 的测试：契约、安全边界、状态机。

不启动真实任务（那需要游戏和提权），只验证接口与守卫逻辑。
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from console import control  # noqa: E402


class AvailableTasksTest(unittest.TestCase):
    def test_lists_registered_tasks_only(self):
        from config import config
        registered = set()
        for key in ('onetime_tasks', 'trigger_tasks'):
            for module_name, cls_name in config.get(key, []):
                registered.add(f'{module_name}.{cls_name}')
        listed = {t['id'] for t in control.available_tasks()}
        self.assertEqual(registered, listed)

    def test_every_task_has_label_and_kind(self):
        for task in control.available_tasks():
            self.assertTrue(task['label'], task['id'])
            self.assertIn(task['kind'], ('onetime', 'trigger'), task['id'])

    def test_trigger_tasks_flagged(self):
        triggers = [t for t in control.available_tasks() if t['kind'] == 'trigger']
        self.assertTrue(triggers, '至少应有一个触发器任务')


class StartGuardTest(unittest.TestCase):
    """start() 的拒绝路径——不实际启动任务。"""

    def test_rejects_unregistered_task(self):
        ok, message, _ = control.start('os.system')
        self.assertFalse(ok)
        self.assertIn('未注册', message)

    def test_rejects_arbitrary_path(self):
        for evil in ('../../config.py', 'C:/Windows/System32/cmd.exe',
                     'work/elevated_worker.py', ''):
            ok, message, _ = control.start(evil)
            self.assertFalse(ok, evil)

    def test_rejects_empty(self):
        ok, message, _ = control.start('')
        self.assertFalse(ok)


class StateMachineTest(unittest.TestCase):
    def setUp(self):
        self.backup = None
        if control.STATE_FILE.exists():
            self.backup = control.STATE_FILE.read_text(encoding='utf-8')
        control.STATE_FILE.unlink(missing_ok=True)

    def tearDown(self):
        if self.backup is not None:
            control.STATE_FILE.write_text(self.backup, encoding='utf-8')
        else:
            control.STATE_FILE.unlink(missing_ok=True)

    def test_idle_when_no_state(self):
        self.assertEqual('idle', control.current()['status'])

    def test_roundtrip_state(self):
        control._write_state(dict(status='succeeded', task_id='tasks.starlight.Task'))
        state = control.current()
        self.assertEqual('succeeded', state['status'])
        self.assertEqual('tasks.starlight.Task', state['task_id'])

    def test_stop_without_running_task(self):
        ok, message, _ = control.stop()
        self.assertFalse(ok)
        self.assertIn('没有找到', message)


class LogTailTest(unittest.TestCase):
    def test_missing_nonce_returns_empty(self):
        self.assertEqual('', control.log_tail('nonexistent'))
        self.assertEqual('', control.log_tail(None))


class EndpointTest(unittest.TestCase):
    """走真实 HTTP（Starlette TestClient），验证路由与 CSRF 守卫。"""

    @classmethod
    def setUpClass(cls):
        try:
            from starlette.testclient import TestClient
        except Exception as exc:
            raise unittest.SkipTest(f'TestClient 不可用: {exc}')
        from console.server import app
        cls.client = TestClient(app)

    def test_tasks_endpoint(self):
        res = self.client.get('/api/tasks')
        self.assertEqual(200, res.status_code)
        data = res.json()
        for key in ('tasks', 'state', 'plan_task_ready', 'game_running'):
            self.assertIn(key, data)
        self.assertIsInstance(data['tasks'], list)

    def test_start_requires_csrf_header(self):
        res = self.client.post('/api/tasks/start',
                               json={'task_id': 'tasks.starlight.Task'})
        self.assertEqual(403, res.status_code)

    def test_stop_requires_csrf_header(self):
        res = self.client.post('/api/tasks/stop')
        self.assertEqual(403, res.status_code)

    def test_start_rejects_bad_body(self):
        res = self.client.post('/api/tasks/start',
                               content=b'not json',
                               headers={'X-Console': '1',
                                        'Content-Type': 'application/json'})
        self.assertEqual(400, res.status_code)

    def test_start_rejects_unregistered_with_header(self):
        res = self.client.post('/api/tasks/start',
                               json={'task_id': 'os.system'},
                               headers={'X-Console': '1'})
        self.assertEqual(400, res.status_code)
        self.assertFalse(res.json()['ok'])

    def test_status_endpoint(self):
        res = self.client.get('/api/tasks/status')
        self.assertEqual(200, res.status_code)
        self.assertIn('state', res.json())
        self.assertIn('log', res.json())


class StaticGuardTest(unittest.TestCase):
    """前端产物里必须存在的开关元素与安全头。"""

    def setUp(self):
        self.html = (ROOT / 'console' / 'static' / 'index.html').read_text(encoding='utf-8')
        self.js = (ROOT / 'console' / 'static' / 'app.js').read_text(encoding='utf-8')

    def test_control_mount_points(self):
        # 新界面：行动卡容器、状态徽章、日志区
        for anchor in ('actionBody', 'statusBadge', 'taskLog'):
            self.assertIn(f'id="{anchor}"', self.html, anchor)

    def test_buttons_present(self):
        # 启动/停止按钮由 JS 按状态动态渲染
        self.assertIn('btnStart', self.js)
        self.assertIn('btnStop', self.js)
        self.assertIn('startTask', self.js)
        self.assertIn('stopTask', self.js)

    def test_csrf_header_sent(self):
        self.assertIn("'X-Console': '1'", self.js)

    def test_no_emoji_icons(self):
        import re
        emoji = re.compile('[\U0001F300-\U0001FAFF\u2600-\u27BF]')
        self.assertIsNone(emoji.search(self.html))
        self.assertIsNone(emoji.search(self.js))

    def test_task_state_labels_are_chinese(self):
        # 状态一律用中文，不暴露 status 原始值
        for label in ('待命', '进行中', '已完成', '没成功', '已中止'):
            self.assertIn(label, self.js, label)

    def test_destructive_task_needs_confirmation(self):
        # 会消耗体力的任务必须二次确认
        self.assertIn('destructive', self.js)
        self.assertIn('window.confirm', self.js)

    def test_task_ids_not_shown_to_user(self):
        # 任务 ID 不该直接显示，应经 TASK_WORD 映射成人话
        self.assertIn('TASK_WORD', self.js)
        self.assertIn('taskWord', self.js)


if __name__ == '__main__':
    unittest.main(verbosity=2)
