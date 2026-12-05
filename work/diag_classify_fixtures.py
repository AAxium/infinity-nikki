"""离线诊断：用 tests/images 里的实机截图验证 daily_ui.classify() 的判据。

不需要游戏在运行，也不需要窗口前台。目的：
  1. 每张已知界面的截图，classify() 是否给出正确状态？
  2. 如果错了，是哪条 KEY 没命中 / 被谁抢先命中？

跑法：
    .venv-runtime\\Scripts\\python.exe work\\diag_classify_fixtures.py
"""
import sys
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

IMAGES = ROOT / 'tests' / 'images'

# 截图 -> 期望状态
EXPECT = {
    'world.png': 'world',
    'map.png': 'map',
    'dig.png': 'dig',
    'photo.png': None,        # 大喵相机，classify 目前没有对应状态
    'purple-rocks.png': None,
    'shards.png': None,
    'shore-flowers.png': None,
    'star-map.png': None,
    'valley-overview.png': None,
}


def flatten(raw):
    """onnxocr 返回嵌套结构 [[[box,(text,score)],...]]，必须递归拍平。"""
    out = []

    def walk(node):
        if isinstance(node, (list, tuple)):
            if (len(node) == 2 and isinstance(node[1], (list, tuple))
                    and len(node[1]) == 2 and isinstance(node[1][0], str)):
                out.append(node[1][0])
                return
            for child in node:
                walk(child)

    walk(raw)
    return out


def main():
    import cv2
    from ok import OK
    from config import config
    from tasks import daily_ui

    settings = dict(config)
    settings['gui'] = None
    settings['use_gui'] = False
    settings['mcp'] = dict(settings.get('mcp') or {})
    settings['mcp']['enabled'] = False
    settings['windows'] = None

    runtime = OK(settings)
    try:
        ocr = runtime.task_executor.ocr_lib()

        print('=' * 78)
        print('判据表')
        print('=' * 78)
        for label, keys in (('DIG', daily_ui.DIG_KEYS), ('MAP', daily_ui.MAP_KEYS),
                            ('PEARPAL', daily_ui.PEARPAL_KEYS), ('WORLD', daily_ui.WORLD_KEYS)):
            print(f'  {label:8} {keys}')

        results = []
        for name, want in EXPECT.items():
            path = IMAGES / name
            if not path.is_file():
                print(f'\n--- {name}: 缺失，跳过')
                continue
            frame = cv2.imread(str(path))
            if frame is None:
                print(f'\n--- {name}: 读不出图，跳过')
                continue

            texts = flatten(ocr.ocr(frame))
            got = daily_ui.classify(texts)

            # 逐条判据命中情况
            hits = {}
            for label, keys in (('DIG', daily_ui.DIG_KEYS), ('MAP', daily_ui.MAP_KEYS),
                                ('PEARPAL', daily_ui.PEARPAL_KEYS), ('WORLD', daily_ui.WORLD_KEYS)):
                hits[label] = [k for k in keys if any(k in t for t in texts)]

            ok = (want is None) or (got == want)
            mark = 'OK ' if ok else 'BAD'
            results.append((name, want, got, ok))

            print(f'\n--- {name}  {mark}  期望={want} 实际={got}')
            print(f'    OCR {len(texts)} 段')
            for label in ('DIG', 'MAP', 'PEARPAL', 'WORLD'):
                if hits[label]:
                    print(f'    {label:8} 命中: {hits[label]}')
            if not any(hits.values()):
                print('    所有判据均未命中 -> unknown')
            print(f'    文字: {" | ".join(texts[:18])}')

        print('\n' + '=' * 78)
        print('汇总')
        print('=' * 78)
        bad = [r for r in results if not r[3]]
        for name, want, got, ok in results:
            print(f'  {"PASS" if ok else "FAIL"}  {name:22} 期望={want} 实际={got}')
        print(f'\n{len(results) - len(bad)}/{len(results)} 通过')
        return 0 if not bad else 1
    finally:
        runtime.quit()


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(2)
