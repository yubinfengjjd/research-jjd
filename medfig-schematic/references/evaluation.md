# 出图评估

每张生成或返回的图先过 `image_check.py`（自驱模式下由 `round_pack.py --record-output` 自动执行并落盘 `roundN_image_check.json`），再按下表逐项目检，写进下一轮 `roundN.md` 开头的评估表（方面 / 结果 / 说明）。结果只用"通过 / 部分通过 / 不通过"；"不通过"必须写出具体位置和下一轮怎么改。

## 1. 逻辑（先过这一组）

| 检查项 | 怎么看 |
|---|---|
| 流程完整 | 规格里的每个模块都在，顺序正确；没有多出的模块 |
| 箭头方向与连接 | 逐条核对起点、终点；数据流不回头；约束里"不连"的两处确实没连（例如外部数据与训练之间） |
| 结构事实 | 分支与汇合点、冻结 / 训练的部分、阶段覆盖的模块，和 `round1.md` 的结构事实表一致 |
| 数量 | 层数、格子数、网格行列数逐个数（R6） |
| 文字 | 每个标签拼写与规格一致；没有规格外的文字、标题、乱码；没有结果数字或内部代号 |
| 重复与矛盾 | 同一信息没有画两遍；图例和图内符号一致 |

## 2. 美术（逻辑全过后再看）

| 检查项 | 怎么看 |
|---|---|
| 视觉语言 | 没有阴影、发光、渐变、卡通；3D 只在模型行，投影方向、光向统一 |
| 层级 | 模型行最大、最先被看到；字号只有两级 |
| 模块感 | 流程行每一步是一个实色浅底方块；箭头约 2 pt |
| 配色 | 类别色只用于类别；方法色只用于方法通路；阶段色是浅底 |
| 灰度 | 类别色转灰度后仍能区分，或者有文字 / 位置区分（`image_check` 的 L* 差） |
| 影像位 | 全是空框，比例符合影像类型，没有假影像 |

## 3. image_check 结果怎么用

| 输出 | 处理 |
|---|---|
| `aspect … off`（ERROR） | 下一轮重申画布比例；不要自己裁图 |
| `dpi at … mm`（WARN） | 正常：生成图只是草稿，终稿在 Illustrator 里按草稿重绘或描摹 |
| `off the palette`（WARN） | 看列出的主色在哪个元素上，下一轮给该元素写色值（P5）。浅色底和抗锯齿边缘按色板色的浅色调算，不计入 |
| `not found in the image`（WARN） | 该类别色没用上或被画成别的颜色，下一轮点名 |
| `drawn as about …`（WARN） | 生图模型常把类别色画亮、画饱和（`#0072B2` 常变成 `#3F90F4` 一类的亮蓝）。下一轮在每个用到该类别的元素后面重写色值；仍漂就在 Illustrator 阶段由 `measure_reference_scaffold.py --spec schematic.yaml` 自动对齐回正色板 |
| `colour drift merged them`（WARN） | 色板本来可分，画漂以后灰度分不开；先按上一条修色 |
| `already in the palette`（WARN） | 色板本身灰度接近（Okabe-Ito 的绿和橙就是这样），每个类别色旁边必须有文字标签 |

## 4. 自驱闭环上限与进 Illustrator 前单次审签定稿条件

- **自驱闭环上限**：Agent 内置生图模式最多自主迭代 **3 轮**（`--max-rounds 3`）。每轮必须依次通过 `prompt_check` (0 ERROR) → 生图 → `image_check` (0 ERROR) → 上表逻辑与美术核查；发现不通过项时用 `Keep everything else` 局部修改提示词进入下一轮。
- **单次审签门（Pre-Illustrator Sign-off Gate）**：逻辑全部通过且美术没有"不通过"项（或达第 3 轮上限需老板裁决时），运行 `round_pack.py --dir <工作目录> --round N --prepare-handoff` 生成 `illustrator_handoff.json` 与 `signoff_summary.md`，连同定稿草图和 `round1.md` 结构事实表一次呈老板审签。
- **审签通过后移交 `medfig-illustrator`**：直接把 `roundN_output.png` 作为 `untouched reference`、连同 `schematic.yaml` 与 `illustrator_handoff.json` 送入 `medfig-illustrator`，在 Illustrator 中完成：像素级几何量尺提取、R8 漂移色回正、真实医学影像位（`-AllowRaster`）贴入、按 180 mm 成品宽度核对字号 ≥ 8 pt（画板自动扩容）及真矢量活体文本三件套交付。
