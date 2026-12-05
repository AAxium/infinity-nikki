"""只读数据集采集器：从游戏画面抓帧存 PNG，用于 V3 视觉基准。

**严格只读**：不发键盘、不发鼠标、不移动/缩放窗口、不启动游戏。
只做一件事——把当前画面存下来。

用法：
    python tools/capture_dataset.py --scene shore_day --count 60
    python tools/capture_dataset.py --out dataset/frames/my_run --interval 0.5
    python tools/capture_dataset.py --list-scenes

采集中：
    Enter  暂停 / 继续
    q      停止并写清单

失败策略：拿不到画面就明确报错退出，**绝不写入占位图或全黑图**。
"""
import argparse
import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DATASET = ROOT / 'dataset'
FRAMES = DATASET / 'frames'
MANIFEST = DATASET / 'manifest.json'

# 场景标签：划分时按它分层，所以必须稳定
# 命名规则：<区域>_<时段>，区域用 shore/inland/flower/rock/map，
# 时段用 day/dusk/night；特殊场景单独列。
SCENES = (
    'shore_day',        # 海滩/岸边 白天
    'shore_night',      # 海滩 夜晚
    'shore_dusk',       # 海滩 黄昏
    'inland_day',       # 内陆/谷地 白天
    'inland_night',     # 内陆 夜晚
    'inland_dusk',      # 内陆 黄昏
    'flower_field',     # 花田密集区（负样本）
    'rock_area',        # 岩石/矿脉区（负样本）
    'multi_target',     # 多目标同屏
    'map_overview',     # 星海地图总览（星之魄）
    'near_target',      # 近距离目标
    'far_target',       # 远距离目标
    'vfx',              # 技能特效中
    'wjshore_night',    # 无界枢纽·海滩 夜晚（2026-12-05 实采）
    'wjshore_day',      # 无界枢纽·海滩 白天
    'unknown',
)


def log(msg):
    print(msg, flush=True)


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def load_manifest():
    if MANIFEST.is_file():
        try:
            return json.loads(MANIFEST.read_text(encoding='utf-8'))
        except Exception:
            return {'version': 1, 'captures': []}
    return {'version': 1, 'captures': []}


def save_manifest(data):
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def build_runtime():
    """建立 ok-script 运行时（只用于取帧，不启动任务）。"""
    from ok import OK
    from config import config

    settings = dict(config)
    settings['gui'] = None
    settings['use_gui'] = False
    settings['mcp'] = dict(settings.get('mcp') or {})
    settings['mcp']['enabled'] = False
    return OK(settings)


def attach_window(runtime):
    """把 DeviceManager 绑到当前游戏窗口。

    句柄每次启动都会变，所以每次重新枚举。
    只读：不调用任何 ShowWindow / MoveWindow。
    """
    import psutil
    import win32gui
    import win32process

    candidates = []

    def visit(hwnd, _):
        try:
            if win32gui.GetClassName(hwnd) != 'UnrealWindow':
                return
            if '暖暖' not in win32gui.GetWindowText(hwnd):
                return
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            if psutil.Process(pid).name() == 'X6Game-Win64-Shipping.exe':
                candidates.append((hwnd, pid))
        except Exception:
            pass

    win32gui.EnumWindows(visit, None)
    if not candidates:
        raise RuntimeError(
            '没有找到游戏窗口（需要 UnrealWindow 类 + 标题含「暖暖」+ 进程 X6Game-Win64-Shipping.exe）。'
            '请先启动游戏并登录进大世界。')

    hwnd, pid = candidates[0]
    manager = runtime.device_manager
    manager.hwnd_window.hwnd = hwnd
    manager.hwnd_window.top_hwnd = hwnd

    # 只读：绝不做 MoveWindow / ShowWindow
    if not manager.hwnd_window.is_foreground():
        log(f'  注意：游戏不在前台（hwnd={hwnd}），ForegroundBitBlt 会返回 None')

    manager.do_refresh(True)
    manager.do_start()
    return hwnd, pid


def grab_once(manager, retries=6, delay=0.3):
    """取一帧；失败返回 (None, 原因)。绝不返回伪造帧。"""
    cap = manager.capture_method
    if cap is None:
        return None, '截屏后端未建立'
    for _ in range(retries):
        frame = cap.get_frame()
        if frame is not None and getattr(frame, 'size', 0) > 0:
            return frame, None
        time.sleep(delay)
    if not manager.hwnd_window.is_foreground():
        return None, '游戏不在前台，ForegroundBitBlt 拿不到画面'
    return None, '连续多次取帧失败（画面被遮挡或截屏后端异常）'


def frame_delta(prev, cur):
    """两帧的平均绝对差（0-255）。用于判断画面是否真的在变。

    实测：角色静止时相邻帧差异约 0.01-1.2，轻微动画约 2-3，
    真实移动/镜头转动 10-30。阈值取 2.0 能把「几乎没动」筛掉。
    """
    import cv2
    if prev is None or cur is None:
        return 255.0
    if prev.shape != cur.shape:
        return 255.0
    return float(cv2.absdiff(prev, cur).mean())


def _key_pressed():
    """无阻塞检测按键（Windows）。返回 'q' / 'pause' / None。"""
    try:
        import msvcrt
    except ImportError:
        return None
    if not msvcrt.kbhit():
        return None
    ch = msvcrt.getwch()
    if ch in ('q', 'Q'):
        return 'q'
    if ch in ('\r', '\n', ' '):
        return 'pause'
    return None


def main():
    ap = argparse.ArgumentParser(description='只读采集游戏画面到 dataset/frames')
    ap.add_argument('--scene', default='unknown', choices=SCENES, help='场景标签')
    ap.add_argument('--count', type=int, default=60, help='目标帧数（0=无限，靠 q 停止）')
    ap.add_argument('--interval', type=float, default=0.4, help='两帧间隔秒数')
    ap.add_argument('--out', default=None, help='输出目录（默认 dataset/frames/<时间戳>_<场景>）')
    ap.add_argument('--list-scenes', action='store_true', help='列出场景标签后退出')
    ap.add_argument('--no-hash', action='store_true', help='跳过 sha256（更快，但清单不含哈希）')
    ap.add_argument('--min-delta', type=float, default=2.0,
                    help='静止帧过滤阈值：与上一张已保存帧的平均绝对差小于此值则跳过。'
                         '实测静止约 0.01-1.2，轻微动画 2-3，真实移动 10-30。'
                         '设 0 关闭过滤（保留所有帧）。')
    args = ap.parse_args()

    if args.list_scenes:
        for s in SCENES:
            log(f'  {s}')
        return 0

    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    out_dir = Path(args.out) if args.out else (FRAMES / f'{stamp}_{args.scene}')
    out_dir.mkdir(parents=True, exist_ok=True)
    # 采集批次 ID：划分时用来避免同批次相似帧跨集合
    session_id = f'{stamp}_{args.scene}'

    log('=' * 66)
    log('只读数据集采集')
    log('=' * 66)
    log(f'场景    : {args.scene}')
    log(f'输出    : {out_dir}')
    log(f'目标帧数: {args.count if args.count else "无限（q 停止）"}')
    log(f'间隔    : {args.interval}s')
    log(f'静止过滤: {"关闭" if args.min_delta <= 0 else f"差异<{args.min_delta} 跳过"}')
    log('按键    : Enter=暂停/继续  q=停止')
    log('')

    log('建立运行时...')
    try:
        runtime = build_runtime()
    except Exception as exc:
        log(f'FAIL 运行时建立失败：{type(exc).__name__}: {exc}')
        return 2
    try:
        try:
            hwnd, pid = attach_window(runtime)
        except RuntimeError as exc:
            log(f'FAIL {exc}')
            log('没有写入任何文件。')
            return 2
        manager = runtime.device_manager
        log(f'游戏窗口 hwnd={hwnd} pid={pid}')

        frame, err = grab_once(manager)
        if frame is None:
            log(f'FAIL {err}')
            log('没有写入任何文件。请把游戏切到前台并确认不被遮挡后重试。')
            return 2
        h, w = frame.shape[:2]
        log(f'首帧 {w}x{h}')

        saved = []
        skipped = 0
        paused = False
        idx = 0
        prev_kept = None
        while args.count == 0 or idx < args.count:
            key = _key_pressed()
            if key == 'q':
                log('收到 q，停止采集')
                break
            if key == 'pause':
                paused = not paused
                log('已暂停' if paused else '已继续')
            if paused:
                time.sleep(0.1)
                continue

            frame, err = grab_once(manager)
            if frame is None:
                log(f'FAIL 第 {idx + 1} 帧取不到：{err}')
                log(f'已保存 {len(saved)} 帧，清单将记录本次中断原因。')
                break

            # 静止帧过滤：与「上一张已保存的帧」比，而不是与上一张原始帧比。
            # 这样即使中间有轻微抖动，也不会让静止画面累积出假变化。
            delta = frame_delta(prev_kept, frame)
            if args.min_delta > 0 and delta < args.min_delta:
                skipped += 1
                if skipped % 20 == 0:
                    log(f'  跳过 {skipped} 张静止帧（当前差异 {delta:.2f} < {args.min_delta}）')
                time.sleep(args.interval)
                continue
            prev_kept = frame.copy()

            fh, fw = frame.shape[:2]
            name = f'{args.scene}_{idx:06d}.png'
            path = out_dir / name
            import cv2
            if not cv2.imwrite(str(path), frame):
                log(f'FAIL 写入失败：{path}')
                break

            entry = dict(file=str(path.relative_to(ROOT)).replace('\\', '/'),
                         width=int(fw), height=int(fh), scene=args.scene,
                         session_id=session_id,
                         captured_at=datetime.now().isoformat(timespec='seconds'),
                         index=idx, delta_from_prev=round(delta, 2))
            if not args.no_hash:
                entry['sha256'] = sha256_of(path)
            saved.append(entry)
            idx += 1
            if idx % 10 == 0 or idx == 1:
                log(f'  {idx} 帧  {fw}x{fh}  (累计跳过 {skipped})')
            time.sleep(args.interval)

        if not saved:
            log('没有保存任何帧。')
            if skipped:
                log(f'（跳过了 {skipped} 张静止帧——角色可能一直没动）')
                log('提示：把 --min-delta 设为 0 可保留静止帧。')
            return 1

        manifest = load_manifest()
        manifest['captures'].append(dict(
            scene=args.scene, session_id=session_id,
            directory=str(out_dir.relative_to(ROOT)).replace('\\', '/'),
            started_at=stamp, frame_count=len(saved),
            resolution=[saved[0]['width'], saved[0]['height']],
            frames=saved))
        save_manifest(manifest)

        log('')
        log(f'完成：{len(saved)} 帧 -> {out_dir}')
        log(f'清单已更新：{MANIFEST}')
        log('')
        log('下一步：')
        log(f'  python tools/annotate.py --dir {out_dir.relative_to(ROOT)}')
        return 0
    finally:
        try:
            runtime.quit()
        except Exception:
            pass


if __name__ == '__main__':
    sys.exit(main())
