"""V3.4 单条完整路线受控试跑工具（强制安全熔断 + 单路点失败隔离 + 故障快照）。

严格安全红线：
1. 仅允许执行单条路线（如 P1.json），严禁批量连跑 P1–P8。
2. 实机执行必须显式传入 `--confirm-single-route`，默认仅支持 `--dry-run`。
3. 全程强制挂载 RouteSafetyGuard（F12/End 全局急停、窗口失焦熔断、单路点超时、
   路线总超时），任何全局熔断立即释放全部按键并落盘 `fault_snapshot.json`，禁止自动重启。

用法：
    # 离线检查路线计划与参数定型（不发键鼠）
    python tools/route_trial.py --route P1.json --dry-run

    # 实机人工监护单条路线试跑（需经无黑框提权通道或管理员终端）
    python tools/route_trial.py --route P1.json --confirm-single-route --bring-to-front
"""
from contextlib import contextmanager
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tasks.navigator import MapOpenPolicyConfig, Navigator  # noqa: E402
from tasks.route_runner import (  # noqa: E402
    execute_single_route_trial,
    load_route,
    load_stations,
    plan_legs,
)
from tasks.safety_guard import (  # noqa: E402
    DEFAULT_V3_RUNTIME_STATE_FILE,
    RouteSafetyGuard,
    SafetyBreakerConfig,
    V34NavParams,
    make_hwnd_foreground_probe,
)


class LiveRouteTaskAdapter:
    """轻量单路线实机适配器（基于 DeviceUI，规避 DailyTask/TaskExecutor 死锁）。"""

    def __init__(self, device_ui):
        self.ui = device_ui
        self.dm = device_ui.dm
        self.inter = device_ui.inter

    @property
    def width(self):
        return self.ui.width

    @property
    def height(self):
        return self.ui.height

    @property
    def executor(self):
        ui = self.ui

        class _Exec:
            def next_frame(self):
                return ui.frame()

        return _Exec()

    def focus(self):
        pass

    def sleep(self, seconds):
        time.sleep(float(seconds))

    def log_info(self, message, **kwargs):
        print(f'[RouteTrial] {message}', flush=True)

    def send_key_down(self, key, **kwargs):
        self.inter.send_key_down(key)

    def send_key_up(self, key, **kwargs):
        self.inter.send_key_up(key)

    def send_key(self, key, down_time=0.12, after_sleep=0.0, **kwargs):
        self.inter.send_key(key, down_time=down_time)
        if after_sleep > 0:
            time.sleep(float(after_sleep))

    def key(self, name, wait=0.8):
        self.inter.send_key(name, down_time=0.15)
        time.sleep(float(wait))

    def tap(self, rx, ry, wait=0.75):
        self.ui.click_relative(rx, ry, after_sleep=wait, down_time=0.18)

    def read(self, pattern=None, x=0.0, y=0.0, to_x=1.0, to_y=1.0, frame=None):
        boxes = self.ui.ocr(frame=frame)
        w, h = float(self.width), float(self.height)
        x0, y0, x1, y1 = x * w, y * h, to_x * w, to_y * h
        rx = re.compile(pattern) if pattern else None
        out = []
        for b in boxes:
            cx, cy = b.x + b.width / 2.0, b.y + b.height / 2.0
            if not (x0 <= cx <= x1 and y0 <= cy <= y1):
                continue
            if rx is None or rx.search(b.name):
                out.append(b)
        return out

    def await_text(self, pattern, timeout=5.0, **kwargs):
        deadline = time.monotonic() + float(timeout)
        while time.monotonic() < deadline:
            found = self.read(pattern, **kwargs)
            if found:
                return found
            time.sleep(0.35)
        raise AssertionError(f'等待文字超时: {pattern}')

    def require(self, pattern, **kwargs):
        found = self.read(pattern, **kwargs)
        if not found:
            raise AssertionError(f'未识别到目标文字: {pattern}')
        return found

    def text(self, pattern, wait=2.0, **kwargs):
        found = self.await_text(pattern, timeout=5.0, **kwargs)
        b = found[0]
        self.tap((b.x + b.width / 2.0) / self.width, (b.y + b.height / 2.0) / self.height, wait=wait)

    def world_visible(self):
        from tasks.dust_vision import minimap_heading
        frame = self.ui.frame()
        if frame is None:
            return False
        return (minimap_heading(frame) is not None
                or bool(self.read(r'L\.?Shift|TAB', x=.68, y=.86, to_x=.99, to_y=.99, frame=frame)))

    @contextmanager
    def mouse(self):
        yield

    def swipe_relative(self, x1, y1, x2, y2, duration=0.6):
        self.inter.swipe(
            int(x1 * self.width), int(y1 * self.height),
            int(x2 * self.width), int(y2 * self.height),
            duration=duration,
        )


def main():
    ap = argparse.ArgumentParser(description='V3.4 单条完整路线受控试跑（强制安全熔断）')
    ap.add_argument('--route', default='P1.json', help='单条路线文件名（默认 P1.json，禁止逗号多路线）')
    ap.add_argument('--params', default=None, help='定型参数 JSON 路径（默认 configs/v34_nav_params.json）')
    ap.add_argument('--confirm-single-route', action='store_true',
                    help='人工确认在监护下执行单条路线实机试跑')
    ap.add_argument('--dry-run', action='store_true', help='仅校验路线、参数与安全配置，不发送键鼠')
    ap.add_argument('--skip-teleport', action='store_true', help='跳过开局传送（已在起始锚点附近时使用）')
    ap.add_argument('--bring-to-front', action='store_true', help='挂载后将游戏置前（非阻塞 SetForegroundWindow）')
    ap.add_argument('--wait-foreground', type=float, default=15.0,
                    help='若游戏不在前台，最多等待多少秒让人工切回游戏窗口（默认 15s）')
    ap.add_argument('--out', default=None, help='输出目录（默认 logs/route_trial/<时间戳>_<路线>）')
    args = ap.parse_args()

    if ',' in args.route or ' ' in args.route.strip():
        print('拒绝执行：V3.4 仅允许单条路线受控试跑，禁止批量多路线连跑。')
        return 2

    params_file = Path(args.params) if args.params else None
    params = V34NavParams.from_json(params_file)
    map_policy = MapOpenPolicyConfig.from_json(params_file)
    path, route = load_route(args.route)
    plan = plan_legs(route)

    out_dir = Path(args.out) if args.out else (
        ROOT / 'logs' / 'route_trial' / f'{datetime.now().strftime("%Y%m%d_%H%M%S")}_{path.stem}'
    )

    if args.dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
        preview = {
            'dry_run': True,
            'route': path.name,
            'route_name': route.get('name'),
            'station': route.get('station'),
            'waypoints_total': len(plan),
            'params': params.to_dict(),
            'map_open_policy': map_policy.to_dict(),
            'safety_limits': {
                'emergency_hotkeys': ['F12', 'End'],
                'waypoint_timeout_s': params.waypoint_timeout_s,
                'route_timeout_s': params.route_timeout_s,
                'max_step_duration': params.max_step_duration,
                'max_degraded_steps': params.max_degraded_steps,
                'auto_restart_allowed': False,
            },
        }
        (out_dir / 'route_trial_preview.json').write_text(
            json.dumps(preview, ensure_ascii=False, indent=2), encoding='utf-8'
        )
        print(json.dumps(preview, ensure_ascii=False, indent=2), flush=True)
        return 0

    if not args.confirm_single_route:
        print('拒绝执行实机路线试跑：请显式传入 --confirm-single-route（或加 --dry-run 仅预览配置）。')
        return 2

    from tasks.daily_ui import DeviceUI
    from tools.capture_dataset import attach_window, build_runtime

    runtime = build_runtime()
    hwnd, pid = attach_window(runtime)
    if args.bring_to_front:
        try:
            import ctypes
            ctypes.windll.user32.SetForegroundWindow(int(hwnd))
            time.sleep(0.3)
        except Exception:
            pass
    fg_probe = make_hwnd_foreground_probe(hwnd)
    if not fg_probe() and args.wait_foreground > 0:
        print(f'[RouteTrial] 游戏窗口尚未置前，等待人工切到游戏窗口（最多 {args.wait_foreground:.0f}s）...', flush=True)
        deadline = time.monotonic() + float(args.wait_foreground)
        while time.monotonic() < deadline:
            if fg_probe():
                time.sleep(0.4)
                break
            time.sleep(0.25)
    if not fg_probe():
        print('[RouteTrial] 等待超时：游戏窗口仍不在前台，已安全中止（未发送任何键鼠）。', flush=True)
        sys.stdout.flush()
        os._exit(2)
    print(f'[RouteTrial] 游戏已置前，已挂载 hwnd={hwnd} pid={pid}，路线={path.name}，急停热键=F12/End', flush=True)

    rc = 0
    try:
        ocr_lib = getattr(runtime.task_executor, 'ocr_lib', None)
        if callable(ocr_lib):
            ocr_lib = ocr_lib()
        if ocr_lib is None:
            from onnxocr.onnx_paddleocr import ONNXPaddleOcr
            ocr_lib = ONNXPaddleOcr(use_angle_cls=False, use_gpu=False)
        task = LiveRouteTaskAdapter(DeviceUI(runtime.device_manager, ocr_lib))
        nav = Navigator(task, anchors=load_stations(), map_policy=map_policy)
        guard = RouteSafetyGuard(
            config=SafetyBreakerConfig(
                timeout_s=params.waypoint_timeout_s,
                max_step_duration=params.max_step_duration,
                max_steps=params.max_pickup_steps,
                max_degraded_steps=params.max_degraded_steps,
                poll_interval_s=params.poll_interval_s,
            ),
            foreground_probe=make_hwnd_foreground_probe(hwnd),
            route_timeout_s=params.route_timeout_s,
            waypoint_timeout_s=params.waypoint_timeout_s,
        )

        summary = execute_single_route_trial(
            task=task,
            nav=nav,
            route_name=args.route,
            nav_params=params,
            map_policy=map_policy,
            safety_guard=guard,
            out_dir=out_dir,
            skip_teleport=args.skip_teleport,
            runtime_state_path=DEFAULT_V3_RUNTIME_STATE_FILE,
            run_mode='single_live',
        )
        m_stats = summary.get('map_open_stats') or {}
        print(
            f'[RouteTrial] 开图观测摘要: 单路线跑图开图={m_stats.get("total_map_opens")}次 '
            f'(含开局传送={m_stats.get("total_map_opens_including_teleport")}次), '
            f'平均开图间隔={m_stats.get("avg_open_interval_s")}s, '
            f'原因分布={m_stats.get("reasons_zh")}',
            flush=True,
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    except Exception:
        import traceback
        traceback.print_exc()
        rc = 1
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(rc)


if __name__ == '__main__':
    sys.exit(main())
