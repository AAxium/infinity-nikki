# tools/ 数据集工具

V3.0 阶段新增的离线工具。**全部不操作游戏**（`capture_dataset.py` 只读截图，
其余纯离线）。

## 工具一览

| 工具 | 用途 | 需要游戏 |
|---|---|---|
| `capture_dataset.py` | 只读采集游戏画面到 `dataset/frames/` | ✅ 需要前台 |
| `preannotate.py` | 用现有检测器生成**提案**供人工审阅（非真值） | ❌ |
| `annotate.py` | 人工标注脚底/目标/干扰物 | ❌ |
| `eval.py` | 评估脚底误差、检测 P/R、假阳性、重复检测 | ❌ |
| `replay.py` | 在数据集上批量跑检测器，输出可视化 | ❌ |
| `seed_dataset.py` | 把 `tests/images` 的旧夹具导入数据集 | ❌ |

## 预标注：提案 ≠ 真值

`preannotate.py` 用 `tasks/dust_vision` 的现有检测器生成提案框。**这不能当标注用**：
V3.1 正是要评估/替换这些检测器，拿它的输出当真值再用它评估，是循环论证。

防护机制（已写进测试）：

| 防护 | 实现 |
|---|---|
| 提案不写 `annotated_at` | `preannotate.py` 显式置 `None` |
| 提案带 `proposal: true` 标记 | 每个框和脚底都有 |
| `eval.py` 忽略带标记的帧 | `is_annotated()` 双重检查 |
| 脚底提案不计入覆盖率 | 只在无 `proposal` 标记时计 `feet_labeled` |

只有人工在 `annotate.py` 里按 `a` 接受、或重新画框并 `s` 保存，才会清除标记并写 `annotated_at`。

### 为什么值得做

从零画框约 3–5 秒/个，审阅提案约 0.5 秒/个。500 个样本从 40 分钟降到 5 分钟。
且提案错的地方正是检测器弱点，审阅时最容易发现。

## 与现有工具的关系

项目 `work/` 下已有一批诊断脚本，本目录**不复用也不修改**它们：

| 现有 | 差异 |
|---|---|
| `work/grab.py` | 一次性截屏 + OCR，无循环、无哈希、无元数据 |
| `work/observe_screen.py` | 一次性观测界面，无批量采集 |
| `work/verify_capture.py` | 验证截屏后端可用，不是数据集采集 |

`capture_dataset.py` 复用它们的 **OK 运行时建立方式**，但增加了：循环采集、
暂停/继续、SHA-256、清单登记、失败明确报错。

## 完整流程

```powershell
$py = "<项目父目录>\.venv-runtime\Scripts\python.exe"
cd <项目父目录>\infinity-nikki

# 1. 采集（需要游戏在前台；静止帧会自动跳过）
& $py tools\capture_dataset.py --scene shore_day --count 60

# 2. 生成提案（非真值，仅加速人工审阅）
& $py tools\preannotate.py --preview

# 3. 审阅提案（GUI）：a=接受本帧  z=丢弃 右键=删单个 s=保存
& $py tools\annotate.py --from-proposals

# 4. 生成划分（按 scene+session 整体分配，不泄漏）
& $py tools\eval.py --write-splits

# 5. 校验标注
& $py tools\annotate.py --verify

# 6. 评估
& $py tools\eval.py --detector legacy
& $py tools\eval.py --gate          # V3.1 硬门禁

# 7. 回放可视化（看失败案例）
& $py tools\replay.py --only-failures
```

## 坐标约定（容易踩的坑）

`dataset/labels.json` 里**一律写原图像素**。项目里的截图分辨率不统一
（1920×1080 和 960×540 混用），如果标注写内部坐标，换分辨率就全废。

换算由 `eval.py` 负责。**注意**：`tasks/dust_vision.ground_candidates`
内部第一行就把画面 resize 到 960×540，它返回的坐标**已经是内部坐标系**，
评估时不能再乘一次缩放因子——早期版本犯过这个错，导致 1920 宽的图
脚底误差虚高到 300px。

## 划分规则

`eval.py --write-splits` 按 **scene 整体分配**：一个场景的所有帧只进
一个集合。这样杜绝了「同一场景的相邻帧同时出现在训练和测试」的泄漏。

`--check-leak` 会校验并拒绝出报告。

## 测试

```powershell
& $py -m unittest tests.test_dataset_tools -v   # 35 项
```
