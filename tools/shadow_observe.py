"""V3.3 第一步：实机只读影子观测工具（Shadow Mode）。

严格只读红线：
- 本工具严禁导入或调用任何键鼠发送接口（不发 WASD、不点击、不移动/缩放窗口）。
- 完整运行 V3.1 感知层（tasks/dust_vision.py）+ 相机运动补偿（tasks/camera_motion.py）
  + V3.2 单目标拾取隔离状态机（tasks/navigator.py），仅记录「如果由程序控制将会输出
  的动作与状态」，生成结构化日志与离线回放包。

用法：
    # 实机只读影子模式（默认观测 150 秒，人工手操走动 2-3 分钟）
    python tools/shadow_observe.py --duration 150 --interval 0.2

    # 离线目录演练与性能基准（无需游戏窗口）
    python tools/shadow_observe.py --offline-dir tests/images --out logs/shadow_offline
"""
import argparse
from collections import Counter
from datetime import datetime
import json
import math
import os
from pathlib import Path
import sys
import time

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tasks.camera_motion import estimate_camera_motion  # noqa: E402
from tasks.dust_vision import (  # noqa: E402
    INTERNAL_H,
    INTERNAL_W,
    detect_ground_targets,
    estimate_player_feet,
)
from tasks.navigator import (  # noqa: E402
    PickupIsolationConfig,
    PickupState,
    SingleTargetPickupTracker,
)


def _percentile(values, p):
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return float(s[0])
    k = (len(s) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return float(s[int(k)])
    return float(s[lo] * (hi - k) + s[hi] * (k - lo))


def _draw_shadow_overlay(frame, feet, detections, motion, decision, total_ms):
    """在原图上叠加影子模式决策、锁定目标与相对位移可视化。"""
    vis = frame.copy()
    h, w = vis.shape[:2]
    sx, sy = w / float(INTERNAL_W), h / float(INTERNAL_H)

    for det in detections:
        b = det['bbox']
        cv2.rectangle(
            vis,
            (int(b[0] * sx), int(b[1] * sy)),
            (int(b[2] * sx), int(b[3] * sy)),
            (0, 165, 255),
            2,
        )

    fx, fy = int(feet[0] * sx), int(feet[1] * sy)
    cv2.drawMarker(vis, (fx, fy), (255, 0, 255), cv2.MARKER_TILTED_CROSS, 24, 2)

    if decision.locked_target is not None:
        lx, ly = int(decision.locked_target[0] * sx), int(decision.locked_target[1] * sy)
        cv2.circle(vis, (lx, ly), max(10, int(14 * sx)), (255, 255, 0), 2)

    if motion is not None and motion.ok:
        dx, dy = motion.relative_displacement
        cx, cy = int(motion.reference_center[0] * sx), int(motion.reference_center[1] * sy)
        cv2.arrowedLine(
            vis, (cx, cy), (int((motion.reference_center[0] + dx) * sx), int((motion.reference_center[1] + dy) * sy)),
            (0, 255, 255), 2, tipLength=0.25,
        )

    cam_txt = (
        'cam=INIT' if motion is None else (
            f'cam=OK inl={motion.inlier_ratio:.2f} rel=({motion.relative_displacement[0]:+.1f},{motion.relative_displacement[1]:+.1f})'
            if motion.ok else f'cam=DEGRADED({motion.reason})'
        )
    )
    lines = [
        f'SHADOW READ-ONLY | {total_ms:.1f}ms | det={len(detections)} | {cam_txt}',
        f'state={decision.state.value} would_do={decision.action} '
        f'side={decision.side:+.1f} front={decision.front:+.1f} dur={decision.duration:.2f}s '
        f'cons={decision.conservative} ({decision.reason})',
    ]
    for i, line in enumerate(lines):
        cv2.putText(vis, line, (10, 26 + i * 24), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (255, 255, 255), 2)
        cv2.putText(vis, line, (10, 26 + i * 24), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (0, 0, 0), 1)
    return vis


def run_shadow_on_frames(
    frame_iterable,
    out_dir: Path,
    config: PickupIsolationConfig = None,
    save_vis: bool = True,
    max_vis_frames: int = 120,
):
    """在帧序列上执行纯只读影子观测并输出 JSONL 日志、汇总报告与回放图。"""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    replay_dir = out_dir / 'replay_pack'
    if save_vis:
        replay_dir.mkdir(parents=True, exist_ok=True)

    tracker = SingleTargetPickupTracker(config=config)
    prev_frame = None
    records = []
    detect_ms_list = []
    motion_ms_list = []
    nav_ms_list = []
    total_ms_list = []
    inlier_ratios = []
    motion_pairs = 0
    motion_ok_count = 0
    degraded_reasons = Counter()
    state_counts = Counter()
    episode_outcomes = Counter()
    vis_saved = 0

    log_path = out_dir / 'shadow_log.jsonl'
    with open(log_path, 'w', encoding='utf-8') as log_f:
        for idx, item in enumerate(frame_iterable):
            if isinstance(item, tuple) and len(item) == 2:
                frame_name, frame = item
            else:
                frame_name, frame = f'frame_{idx:05d}.png', item
            if frame is None or getattr(frame, 'size', 0) == 0:
                continue

            t0 = time.perf_counter()
            feet, detections = detect_ground_targets(frame)
            _, avatar_bbox = estimate_player_feet(frame)
            t1 = time.perf_counter()

            motion = None
            if prev_frame is not None:
                motion = estimate_camera_motion(prev_frame, frame, reference_center=feet)
            t2 = time.perf_counter()

            candidates = [d['center'] for d in detections]
            decision = tracker.step(feet, candidates, motion=motion, avatar_bbox=avatar_bbox)
            t3 = time.perf_counter()

            detect_ms = (t1 - t0) * 1000.0
            motion_ms = (t2 - t1) * 1000.0
            nav_ms = (t3 - t2) * 1000.0
            total_ms = (t3 - t0) * 1000.0

            detect_ms_list.append(detect_ms)
            motion_ms_list.append(motion_ms)
            nav_ms_list.append(nav_ms)
            total_ms_list.append(total_ms)
            state_counts[decision.state.value] += 1

            if motion is not None:
                motion_pairs += 1
                if motion.ok:
                    motion_ok_count += 1
                    inlier_ratios.append(motion.inlier_ratio)
                else:
                    degraded_reasons[motion.reason] += 1

            rec = {
                'index': idx,
                'frame': str(frame_name),
                'mode': 'shadow_read_only',
                'coordinate_mode': 'relative_displacement',
                'latency_ms': {
                    'detect': round(detect_ms, 2),
                    'motion': round(motion_ms, 2),
                    'nav': round(nav_ms, 2),
                    'total': round(total_ms, 2),
                },
                'feet': [int(feet[0]), int(feet[1])],
                'num_detections': len(detections),
                'camera_motion': motion.to_dict() if motion is not None else None,
                'decision': {
                    'state': decision.state.value,
                    'would_action': decision.action,
                    'side': round(decision.side, 2),
                    'front': round(decision.front, 2),
                    'duration': round(decision.duration, 3),
                    'jump': decision.jump,
                    'conservative': decision.conservative,
                    'locked_target': list(decision.locked_target) if decision.locked_target else None,
                    'nearest_neighbor_dist': (
                        None if decision.nearest_neighbor_dist is None or math.isinf(decision.nearest_neighbor_dist)
                        else round(decision.nearest_neighbor_dist, 2)
                    ),
                    'reason': decision.reason,
                },
            }
            log_f.write(json.dumps(rec, ensure_ascii=False) + '\n')
            records.append(rec)

            if save_vis and vis_saved < max_vis_frames:
                vis = _draw_shadow_overlay(frame, feet, detections, motion, decision, total_ms)
                stem = Path(str(frame_name)).stem
                cv2.imwrite(str(replay_dir / f'{idx:04d}_{stem}_shadow.png'), vis)
                vis_saved += 1

            # 影子模式在单目标进入终态后记录该段结果并重置状态机，继续观测后续目标
            if decision.state in (PickupState.PICKED, PickupState.ABORTED):
                episode_outcomes[f'{decision.state.value}:{decision.reason}'] += 1
                tracker.reset()

            prev_frame = frame

    mean_total = sum(total_ms_list) / len(total_ms_list) if total_ms_list else None
    summary = {
        'mode': 'shadow_read_only',
        'coordinate_mode': 'relative_displacement',
        'frames_processed': len(records),
        'latency_ms': {
            'detect_mean': round(sum(detect_ms_list) / len(detect_ms_list), 2) if detect_ms_list else None,
            'motion_mean': round(sum(motion_ms_list) / len(motion_ms_list), 2) if motion_ms_list else None,
            'nav_mean': round(sum(nav_ms_list) / len(nav_ms_list), 3) if nav_ms_list else None,
            'total_mean': round(mean_total, 2) if mean_total is not None else None,
            'total_p95': round(_percentile(total_ms_list, 95), 2) if total_ms_list else None,
            'total_max': round(max(total_ms_list), 2) if total_ms_list else None,
            'effective_fps': round(1000.0 / mean_total, 2) if mean_total and mean_total > 0 else None,
        },
        'camera_motion': {
            'pairs': motion_pairs,
            'ok': motion_ok_count,
            'degraded': motion_pairs - motion_ok_count,
            'degraded_rate': round((motion_pairs - motion_ok_count) / motion_pairs, 4) if motion_pairs else None,
            'inlier_ratio_mean': round(sum(inlier_ratios) / len(inlier_ratios), 4) if inlier_ratios else None,
            'inlier_ratio_p50': round(_percentile(inlier_ratios, 50), 4) if inlier_ratios else None,
            'degraded_reasons': dict(degraded_reasons),
        },
        'state_counts': dict(state_counts),
        'episode_outcomes': dict(episode_outcomes),
        'log_path': str(log_path),
        'replay_dir': str(replay_dir) if save_vis else None,
    }
    summary_path = out_dir / 'shadow_summary.json'
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    return summary


def _iter_offline_dir(folder: Path, limit: int = 0):
    files = sorted(folder.glob('*.png'))
    if limit > 0:
        files = files[:limit]
    for path in files:
        img = cv2.imread(str(path))
        if img is not None:
            yield path.name, img


def _iter_live_game(duration_s: float, interval_s: float, max_frames: int, bring_to_front: bool = False):
    """实机只读抓帧生成器（复用 capture_dataset 只读通道，绝不发键鼠）。"""
    from tools.capture_dataset import attach_window, build_runtime, grab_once

    runtime = build_runtime()
    hwnd, pid = attach_window(runtime)
    if bring_to_front:
        try:
            import ctypes
            ctypes.windll.user32.SetForegroundWindow(int(hwnd))
            time.sleep(0.3)
        except Exception:
            pass
    print(f'[Shadow Read-Only] 已挂载只读画面 hwnd={hwnd} pid={pid}（严禁发送任何键鼠输入）', flush=True)
    manager = runtime.device_manager
    start = time.monotonic()
    count = 0
    while True:
        if duration_s > 0 and (time.monotonic() - start) >= duration_s:
            break
        if max_frames > 0 and count >= max_frames:
            break
        frame, err = grab_once(manager, retries=3, delay=0.1)
        if frame is not None:
            count += 1
            yield f'live_{count:05d}.png', frame
        else:
            print(f'[Shadow] 抓帧跳过: {err}', flush=True)
        time.sleep(max(0.02, interval_s))


def main():
    ap = argparse.ArgumentParser(description='V3.3 实机只读影子观测（严禁发键鼠）')
    ap.add_argument('--offline-dir', default=None, help='离线图片目录（用于离线基准/回放测试）')
    ap.add_argument('--duration', type=float, default=90.0, help='实机观测时长（秒，默认 90）')
    ap.add_argument('--interval', type=float, default=0.05, help='实机抓帧间隔（秒，默认 0.05）')
    ap.add_argument('--max-frames', type=int, default=0, help='最多处理帧数（0=不限）')
    ap.add_argument('--out', default=None, help='输出目录（默认 logs/shadow/<时间戳>）')
    ap.add_argument('--no-vis', action='store_true', help='不导出可视化叠加图')
    ap.add_argument('--bring-to-front', action='store_true', help='挂载后将游戏置前（仅 SetForegroundWindow，不移动窗口）')
    args = ap.parse_args()

    out_dir = Path(args.out) if args.out else (
        ROOT / 'logs' / 'shadow' / datetime.now().strftime('%Y%m%d_%H%M%S')
    )
    if args.offline_dir:
        folder = Path(args.offline_dir)
        if not folder.is_absolute():
            folder = ROOT / folder
        if not folder.is_dir():
            print(f'目录不存在：{folder}')
            return 2
        frames = _iter_offline_dir(folder, limit=args.max_frames)
    else:
        frames = _iter_live_game(args.duration, args.interval, args.max_frames, bring_to_front=args.bring_to_front)

    summary = run_shadow_on_frames(frames, out_dir=out_dir, save_vis=not args.no_vis)
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    if not args.offline_dir:
        # ok-script 的 DeviceManager/update_window_size 含非守护后台线程，需主动退出进程避免终端卡住
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(0)
    return 0


if __name__ == '__main__':
    sys.exit(main())
