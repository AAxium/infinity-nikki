# V3 数据集

局部视觉定位与闭环控制的基准数据集。**这是 V3.1 的硬门禁**：没有数据，
后面所有精度指标都无从谈起。

## 目录结构

```
dataset/
├── README.md          本文件
├── labels.json        全部标注（唯一真源）
├── splits.json        train/val/test 划分
├── frames/            原始截图（PNG，原始分辨率）
└── manifest.json      采集清单（时间/分辨率/场景/哈希）
```

## 两条硬规矩

### 1. 标注一律使用**原始图片坐标**

项目里截图分辨率不统一：

| 分辨率 | 张数 | 例子 |
|---|---|---|
| 1920×1080 | 4 | `world.png` `map.png` `dig.png` `photo.png` |
| 960×540 | 5 | `shards.png` `star-map.png` `purple-rocks.png` … |

所以标注**永远写原图像素**，由 `tools/eval.py` 负责换算到 960×540 内部坐标。
这样标注不会因为内部实现换分辨率而失效。

### 2. 划分按**场景**分层，禁止相邻帧跨集合

同一场景的连续帧必须整体落在同一个集合里，否则模型会「见过」测试画面，
指标虚高。`tools/eval.py` 会校验这一点并在违规时拒绝出报告。

## 标注 schema

```jsonc
{
  "version": 1,
  "images": [
    {
      "file": "frames/2026-12-05_143000/world_000001.png",
      "width": 1920,
      "height": 1080,
      "scene": "shore_day",          // 场景标签，划分按它分层
      "sha256": "…",                 // 与 manifest 一致
      "camera_pitch": "level",       // level | down | up
      "lighting": "day",             // day | dusk | night
      "player": {
        "feet": [960, 812],          // 原图坐标；null = 不可见
        "bbox": [820, 380, 1120, 830],
        "occluded": false,
        "note": "裙摆遮脚，脚底由阴影推断"
      },
      "targets": [
        {"id": 1, "kind": "dust", "bbox": [420, 700, 452, 726], "visible": true}
      ],
      "negatives": [
        {"kind": "flower_blue", "bbox": [1200, 600, 1240, 640]},
        {"kind": "rock_purple", "bbox": [200, 500, 320, 620]}
      ]
    }
  ]
}
```

### 目标类别（targets.kind）

| kind | 含义 |
|---|---|
| `dust` | 星光微尘（地面散落物） |
| `crystal` | 星光结晶 |
| `soul` | 星之魄（地图紫色星形标记） |

### 干扰物类别（negatives.kind）

| kind | 含义 | 为什么必须 |
|---|---|---|
| `flower_blue` | 蓝色花朵 | 与微尘同色系，最易混 |
| `flower_field` | 紫色花田（成片） | 现有「周围紫占比」规则在此失效 |
| `rock_purple` | 紫色岩石 / 水晶矿脉 | 静态有高光，与微尘同色 |
| `vfx` | 技能 / 拾取特效 | 高亮 + 快速变化 |
| `ui` | 界面图标 / 文字 | 验证固定区域裁剪的替代方案 |
| `other` | 其他干扰 | 兜底 |

## 三个统计单位（必须分清）

早期版本把「目标」和「帧」混着说，导致类别相加（150+260=410）与门禁
（170+330=500）对不上。**从 2026-12-05 起，所有数字必须标明单位**：

| 单位 | 符号 | 定义 | 例子 |
|---|---|---|---|
| 图片帧数 | `frames` | 采集了多少张图片 | 采集 500 张 = 500 frames |
| 目标实例数 | `instances` | 图中有多少个真实目标/干扰物 | 一张图 3 个晶体 = 3 instances |
| 标注框数 | `boxes` | 实际画了多少个框 | 3 个晶体画 3 个框 = 3 boxes |

正常情况下 `instances == boxes`。两者不等说明**漏标或错标**，
`tools/eval.py` 会单独报告差值。

### 门禁口径（修正后）

| 指标 | 单位 | 门槛 |
|---|---|---|
| 采集总量 | `frames` | ≥ 500 |
| 正样本 | `instances` | ≥ 170 |
| 负样本 | `instances` | ≥ 330 |
| 脚底标注覆盖 | `frames` | ≥ 90% 的已标注帧 |
| 多目标同屏 | `frames` | ≥ 20 帧且每帧 ≥3 个目标 |
| 场景覆盖 | 种 | ≥ 8 |

> **多目标帧不能折算成实例数。** 20 帧多目标帧只是场景覆盖要求，
> 不抵扣 170/330 的实例门槛。

## 目标样本量（按实例数计）

| 类别 | 目标（instances） | 当前 |
|---|---|---|
| dust | ≥80 | 0 |
| crystal | ≥40 | 0 |
| soul | ≥30 | 0 |
| **正样本合计** | **≥150** | **0** |
| flower_blue | ≥60 | 0 |
| flower_field | ≥40 | 0 |
| rock_purple | ≥50 | 0 |
| vfx | ≥40 | 0 |
| ui | ≥30 | 0 |
| other | ≥20 | 0 |
| **负样本合计** | **≥240** | **0** |

### 150+240 与门禁 170+330 的关系

类别明细是**最低分项要求**，门禁是**总量要求**，两者不矛盾：

- 分项加起来是 150/240，这是「每一类至少要有这么多」的下限；
- 门禁 170/330 是「总量至少这么多」；
- 差额（正样本 +20、负样本 +90）由「纯背景帧」和「未归入固定类别的
  真实场景干扰」补齐，不预设具体类别。

**为什么门禁高于分项和**：实际采集时一定会遇到分类表没覆盖的干扰物
（水面反光、NPC 衣物、宠物、UI 动画等）。留出余量避免「为了凑分类表
而硬塞错误类别」。

采集完成后以 `tools/eval.py` 的实际统计为准，不靠手算。

## 采集批次（session）

同一场景可能多次采集，同一批次内的相邻帧高度相似。划分时除了按 `scene`
分层，还要避免**同一 session 跨集合**。

`capture_dataset.py` 每次运行写一个 `session_id`（时间戳+场景），
`eval.py --write-splits` 会同时按 `(scene, session_id)` 分组分配。

## 采集

```powershell
$py = "<项目父目录>\.venv-runtime\Scripts\python.exe"
cd <项目父目录>\infinity-nikki

# 采集到默认目录 dataset/frames/<时间戳>_<场景>/
& $py tools\capture_dataset.py --scene shore_day --count 60

# 指定目录与间隔
& $py tools\capture_dataset.py --out dataset\frames\my_run --scene shore_night --interval 0.5

# 采集中：Enter 暂停/继续，q 停止
```

采集器**只读**：不发键鼠、不移动窗口、不改游戏状态。
游戏不在前台或截图失败会直接报错，不会写入假截图。

每次采集自动写 `session_id`（`<时间戳>_<场景>`），划分时用于避免
同批次相似帧跨集合。

## 标注

```powershell
& $py tools\annotate.py                      # 从第一张未标注的图开始
& $py tools\annotate.py --file frames/xxx.png # 指定图片
& $py tools\annotate.py --verify             # 只校验已有标注
```

## 评估

```powershell
& $py tools\eval.py                          # 全量报告
& $py tools\eval.py --gate                   # 只看 V3.1 硬门禁（不通过退出码 1）
& $py tools\eval.py --split test             # 只跑测试集
& $py tools\eval.py --check-leak             # 只检查划分泄漏
& $py tools\eval.py --write-splits           # 按 scene+session 重新划分
```

## 与现有测试的关系

`dataset/` 与 `tools/` 是**新增**内容，不参与 `python -m unittest discover -s tests`。
现有 118 项测试不受影响，这是刻意的：V3.0 不碰任何旧代码。
