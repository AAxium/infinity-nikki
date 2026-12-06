"""星海控制台 HTTP 服务：Starlette + uvicorn，只读为主。

启动：
    .venv-runtime\\Scripts\\python.exe -m console.server
    .venv-runtime\\Scripts\\python.exe -m console.server --port 8770 --open

路由：
    GET /                     控制台页面
    GET /api/snapshot         全部面板数据（一次请求）
    GET /api/run/<run_id>     单次运行的日志与截图
    GET /api/map/frame        星海总览底图（航点坐标参考帧）
    GET /api/file?path=<rel>  读取项目内的截图（限 logs/ 与 screenshots/）
    GET /health               存活探测

安全：只绑定 127.0.0.1，文件读取限定在 logs/ screenshots/ routes/ 下，
并解析真实路径防止 ../ 穿越。
"""
import argparse
import json
import mimetypes
import sys
import threading
import time
import webbrowser
from pathlib import Path

from starlette.applications import Starlette
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse
from starlette.routing import Route
from starlette.staticfiles import StaticFiles

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from console import data  # noqa: E402

HERE = Path(__file__).resolve().parent
STATIC = HERE / 'static'
ROOT = HERE.parent
ALLOWED_ROOTS = [ROOT / 'logs', ROOT / 'screenshots', ROOT / 'routes']


async def index(request):
    page = STATIC / 'index.html'
    if not page.exists():
        return PlainTextResponse('缺少 console/static/index.html', status_code=500)
    # 页面本身必须每次校验，否则改了资源版本号浏览器仍用旧 HTML
    return HTMLResponse(page.read_text(encoding='utf-8'),
                        headers={'Cache-Control': 'no-cache, must-revalidate'})


async def api_snapshot(request):
    try:
        return JSONResponse(data.snapshot())
    except Exception as exc:
        return JSONResponse(dict(error=f'{type(exc).__name__}: {exc}'), status_code=500)


async def api_run(request):
    run_id = request.path_params.get('run_id')
    detail = data.run_detail(run_id)
    if detail is None:
        return JSONResponse(dict(error='运行记录不存在'), status_code=404)
    return JSONResponse(detail)


def _resolve_allowed(rel):
    """只允许读取 logs/ screenshots/ routes/ 下的真实文件。"""
    if not rel:
        return None
    candidate = (ROOT / rel).resolve()
    for base in ALLOWED_ROOTS:
        try:
            base_resolved = base.resolve()
            if candidate.is_file() and base_resolved in candidate.parents:
                return candidate
        except Exception:
            continue
    return None


async def api_file(request):
    rel = request.query_params.get('path') or ''
    path = _resolve_allowed(rel)
    if path is None:
        return JSONResponse(dict(error='路径不允许或文件不存在'), status_code=403)
    media, _ = mimetypes.guess_type(path.name)
    return FileResponse(path, media_type=media or 'application/octet-stream')


async def api_map_frame(request):
    path = ROOT / 'routes' / data.MAP_FRAME['file']
    if not path.is_file():
        return JSONResponse(dict(error='缺少星海总览底图 routes/_map-frame.png'),
                            status_code=404)
    return FileResponse(path, media_type='image/png',
                        headers={'Cache-Control': 'public, max-age=86400'})


async def health(request):
    return JSONResponse(dict(ok=True, ts=time.time()))


# ---------------- 任务控制 ----------------

def _same_origin(request):
    """POST 必须带自定义头，挡住跨站表单提交（CSRF）。"""
    return request.headers.get('x-console') == '1'


async def api_tasks(request):
    from console import control
    return JSONResponse(dict(
        tasks=control.available_tasks(),
        state=control.current(),
        plan_task_ready=control.task_registered(),
        game_running=control.game_running(),
    ))


async def api_task_start(request):
    from console import control
    if not _same_origin(request):
        return JSONResponse(dict(error='缺少请求头'), status_code=403)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(dict(error='请求体不是 JSON'), status_code=400)
    task_id = (body or {}).get('task_id') or ''
    ok, message, state = control.start(task_id)
    return JSONResponse(dict(ok=ok, message=message, state=state),
                        status_code=200 if ok else 400)


async def api_task_stop(request):
    from console import control
    if not _same_origin(request):
        return JSONResponse(dict(error='缺少请求头'), status_code=403)
    ok, message, state = control.stop()
    return JSONResponse(dict(ok=ok, message=message, state=state),
                        status_code=200 if ok else 400)


async def api_task_status(request):
    from console import control
    state = control.current()
    nonce = state.get('nonce')
    return JSONResponse(dict(state=state, log=control.log_tail(nonce), v3_status=data.v3_runtime_status()))


async def api_v3_status(request):
    return JSONResponse(data.v3_runtime_status())


async def api_v3_params(request):
    return JSONResponse(data.v3_params())


async def api_safety_emergency_stop(request):
    from console import control
    if not _same_origin(request):
        return JSONResponse(dict(error='缺少请求头'), status_code=403)
    reason = 'console_emergency_stop'
    try:
        body = await request.json()
        if isinstance(body, dict) and body.get('reason'):
            reason = str(body['reason'])
    except Exception:
        pass
    ok, message, state, estop = control.emergency_stop(reason=reason)
    return JSONResponse(dict(ok=ok, message=message, state=state, emergency_stop=estop), status_code=200)


async def api_safety_reset(request):
    from console import control
    if not _same_origin(request):
        return JSONResponse(dict(error='缺少请求头'), status_code=403)
    ok, message, state = control.reset_emergency_stop()
    return JSONResponse(dict(ok=ok, message=message, state=state), status_code=200)


app = Starlette(routes=[
    Route('/', index),
    Route('/api/snapshot', api_snapshot),
    Route('/api/run/{run_id}', api_run),
    Route('/api/file', api_file),
    Route('/api/map/frame', api_map_frame),
    Route('/api/tasks', api_tasks),
    Route('/api/tasks/start', api_task_start, methods=['POST']),
    Route('/api/tasks/stop', api_task_stop, methods=['POST']),
    Route('/api/tasks/status', api_task_status),
    Route('/api/v3/status', api_v3_status),
    Route('/api/v3/params', api_v3_params),
    Route('/api/safety/emergency-stop', api_safety_emergency_stop, methods=['POST']),
    Route('/api/safety/reset', api_safety_reset, methods=['POST']),
    Route('/health', health),
])

if STATIC.exists():
    app.mount('/static', StaticFiles(directory=str(STATIC)), name='static')


def serve(port=8770, open_browser=False):
    import uvicorn
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(f'http://127.0.0.1:{port}/')).start()
    uvicorn.run(app, host='127.0.0.1', port=port, log_level='warning')


def main():
    parser = argparse.ArgumentParser(description='星海控制台')
    parser.add_argument('--port', type=int, default=8770)
    parser.add_argument('--open', action='store_true', help='启动后打开浏览器')
    args = parser.parse_args()
    print(f'星海控制台: http://127.0.0.1:{args.port}/')
    serve(args.port, args.open)


if __name__ == '__main__':
    main()
