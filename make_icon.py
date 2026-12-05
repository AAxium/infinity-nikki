"""生成桌面应用的 .ico：星之魄金环 + 深空紫底，与设计系统同色。

跑法：
    .venv-runtime\\Scripts\\python.exe make_icon.py
产出：
    assets/star-console.ico  (16/32/48/64/128/256 多尺寸)
    assets/star-console.png  (512，用于预览)
"""
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
OUT = ROOT / 'assets'
SIZE = 1024  # 先画大图再降采样，边缘才干净

BG_TOP = (23, 19, 41)      # --card  #171329
BG_BOTTOM = (11, 10, 20)   # --bg    #0B0A14
GOLD = (242, 197, 114)     # --gold  #F2C572
VIOLET = (201, 166, 255)   # --violet
TEAL = (111, 227, 210)     # --teal


def lerp(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def rounded_mask(size, radius):
    mask = Image.new('L', (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1),
                                           radius=radius, fill=255)
    return mask


def star_points(cx, cy, outer, inner, spikes=8, rotation=-90):
    import math
    pts = []
    for i in range(spikes * 2):
        angle = math.radians(rotation + i * 180 / spikes)
        r = outer if i % 2 == 0 else inner
        pts.append((cx + math.cos(angle) * r, cy + math.sin(angle) * r))
    return pts


def build():
    size = SIZE
    img = Image.new('RGB', (size, size), BG_BOTTOM)
    draw = ImageDraw.Draw(img)
    # 垂直渐变底
    for y in range(size):
        draw.line([(0, y), (size, y)], fill=lerp(BG_TOP, BG_BOTTOM, y / size))
    # 右上角紫色光晕（与页面底色同构图）
    glow = Image.new('RGB', (size, size), (0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((-size * .15, -size * .4, size * .85, size * .6), fill=(46, 32, 74))
    gd.ellipse((size * .55, size * .55, size * 1.3, size * 1.3), fill=(18, 40, 44))
    img = Image.blend(img, glow, .55)
    draw = ImageDraw.Draw(img)

    cx = cy = size / 2
    # 金色主星（星之魄）
    draw.polygon(star_points(cx, cy, size * .34, size * .125), fill=GOLD)
    # 回旋环，暗色内圈让星形透气
    ring = size * .40
    draw.ellipse((cx - ring, cy - ring, cx + ring, cy + ring), outline=VIOLET, width=int(size * .022))
    # 三个青色刻点：传送塔
    import math
    for angle in (-90, 30, 150):
        a = math.radians(angle)
        px = cx + math.cos(a) * ring
        py = cy + math.sin(a) * ring
        r = size * .034
        draw.ellipse((px - r, py - r, px + r, py + r), fill=TEAL)

    img = img.convert('RGBA')
    img.putalpha(rounded_mask(size, int(size * .22)))
    OUT.mkdir(parents=True, exist_ok=True)
    img.resize((512, 512), Image.LANCZOS).save(OUT / 'star-console.png')
    sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]
    img.resize((256, 256), Image.LANCZOS).save(OUT / 'star-console.ico', format='ICO',
                                               sizes=sizes)
    return OUT / 'star-console.ico', OUT / 'star-console.png'


if __name__ == '__main__':
    ico, png = build()
    print('ico:', ico, ico.stat().st_size, 'bytes')
    print('png:', png, png.stat().st_size, 'bytes')
