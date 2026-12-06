"""任务控制：通过计划任务以管理员身份启动 ok-script 任务，不弹 UAC。

设计要点：
  - 只接受 config.py 里注册过的任务 ID，不接受任意路径（避免变成通用命令执行）
  - 同一时间只允许一个任务运行（ok-script 本身有单实例锁）
  - 状态落在 logs/control/state.json，前端轮询
  - 停止 = 结束 ok-script 的 python 进程（用 TerminateProcess，Stop-Process 对提权进程无效）
"""
import json
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tasks import safety_guard  # noqa: E402

CONTROL = ROOT / 'logs' / 'control'
CONTROL.mkdir(parents=True, exist_ok=True)
STATE_FILE = CONTROL / 'state.json'
JOB_FILE = ROOT / 'work' / 'job.json'
JOBS_DIR = ROOT / 'logs' / 'jobs'
TASK_NAME = 'OkScriptNikkiElevated'
RUNNER = 'work/run_ok_task.py'
STOPPABLE_SCRIPTS = ('run_ok_task.py', 'elevated_worker.py', 'route_trial.py', 'route_batch_verify.py')


# ---------------- 状态 ----------------

def _read_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding='utf-8'))
    except Exception:
        return {}


def _write_state(state):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')


def _pid_alive(pid):
    if not pid:
        return False
    try:
        import psutil
        return psutil.pid_exists(int(pid))
    except Exception:
        return False


def current():
    """当前任务状态。会校正「进程已死但状态还是 running」的情况。"""
    state = _read_state()
    if not state:
        return dict(status='idle')

    status = state.get('status')
    if status == 'running':
        # 优先看计划任务作业结果
        nonce = state.get('nonce')
        result = JOBS_DIR / f'{nonce}.json' if nonce else None
        if result and result.exists():
            try:
                data = json.loads(result.read_text(encoding='utf-8'))
            except Exception:
                data = {}
            if data.get('state') == 'done':
                ok = bool(data.get('ok'))
                state.update(status='succeeded' if ok else 'failed',
                             finished_at=datetime.now().isoformat(timespec='seconds'),
                             exit_code=data.get('exit_code'),
                             error=data.get('error'))
                _write_state(state)
                return state
        # 计划任务本身失败（没跑起来）
        if not _pid_alive(state.get('worker_pid')):
            started = state.get('started_ts') or 0
            if started and time.time() - started > 20 and not (result and result.exists()):
                state.update(status='failed',
                             error=state.get('error') or '任务未启动，检查计划任务日志')
                _write_state(state)
    return state


# ---------------- 可用任务 ----------------

# 会消耗游戏内资源、无法撤销的任务：前端要二次确认
DESTRUCTIVE = {
    'tasks.daily.Task',        # 清日常：会把现有体力全部换成泡泡
}

NOTES = {
    'tasks.daily.Task': '会执行星海拾光、美鸭梨挖掘、拍照、体力换泡泡、领取心愿奖励。'
                        '现有体力会全部兑换，不补充体力。',
    'tasks.starlight.Task': '读取六张任务卡并领奖，不消耗体力。',
    'tasks.stardust.Task': '只读：打开星海地图读三档进度。',
    'tasks.route_runner.RouteRunner': '按 routes/*.json 跑图；未标定的路线会直接报错。',
    'tasks.calibrate.CalibrateMap': '打开星海地图检测传送塔，写 routes/_stations.json。',
}

def available_tasks():
    """注册的任务 + 中文名（实例化任务类取 name 太重，这里用模块名映射）。"""
    from config import config

    labels = {
        'tasks.daily.Task': '清日常（全流程）',
        'tasks.starlight.Task': '星海拾光',
        'tasks.stardust.Task': '星海采集进度',
        'tasks.stardust_route.Task': '星光微尘采集',
        'tasks.route_runner.RouteRunner': '按路线跑图',
        'tasks.story.StoryRun': '过剧情',
        'tasks.story.StoryTrigger': '剧情自动推进',
        'tasks.calibrate.CalibrateMap': '标定星海锚点',
    }
    out = []
    for key, kind in (('onetime_tasks', 'onetime'), ('trigger_tasks', 'trigger')):
        for module_name, cls_name in config.get(key, []):
            task_id = f'{module_name}.{cls_name}'
            out.append(dict(
                id=task_id,
                label=labels.get(task_id, cls_name),
                kind=kind,
                # 会消耗游戏内资源、不可撤销的任务需要前端二次确认
                destructive=task_id in DESTRUCTIVE,
                note=NOTES.get(task_id, ''),
            ))
    return out


# ---------------- 启动 / 停止 ----------------

def task_registered():
    r = subprocess.run(['schtasks', '/Query', '/TN', TASK_NAME],
                       capture_output=True, text=True, encoding='gbk', errors='replace')
    return r.returncode == 0


def game_running():
    try:
        import psutil
        for p in psutil.process_iter(['name']):
            if (p.info.get('name') or '') == 'X6Game-Win64-Shipping.exe':
                return True
    except Exception:
        pass
    return False


def start(task_id):
    """启动任务。返回 (ok, message, state)。"""
    if current().get('status') == 'running':
        return False, '已有任务在运行，请先停止', current()

    allowed = {t['id'] for t in available_tasks()}
    if task_id not in allowed:
        return False, f'任务未注册: {task_id}', current()

    estop_active, _ = safety_guard.is_console_emergency_stop_active()
    if estop_active:
        return False, '安全急停已锁定，请先解除急停再启动任务', current()

    if not task_registered():
        return False, f'计划任务 {TASK_NAME} 未注册，先运行 work/setup_task.py', current()

    if not game_running():
        return False, '游戏未运行，请先启动并登录进大世界', current()

    nonce = uuid.uuid4().hex[:12]
    JOB_FILE.write_text(json.dumps(
        dict(script=RUNNER, args=[task_id], nonce=nonce), ensure_ascii=False),
        encoding='utf-8')

    r = subprocess.run(['schtasks', '/Run', '/TN', TASK_NAME],
                       capture_output=True, text=True, encoding='gbk', errors='replace')
    if r.returncode != 0:
        msg = (r.stderr or r.stdout or '').strip()
        return False, f'提交失败: {msg}', current()

    state = dict(status='running', task_id=task_id, nonce=nonce,
                 started_at=datetime.now().isoformat(timespec='seconds'),
                 started_ts=time.time())
    _write_state(state)
    return True, '已启动', state


def _terminate_worker_processes():
    """结束运行中的自动化任务与路线试跑进程，不碰控制台自身与其他 Python 进程。"""
    killed = []
    my_pid = os.getpid()
    import psutil
    for p in psutil.process_iter(['pid', 'cmdline']):
        try:
            pid = p.info['pid']
            if pid == my_pid:
                continue
            cmd = ' '.join(p.info.get('cmdline') or [])
        except Exception:
            continue
        if any(script in cmd for script in STOPPABLE_SCRIPTS):
            if _terminate(pid):
                killed.append(pid)
    return killed


def stop():
    """停止当前任务：联动 safety_guard 释放全部键鼠并结束任务进程。

    只结束命令行里带已知任务/试跑脚本的进程，不碰其他 Python。
    """
    state = current()
    try:
        killed = _terminate_worker_processes()
    except Exception as exc:
        safety_guard.release_os_input_keys()
        return False, f'停止失败: {exc}', state

    if killed or state.get('status') == 'running':
        safety_guard.trigger_console_emergency_stop(
            reason='console_emergency_stop',
            source='console_stop',
            release_os_keys=True,
        )
        state.update(status='cancelled',
                     finished_at=datetime.now().isoformat(timespec='seconds'),
                     error='用户手动停止（已联动安全急停并释放键鼠）')
        _write_state(state)
        return True, f'已停止 {len(killed)} 个进程并释放键鼠输入', state

    # 即使没有检测到后台任务进程，也立即释放可能残留的键鼠按键（不留持久化急停锁）
    safety_guard.release_os_input_keys()
    return False, '没有找到运行中的任务进程', state


def emergency_stop(reason='console_emergency_stop', release_os_keys=True, signal_file=None):
    """控制台安全急停：与 F12/End 同等优先级，直接联动 safety_guard 落盘急停信号并立即释放全部键鼠。"""
    state = current()
    estop_info = safety_guard.trigger_console_emergency_stop(
        reason=reason,
        source='console_emergency_stop',
        signal_file=signal_file,
        release_os_keys=release_os_keys,
    )
    killed = []
    try:
        killed = _terminate_worker_processes()
    except Exception:
        pass
    state.update(
        status='cancelled' if (killed or state.get('status') == 'running') else state.get('status', 'idle'),
        finished_at=datetime.now().isoformat(timespec='seconds'),
        error='控制台安全急停已触发（已联动 safety_guard 释放全部键鼠输入）',
        emergency_stop=True,
    )
    _write_state(state)
    msg = (
        f'安全急停已触发：已释放全部键鼠并终止 {len(killed)} 个任务进程'
        if killed
        else '安全急停已触发：已联动 safety_guard 锁定并释放全部键鼠输入'
    )
    return True, msg, state, estop_info


def reset_emergency_stop(signal_file=None):
    """解除控制台安全急停锁定（必须由人工显式点击）。"""
    cleared = safety_guard.clear_console_emergency_stop(signal_file=signal_file)
    state = current()
    if state.get('emergency_stop'):
        state['emergency_stop'] = False
        _write_state(state)
    msg = '已解除安全急停锁定' if cleared else '当前未处于安全急停锁定状态'
    return True, msg, state


def _terminate(pid):
    """用 TerminateProcess；Stop-Process 对提权进程会失败。"""
    import ctypes

    k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    handle = k32.OpenProcess(0x0001, False, int(pid))  # PROCESS_TERMINATE
    if not handle:
        return False
    ok = k32.TerminateProcess(ctypes.c_void_p(handle), 1)
    k32.CloseHandle(ctypes.c_void_p(handle))
    return bool(ok)


def log_tail(nonce, lines=60):
    path = JOBS_DIR / f'{nonce}.log' if nonce else None
    if not path or not path.exists():
        return ''
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except Exception:
        return ''
    return '\n'.join(text.splitlines()[-lines:])
