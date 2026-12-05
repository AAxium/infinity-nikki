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
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tasks.navigator import Navigator  # noqa: E402
from tasks.route_runner import (  # noqa: E402
    execute_single_route_trial,
    load_route,
    load_stations,
    plan_legs,
)
from tasks.safety_guard import (  # noqa: E402
    RouteSafetyGuard,
    SafetyBreakerConfig,
    V34NavParams,
    make_hwnd_foreground_probe,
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
    ap.add_argument('--out', default=None, help='输出目录（默认 logs/route_trial/<时间戳>_<路线>）')
    args = ap.parse_args()

    if ',' in args.route or ' ' in args.route.strip():
        print('拒绝执行：V3.4 仅允许单条路线受控试跑，禁止批量多路线连跑。')
        return 2

    params = V34NavParams.from_json(Path(args.params) if args.params else None)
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

    from tasks.daily import DailyTask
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
    print(f'[RouteTrial] 已挂载游戏 hwnd={hwnd} pid={pid}，路线={path.name}，急停热键=F12/End', flush=True)

    task = DailyTask(runtime.task_executor)
    nav = Navigator(task, anchors=load_stations())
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
        safety_guard=guard,
        out_dir=out_dir,
        skip_teleport=args.skip_teleport,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(0)


if __name__ == '__main__':
    sys.exit(main())
