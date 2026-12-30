# Step 1.5 基线验证集失效解剖（`val_error_autopsy.md`）

> 交付前删除本提示行与未填占位。本文件 **100% 仅基于验证集（`val`）产出，零触碰锁定测试集**；须在首轮强基线验证完成后、调用 `controller.py revise` 迭代新路线前落盘于 `<STUDY>/val_error_autopsy.md`。

- **课题 ID**：`{study_id}`
- **基线条目**：`{baseline_entry}`（验证集 `run_ids`：`{待填}`）
- **数据分集**：`val`（仅验证集，零触碰锁定测试集）
- **总体基线验证指标**：`{待填}`

## 1. 高发失效模式解剖（Failure Modes）

| 失效模式 ID | 典型错误表现（基于验证集错例/混淆矩阵/边界误差） | 占验证集总误差比例 | 机制归因假设 |
|---|---|---:|---|
| FM-1 | {待填：例如小病灶低对比度边界漏分割} | {待填} | {待填} |
| FM-2 | {待填：例如特定厂商扫描伪影导致假阳性} | {待填} | {待填} |

## 2. 难例子群定位（Hard Subgroups）

| 难例子群键（供 `result.json` `subgroup_metrics` 对齐） | 子群定义（基于验证集可观测属性） | 验证集病例数 (`n_cases`) | 基线主指标表现 | 对应失效模式 |
|---|---|---:|---:|---|
| `{待填：例如 small_lesion_low_contrast}` | {待填} | {待填} | {待填} | FM-1 |

## 3. 面向下一轮 `revise` 的改动-失效-子群-单轴映射草案

| 拟实施改动项 (`change`) | 针对的基线失效模式 (`target_failure_mode`) | 目标受益验证子集 (`target_val_subgroup`) | 所属单一创新轴 (`innovation_axis`: `problem` / `data` / `method` / `clinical_validation`) | 所需绑定对照 |
|---|---|---|---|---|
| {待填} | FM-1 | `{待填}` | `method` | {待填：独立消融 + 子群退化验证 + 可行时等预算对照} |
