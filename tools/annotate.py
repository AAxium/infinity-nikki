"""人工标注工具：给数据集帧标角色脚底、角色框、目标与干扰物。

坐标一律写**原始图片像素**（不做任何缩放换算）。
评估工具负责换算到 960×540 内部坐标。

用法：
    python tools/annotate.py                     # 从第一张未标注的图开始
    python tools/annotate.py --dir dataset/frames/xxx
    python tools/annotate.py --file dataset/frames/xxx/a.png
    python tools/annotate.py --verify            # 只校验，不开界面
    python tools/annotate.py --list-classes

界面操作：
    鼠标左键拖拽   画框（按当前模式）
    右键           删除鼠标位置下的标注
    [ / ]          上一张 / 下一张
    1..9           切换模式
    f              标脚底（单击）
    s              保存
    Esc            退出（有未保存改动会提示）
"""
import argparse
import hashlib
import json
import sys
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk

ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / 'dataset'
LABELS = DATASET / 'labels.json'

TARGET_KINDS = ('dust', 'crystal', 'soul')
NEGATIVE_KINDS = ('flower_blue', 'flower_field', 'rock_purple', 'vfx', 'ui', 'other')

# 模式表：key 是快捷键数字
MODES = [
    ('target', 'dust'),
    ('target', 'crystal'),
    ('target', 'soul'),
    ('negative', 'flower_blue'),
    ('negative', 'flower_field'),
    ('negative', 'rock_purple'),
    ('negative', 'vfx'),
    ('negative', 'ui'),
    ('player_bbox', None),
]
FEET_MODE = 'feet'

COLORS = {
    'dust': '#00e5ff',
    'crystal': '#ffd54f',
    'soul': '#b388ff',
    'flower_blue': '#ff5252',
    'flower_field': '#ff8a65',
    'rock_purple': '#ff4081',
    'vfx': '#ffab40',
    'ui': '#9e9e9e',
    'other': '#616161',
    'player_bbox': '#69f0ae',
    'feet': '#ff1744',
}

SCENES = ('shore_day', 'shore_night', 'shore_dusk', 'inland_day', 'inland_night',
          'flower_field', 'rock_area', 'multi_target', 'map_overview',
          'near_target', 'far_target', 'vfx', 'unknown')
PITCHES = ('level', 'down', 'up')
LIGHTS = ('day', 'dusk', 'night')


# ---------------- 数据 ----------------

def load_labels():
    if LABELS.is_file():
        try:
            data = json.loads(LABELS.read_text(encoding='utf-8'))
            if isinstance(data, dict) and 'images' in data:
                return data
        except Exception:
            pass
    return {'version': 1, 'images': []}


def save_labels(data):
    LABELS.parent.mkdir(parents=True, exist_ok=True)
    LABELS.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def blank_entry(path, width, height, scene='unknown'):
    return dict(
        file=str(path.relative_to(ROOT)).replace('\\', '/'),
        width=int(width), height=int(height),
        scene=scene, sha256=None,
        camera_pitch='level', lighting='day',
        player=dict(feet=None, bbox=None, occluded=False, note=''),
        targets=[], negatives=[],
        annotated_at=None,
    )


def collect_frames(target_dir=None, single=None):
    """收集待标注图片。

    跳过 `_rejected_*` 目录：那些是被剔除的静止帧/分辨率不符帧，
    不应进入标注流程，否则会污染数据集统计。
    """
    if single:
        p = Path(single)
        if not p.is_absolute():
            p = ROOT / p
        return [p] if p.is_file() else []
    base = Path(target_dir) if target_dir else (DATASET / 'frames')
    if not base.is_absolute():
        base = ROOT / base
    if not base.is_dir():
        return []
    out = []
    for ext in ('*.png', '*.jpg', '*.jpeg', '*.bmp'):
        for p in sorted(base.rglob(ext)):
            parts = p.parts
            if any(part.startswith('_rejected') for part in parts):
                continue
            out.append(p)
    return sorted(out)


def is_annotated(entry):
    if not entry:
        return False
    return bool(entry.get('annotated_at'))


# ---------------- GUI ----------------

class Annotator:
    def __init__(self, root, frames, labels, start_index=0):
        self.root = root
        self.frames = frames
        self.labels = labels
        self.index = start_index
        self.mode_idx = 0
        self.dirty = False
        self.entry = None
        self.photo = None
        self.scale = 1.0
        self.offset = (0, 0)
        self.drag_start = None
        self.drag_rect = None

        self.by_file = {e['file']: e for e in labels['images']}

        root.title('V3 数据集标注')
        root.configure(bg='#1e1e1e')

        bar = tk.Frame(root, bg='#252526')
        bar.pack(side=tk.TOP, fill=tk.X)

        self.info = tk.Label(bar, text='', bg='#252526', fg='#d4d4d4',
                             font=('Consolas', 10), anchor='w')
        self.info.pack(side=tk.LEFT, padx=8, pady=4)

        self.mode_label = tk.Label(bar, text='', bg='#252526', fg='#4fc3f7',
                                   font=('Consolas', 10, 'bold'), anchor='e')
        self.mode_label.pack(side=tk.RIGHT, padx=8)

        self.canvas = tk.Canvas(root, bg='#111111', highlightthickness=0,
                                cursor='crosshair')
        self.canvas.pack(fill=tk.BOTH, expand=True)

        meta = tk.Frame(root, bg='#252526')
        meta.pack(side=tk.BOTTOM, fill=tk.X)

        tk.Label(meta, text='场景', bg='#252526', fg='#d4d4d4').pack(side=tk.LEFT, padx=(8, 2))
        self.scene_var = tk.StringVar()
        scene_box = ttk.Combobox(meta, textvariable=self.scene_var, values=SCENES,
                                 width=14, state='readonly')
        scene_box.pack(side=tk.LEFT)
        scene_box.bind('<<ComboboxSelected>>', lambda e: self._on_meta())

        tk.Label(meta, text='俯仰', bg='#252526', fg='#d4d4d4').pack(side=tk.LEFT, padx=(12, 2))
        self.pitch_var = tk.StringVar()
        pitch_box = ttk.Combobox(meta, textvariable=self.pitch_var, values=PITCHES,
                                 width=7, state='readonly')
        pitch_box.pack(side=tk.LEFT)
        pitch_box.bind('<<ComboboxSelected>>', lambda e: self._on_meta())

        tk.Label(meta, text='光照', bg='#252526', fg='#d4d4d4').pack(side=tk.LEFT, padx=(12, 2))
        self.light_var = tk.StringVar()
        light_box = ttk.Combobox(meta, textvariable=self.light_var, values=LIGHTS,
                                 width=7, state='readonly')
        light_box.pack(side=tk.LEFT)
        light_box.bind('<<ComboboxSelected>>', lambda e: self._on_meta())

        self.status = tk.Label(meta, text='', bg='#252526', fg='#9cdcfe',
                               font=('Consolas', 9))
        self.status.pack(side=tk.RIGHT, padx=8)

        root.bind('<Key>', self.on_key)
        self.canvas.bind('<ButtonPress-1>', self.on_press)
        self.canvas.bind('<B1-Motion>', self.on_drag)
        self.canvas.bind('<ButtonRelease-1>', self.on_release)
        self.canvas.bind('<Button-3>', self.on_right)
        self.canvas.bind('<Configure>', lambda e: self.redraw())

        self.load_current()

    # ---- 图片 ----

    def current_path(self):
        if not self.frames:
            return None
        return self.frames[self.index]

    def load_current(self):
        import cv2
        from PIL import Image, ImageTk

        path = self.current_path()
        if path is None:
            self.info.config(text='没有可标注的图片')
            return
        img = cv2.imread(str(path))
        if img is None:
            self.info.config(text=f'读不出图片：{path.name}')
            return
        h, w = img.shape[:2]

        key = str(path.relative_to(ROOT)).replace('\\', '/')
        entry = self.by_file.get(key)
        if entry is None:
            entry = blank_entry(path, w, h)
            self.by_file[key] = entry
        self.entry = entry

        self.scene_var.set(entry.get('scene', 'unknown'))
        self.pitch_var.set(entry.get('camera_pitch', 'level'))
        self.light_var.set(entry.get('lighting', 'day'))

        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        self.pil = Image.fromarray(rgb)
        self.img_size = (w, h)
        self.redraw()

    def fit_scale(self):
        cw = max(1, self.canvas.winfo_width())
        ch = max(1, self.canvas.winfo_height())
        iw, ih = self.img_size
        s = min(cw / iw, ch / ih, 1.0)
        return s

    def redraw(self):
        from PIL import Image, ImageTk

        if self.entry is None:
            return
        self.canvas.delete('all')
        cw = max(1, self.canvas.winfo_width())
        ch = max(1, self.canvas.winfo_height())
        s = self.fit_scale()
        self.scale = s
        iw, ih = self.img_size
        dw, dh = int(iw * s), int(ih * s)
        ox, oy = (cw - dw) // 2, (ch - dh) // 2
        self.offset = (ox, oy)

        resized = self.pil.resize((dw, dh), Image.LANCZOS)
        self.photo = ImageTk.PhotoImage(resized)
        self.canvas.create_image(ox, oy, anchor='nw', image=self.photo)

        def to_canvas(x, y):
            return ox + x * s, oy + y * s

        e = self.entry
        # 角色框
        if e['player'].get('bbox'):
            x1, y1, x2, y2 = e['player']['bbox']
            cx1, cy1 = to_canvas(x1, y1)
            cx2, cy2 = to_canvas(x2, y2)
            self.canvas.create_rectangle(cx1, cy1, cx2, cy2,
                                         outline=COLORS['player_bbox'], width=2, dash=(6, 3))
        # 脚底
        if e['player'].get('feet'):
            fx, fy = to_canvas(*e['player']['feet'])
            self.canvas.create_line(fx - 10, fy, fx + 10, fy, fill=COLORS['feet'], width=2)
            self.canvas.create_line(fx, fy - 10, fx, fy + 10, fill=COLORS['feet'], width=2)
            self.canvas.create_text(fx + 14, fy - 10, text='feet', anchor='w',
                                    fill=COLORS['feet'], font=('Consolas', 9))
        # 目标
        for t in e['targets']:
            self._draw_box(t, t.get('kind', 'dust'), to_canvas, prefix=f"T{t.get('id')}")
        # 干扰物
        for n in e['negatives']:
            self._draw_box(n, n.get('kind', 'other'), to_canvas, prefix='N')

        if self.drag_rect:
            x1, y1, x2, y2 = self.drag_rect
            self.canvas.create_rectangle(x1, y1, x2, y2, outline='#ffffff', width=1)

        self._refresh_text()

    def _draw_box(self, item, kind, to_canvas, prefix=''):
        bbox = item.get('bbox')
        if not bbox:
            return
        x1, y1, x2, y2 = bbox
        cx1, cy1 = to_canvas(x1, y1)
        cx2, cy2 = to_canvas(x2, y2)
        color = COLORS.get(kind, '#ffffff')
        # 提案用虚线，人工标注用实线，一眼能区分
        dashed = bool(item.get('proposal'))
        self.canvas.create_rectangle(cx1, cy1, cx2, cy2, outline=color, width=2,
                                     dash=(4, 3) if dashed else ())
        label = f'{prefix}:{kind}' + ('?' if dashed else '')
        self.canvas.create_text(cx1 + 2, cy1 - 8, text=label, anchor='w',
                                fill=color, font=('Consolas', 8))

    def _refresh_text(self):
        e = self.entry
        total = len(self.frames)
        name = self.current_path().name if self.current_path() else '-'
        marked = '已标注' if is_annotated(e) else '未标注'
        self.info.config(
            text=f'[{self.index + 1}/{total}] {name}  {self.img_size[0]}x{self.img_size[1]}  '
                 f'{marked}  目标{len(e["targets"])} 干扰{len(e["negatives"])}')
        mode = MODES[self.mode_idx]
        prop = sum(1 for t in e['targets'] if t.get('proposal'))
        hint = f'  ★{prop}个提案待审' if prop else ''
        self.mode_label.config(text=f'模式 {self.mode_idx + 1}: {mode[1] or mode[0]}'
                                    f'{hint}  (f=脚底 右键=删)')
        self.status.config(text='● 未保存' if self.dirty else '')

    # ---- 事件 ----

    def _to_image(self, cx, cy):
        ox, oy = self.offset
        s = self.scale or 1.0
        x = (cx - ox) / s
        y = (cy - oy) / s
        iw, ih = self.img_size
        return max(0.0, min(iw, x)), max(0.0, min(ih, y))

    def on_press(self, event):
        self.drag_start = (event.x, event.y)
        self.drag_rect = (event.x, event.y, event.x, event.y)

    def on_drag(self, event):
        if self.drag_start is None:
            return
        x0, y0 = self.drag_start
        self.drag_rect = (x0, y0, event.x, event.y)
        self.redraw()

    def on_release(self, event):
        if self.drag_start is None:
            return
        x0, y0 = self.drag_start
        x1, y1 = event.x, event.y
        self.drag_start = None
        self.drag_rect = None
        if abs(x1 - x0) < 4 or abs(y1 - y0) < 4:
            self.redraw()
            return

        ix0, iy0 = self._to_image(min(x0, x1), min(y0, y1))
        ix1, iy1 = self._to_image(max(x0, x1), max(y0, y1))
        bbox = [round(ix0), round(iy0), round(ix1), round(iy1)]

        mode, kind = MODES[self.mode_idx]
        if mode == 'player_bbox':
            self.entry['player']['bbox'] = bbox
        elif mode == 'target':
            nid = 1 + max([t.get('id', 0) for t in self.entry['targets']] or [0])
            self.entry['targets'].append(dict(id=nid, kind=kind, bbox=bbox, visible=True))
        else:
            self.entry['negatives'].append(dict(kind=kind, bbox=bbox))
        self.dirty = True
        self.redraw()

    def on_right(self, event):
        ix, iy = self._to_image(event.x, event.y)

        def inside(bbox):
            if not bbox:
                return False
            x1, y1, x2, y2 = bbox
            return x1 <= ix <= x2 and y1 <= iy <= y2

        for t in list(self.entry['targets']):
            if inside(t.get('bbox')):
                self.entry['targets'].remove(t)
                self.dirty = True
                self.redraw()
                return
        for n in list(self.entry['negatives']):
            if inside(n.get('bbox')):
                self.entry['negatives'].remove(n)
                self.dirty = True
                self.redraw()
                return
        if inside(self.entry['player'].get('bbox')):
            self.entry['player']['bbox'] = None
            self.dirty = True
            self.redraw()

    def on_key(self, event):
        k = event.keysym.lower()
        if k == 'escape':
            self.quit()
        elif k == 'bracketleft':
            self.navigate(-1)
        elif k == 'bracketright':
            self.navigate(1)
        elif k == 's':
            self.save()
        elif k == 'f':
            self.place_feet()
        elif k == 'a':
            self.accept_all_proposals()
        elif k == 'z':
            self.reject_all_proposals()
        elif k.isdigit() and 1 <= int(k) <= len(MODES):
            self.mode_idx = int(k) - 1
            self._refresh_text()
        elif k == 'd':
            self.entry['player']['occluded'] = not self.entry['player'].get('occluded')
            self.dirty = True
            self._refresh_text()

    def accept_all_proposals(self):
        """把本帧所有提案转成人工标注（去掉 proposal 标记）。

        只在本帧确实是这一批提案时用。若提案有错，先右键删掉错的再按 a。
        """
        n = 0
        for t in self.entry['targets']:
            if t.get('proposal'):
                t.pop('proposal', None)
                n += 1
        if self.entry['player'].get('proposal'):
            self.entry['player'].pop('proposal', None)
            n += 1
        if n:
            self.dirty = True
            self.status.config(text=f'已接受 {n} 个提案（记得 s 保存）', fg='#69f0ae')
        else:
            self.status.config(text='本帧没有提案', fg='#9cdcfe')
        self.redraw()

    def reject_all_proposals(self):
        """清空本帧所有提案，从头标。"""
        before = len(self.entry['targets'])
        self.entry['targets'] = [t for t in self.entry['targets'] if not t.get('proposal')]
        if self.entry['player'].get('proposal'):
            self.entry['player'].pop('proposal', None)
            self.entry['player']['feet'] = None
        n = before - len(self.entry['targets'])
        self.dirty = True
        self.status.config(text=f'已丢弃 {n} 个提案', fg='#ffab40')
        self.redraw()

    def place_feet(self):
        """用鼠标当前位置标脚底：把最后悬停位置换算成原图坐标。"""
        x = self.canvas.winfo_pointerx() - self.canvas.winfo_rootx()
        y = self.canvas.winfo_pointery() - self.canvas.winfo_rooty()
        ix, iy = self._to_image(x, y)
        self.entry['player']['feet'] = [round(ix), round(iy)]
        self.dirty = True
        self.redraw()

    def _on_meta(self):
        self.entry['scene'] = self.scene_var.get()
        self.entry['camera_pitch'] = self.pitch_var.get()
        self.entry['lighting'] = self.light_var.get()
        self.dirty = True
        self._refresh_text()

    def navigate(self, delta):
        if self.dirty:
            if not messagebox.askyesno('未保存', '当前标注未保存，切换前保存吗？'):
                pass
            else:
                self.save()
        new = self.index + delta
        if 0 <= new < len(self.frames):
            self.index = new
            self.dirty = False
            self.load_current()

    def save(self):
        if self.entry is None:
            return
        e = self.entry
        path = self.current_path()
        e['scene'] = self.scene_var.get()
        e['camera_pitch'] = self.pitch_var.get()
        e['lighting'] = self.light_var.get()
        if e.get('sha256') is None and path and path.is_file():
            e['sha256'] = sha256_of(path)
        e['annotated_at'] = datetime.now().isoformat(timespec='seconds')

        # 同步进 labels.json（按 file 去重）
        images = self.labels['images']
        for i, item in enumerate(images):
            if item['file'] == e['file']:
                images[i] = e
                break
        else:
            images.append(e)
        save_labels(self.labels)
        self.dirty = False
        self._refresh_text()
        self.status.config(text='已保存', fg='#69f0ae')

    def quit(self):
        if self.dirty:
            ans = messagebox.askyesnocancel('未保存', '有未保存的标注，保存后退出？')
            if ans is None:
                return
            if ans:
                self.save()
        self.root.destroy()


# ---------------- 校验 ----------------

def verify(labels):
    problems = []
    images = labels.get('images', [])
    for e in images:
        f = e.get('file')
        path = ROOT / f if f else None
        if not path or not path.is_file():
            problems.append(f'{f}: 图片不存在')
            continue
        import cv2
        img = cv2.imread(str(path))
        if img is None:
            problems.append(f'{f}: 读不出')
            continue
        h, w = img.shape[:2]
        if (e.get('width'), e.get('height')) != (w, h):
            problems.append(f'{f}: 记录尺寸 {e.get("width")}x{e.get("height")} '
                            f'与实际 {w}x{h} 不符')
        for t in e.get('targets', []):
            if t.get('kind') not in TARGET_KINDS:
                problems.append(f'{f}: 目标类别非法 {t.get("kind")}')
            problems.extend(_check_bbox(f, t.get('bbox'), w, h, 'target'))
        for n in e.get('negatives', []):
            if n.get('kind') not in NEGATIVE_KINDS:
                problems.append(f'{f}: 干扰类别非法 {n.get("kind")}')
            problems.extend(_check_bbox(f, n.get('bbox'), w, h, 'negative'))
        p = e.get('player') or {}
        if p.get('bbox'):
            problems.extend(_check_bbox(f, p['bbox'], w, h, 'player'))
        if p.get('feet'):
            fx, fy = p['feet']
            if not (0 <= fx <= w and 0 <= fy <= h):
                problems.append(f'{f}: 脚底越界 {p["feet"]} (图 {w}x{h})')
    return problems


def _check_bbox(f, bbox, w, h, tag):
    out = []
    if not bbox:
        return out
    if len(bbox) != 4:
        return [f'{f}: {tag} bbox 长度不是 4: {bbox}']
    x1, y1, x2, y2 = bbox
    if not (0 <= x1 < x2 <= w and 0 <= y1 < y2 <= h):
        out.append(f'{f}: {tag} bbox 非法或越界 {bbox} (图 {w}x{h})')
    return out


def main():
    ap = argparse.ArgumentParser(description='V3 数据集人工标注')
    ap.add_argument('--dir', default=None, help='只标注该目录下的图片')
    ap.add_argument('--file', default=None, help='只标注这一张')
    ap.add_argument('--verify', action='store_true', help='只校验已有标注，不开界面')
    ap.add_argument('--list-classes', action='store_true', help='列出类别后退出')
    ap.add_argument('--from-proposals', action='store_true',
                    help='只列出有预标注提案的帧（审阅模式）')
    args = ap.parse_args()

    if args.list_classes:
        print('目标类别:', ', '.join(TARGET_KINDS))
        print('干扰类别:', ', '.join(NEGATIVE_KINDS))
        print('模式:')
        for i, (mode, kind) in enumerate(MODES, 1):
            print(f'  {i}  {mode}:{kind or "-"}')
        print(f'  f  脚底（鼠标位置单击）')
        return 0

    labels = load_labels()

    if args.verify:
        problems = verify(labels)
        if not problems:
            print(f'校验通过：{len(labels.get("images", []))} 张图无问题')
            return 0
        print(f'发现 {len(problems)} 个问题：')
        for p in problems[:80]:
            print('  -', p)
        if len(problems) > 80:
            print(f'  …还有 {len(problems) - 80} 个')
        return 1

    frames = collect_frames(args.dir, args.file)
    if not frames:
        print('没有找到图片。先用 tools/capture_dataset.py 采集，'
              '或用 --dir 指向已有目录。')
        return 2

    # 审阅模式：只保留有提案且未人工标注的帧
    if args.from_proposals:
        prop_files = {e['file'] for e in labels['images']
                      if any(t.get('proposal') for t in e.get('targets', []))
                      or (e.get('player') or {}).get('proposal')}
        if not prop_files:
            print('没有待审阅的提案。先跑：python tools/preannotate.py')
            return 2
        frames = [p for p in frames
                  if str(p.relative_to(ROOT)).replace('\\', '/') in prop_files]
        if not frames:
            print('提案帧都不在当前筛选范围内。')
            return 2
        print(f'审阅模式：{len(frames)} 帧有提案')
        print('  a = 接受本帧全部提案    z = 丢弃本帧全部提案')
        print('  右键 = 删单个框        s = 保存        ] = 下一帧')

    # 从第一张未标注的开始
    start = 0
    for i, p in enumerate(frames):
        key = str(p.relative_to(ROOT)).replace('\\', '/')
        if not is_annotated({e['file']: e for e in labels['images']}.get(key)):
            start = i
            break

    root = tk.Tk()
    root.geometry('1280x800')
    Annotator(root, frames, labels, start)
    root.mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
