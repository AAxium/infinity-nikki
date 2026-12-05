"""零 UAC 运行器：通过计划任务以最高权限执行脚本，并等待结果。

用法：
    python work/run_job.py work/verify_daily3.py
    python work/run_job.py work/verify_daily3.py --timeout 300

原理：写 job.json → schtasks /run → 轮询 logs/jobs/<nonce>.json。
计划任务由 Task Scheduler 服务拉起，不走 UAC，所以不再弹窗。
"""
import argparse
import json
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TASK_NAME = 'OkScriptNikkiElevated'
JOB_FILE = ROOT / 'work' / 'job.json'
JOBS_DIR = ROOT / 'logs' / 'jobs'


def task_exists():
    r = subprocess.run(['schtasks', '/Query', '/TN', TASK_NAME],
                       capture_output=True, text=True, encoding='gbk', errors='replace')
    return r.returncode == 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('script')
    ap.add_argument('--timeout', type=int, default=600)
    ap.add_argument('--tail', type=int, default=60, help='最后打印多少行日志')
    args = ap.parse_args()

    if not task_exists():
        print(f'计划任务 {TASK_NAME} 不存在，先运行: python work/setup_task.py')
        return 2

    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    nonce = uuid.uuid4().hex[:12]
    JOB_FILE.write_text(json.dumps(dict(
        script=args.script, args=[], nonce=nonce), ensure_ascii=False), encoding='utf-8')

    # 清理旧结果，避免读到上一次
    result_path = JOBS_DIR / f'{nonce}.json'
    result_path.unlink(missing_ok=True)

    r = subprocess.run(['schtasks', '/Run', '/TN', TASK_NAME],
                       capture_output=True, text=True, encoding='gbk', errors='replace')
    if r.returncode != 0:
        print('schtasks /Run 失败:', (r.stderr or r.stdout).strip())
        return 1
    print(f'已提交 {args.script} (nonce={nonce})，等待完成...')

    deadline = time.monotonic() + args.timeout
    last_state = None
    while time.monotonic() < deadline:
        if result_path.exists():
            try:
                data = json.loads(result_path.read_text(encoding='utf-8'))
            except Exception:
                time.sleep(0.4)
                continue
            state = data.get('state')
            if state != last_state:
                print(f'  state={state}')
                last_state = state
            if state == 'done':
                log_path = data.get('log')
                if log_path and Path(log_path).exists():
                    lines = Path(log_path).read_text(
                        encoding='utf-8', errors='replace').splitlines()
                    print(f'\n--- log (last {args.tail}) ---')
                    for line in lines[-args.tail:]:
                        print(line)
                print(f'\nok={data.get("ok")} exit={data.get("exit_code")} '
                      f'error={data.get("error")}')
                return 0 if data.get('ok') else 1
        time.sleep(0.6)

    print(f'超时 {args.timeout}s，任务可能仍在运行。检查 logs/jobs/{nonce}.json')
    return 1


if __name__ == '__main__':
    sys.exit(main())
