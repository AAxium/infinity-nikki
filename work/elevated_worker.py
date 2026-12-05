"""提权工作器：由计划任务以最高权限启动，读取 job.json 执行指定脚本。

计划任务由 Task Scheduler 服务拉起，不经过 UAC，
所以之后每次跑任务都不会再弹窗。

job.json 格式：
    {"script": "work/verify_daily3.py", "args": [], "nonce": "abc123"}

结果写到 logs/jobs/<nonce>.json，供非提权会话轮询。
"""
import json
import subprocess
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / 'work'
JOB_FILE = WORK / 'job.json'
JOBS_DIR = ROOT / 'logs' / 'jobs'
JOBS_DIR.mkdir(parents=True, exist_ok=True)
# 用当前解释器，避免硬编码路径在提权/不同 cwd 下失效
PYTHON = Path(sys.executable)


def write_result(nonce, payload):
    path = JOBS_DIR / f'{nonce}.json'
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')


def main():
    if not JOB_FILE.exists():
        print('no job.json', flush=True)
        return 1
    try:
        job = json.loads(JOB_FILE.read_text(encoding='utf-8'))
    except Exception as exc:
        print(f'bad job.json: {exc}', flush=True)
        return 1

    nonce = job.get('nonce') or str(int(time.time()))
    script = Path(job.get('script', ''))
    if not script.is_absolute():
        script = ROOT / script
    args = [str(a) for a in (job.get('args') or [])]

    if not script.exists():
        write_result(nonce, dict(nonce=nonce, ok=False, error=f'script not found: {script}'))
        return 1

    log_path = JOBS_DIR / f'{nonce}.log'
    started = time.time()
    write_result(nonce, dict(nonce=nonce, ok=None, state='running',
                             script=str(script), started=started))

    py_exe = PYTHON.with_name('python.exe') if PYTHON.name.lower() == 'pythonw.exe' else PYTHON
    cmd = [str(py_exe), str(script)] + args
    try:
        with open(log_path, 'w', encoding='utf-8', errors='replace') as out:
            proc = subprocess.run(
                cmd,
                cwd=str(ROOT),
                stdout=out,
                stderr=subprocess.STDOUT,
                timeout=1800,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
            )
        code = proc.returncode
        ok = code == 0
        error = None if ok else f'exit code {code}'
    except subprocess.TimeoutExpired:
        code, ok, error = -1, False, 'timeout after 1800s'
    except Exception as exc:
        code, ok = -1, False
        error = f'{type(exc).__name__}: {exc}'
        log_path.write_text(traceback.format_exc(), encoding='utf-8')

    write_result(nonce, dict(nonce=nonce, ok=ok, state='done', exit_code=code,
                             error=error, script=str(script),
                             started=started, finished=time.time(),
                             log=str(log_path)))
    print(f'done ok={ok} code={code} log={log_path}', flush=True)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
