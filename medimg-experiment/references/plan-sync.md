# 计划书与实验协同及最终路线收口

本技能的核心目标是让 `00_plan/project-plan.md` 与当前实验进度始终保持一致，同时保证项目目录干净整洁。

## 1. 零污染与零互锁原则

- **`00_plan/` 永远只有一份活跃计划书**：不生成 `project-plan.draft.md` 等并存草案，避免错误版本或旧计划污染项目目录。
- **正文保持纯人类可读 Markdown**：控制器绝不向 `00_plan/project-plan.md` 注入裸 JSON 块、机器投影标签或 `<details>` 历史折叠块。
- **取消字节哈希互锁**：作者本人或 `medical-research-plan` 随时可以直接手动编辑 `00_plan/project-plan.md` 或 `PROJECT.md`，控制器不会因文件被外部编辑而报错停机。
- **替换前必归档**：调用 `revise --plan-file <新版.md>` 或 `finalize --plan-file <终版.md>` 时，控制器会先把当前的 `00_plan/project-plan.md` 完整复制到 `_archive/<YYYY-MM-DD>_plan_v<旧版本>/00_plan/project-plan.md`（独立 study 归档至 `<STUDY>/plans/history/`），再用新版原子替换。

## 2. Step 1.5 基线失效解剖与路线修订（`val_error_autopsy.md` → `revise`）

当首轮强基线验证完成、某轮验证集表现不佳或诊断发现模块无效时：

1. **Step 1.5 验证集基线失效解剖（严禁触碰锁定测试集）**：在探索目录先产出 `<STUDY>/val_error_autopsy.md`（参考 `assets/val-error-autopsy-template.md`），**100% 仅基于验证集**解剖高发失效模式与难例子群（若文档声明测试集作为数据源，控制器将 fail-closed 拦截）；
2. 按最新有效实验证据更新计划书文本（写清新的技术路线、架构/损失/预处理变动与当前实验矩阵，移除已淘汰路线的主文描述）；
3. 若实验条目变化（新增/删除/修改 Proposed、Ablation 或 Comparison），准备新的 `entries_vN.json`（含可选的 `claim_type` / `required_controls` 消融强绑定）；
4. 调用 `controller.py revise`，记录「改动项 → 针对的基线失效模式 → 目标受益验证子集 → 所属单一创新轴」（支持单条内联参数与可选 `--change-entry-id <entry_id>` 显式关联目标实验条目 ID，或 `--changes-json <json>` 多条数组）：
   ```powershell
   & $PY -X utf8 $CTRL revise --root $STUDY `
     --summary "v1 注意力模块验证集无增益，切换为多尺度特征融合 v2 并更新消融" `
     --entries-json entries_v2.json `
     --plan-file updated_project_plan.md `
     --autopsy-file $STUDY\val_error_autopsy.md `
     --change-item "边界感知多尺度特征融合 v2" `
     --target-failure-mode "小病灶低对比度边界漏检" `
     --target-val-subgroup "small_lesion_low_contrast" `
     --innovation-axis method `
     --change-entry-id proposed `
     --require-autopsy --require-revise-binding
   ```
   - 两组开关独立正交、契约明确：`medai_gates.require_val_error_autopsy` 或 CLI `--require-autopsy` 负责强制校验「基线已完成正式验证 + `val_error_autopsy.md` 显式纯验证集且无测试集/混合集数据源」；`medai_gates.require_revise_binding` 或 CLI `--require-revise-binding` 负责强制校验「四元组改动绑定齐全且满足四轴单归属，且禁止降级条目继承 `method` 轴」；可选 `--change-entry-id <entry_id>` 用于在多 `proposed` 条目场景中将单条内联四元组显式绑定至 `entries[].id`（对应 `--changes-json` 中单条对象的 `entry_id` 字段），供贡献-证据闭环映射与降级边界校验精确匹配。同时强制两者时在 `config.json` 配置 `medai_gates` 或在 CLI 同时传入 `--require-autopsy --require-revise-binding`；拒绝时零状态突变，存量旧配置省略新开关时保持 100% 向后兼容。
5. **自动基线复用**：只要 `baseline` / `comparison` 条目的训练命令未变且未被显式列入 `--invalidate-entries`，控制器自动保留其上一轮已完成的多 seed 验证结果，无需重复消耗 GPU；若修改了全局预处理导致旧基线不可比，传入 `--invalidate-entries baseline` 显式重跑。

## 3. 实验定稿收口（`finalize`）

作者选定最终路线并完成锁定测试后：

1. 将 `00_plan/project-plan.md` 整理为**唯一最终路线定稿版**（只呈现最终保留方案与冻结实证结果；淘汰路线和失败运行明细安静留在 `01_analysis/<study-id>/routes.jsonl`、`report.md` 与 `_archive/` 中）；
2. 运行：
   ```powershell
   & $PY -X utf8 $CTRL finalize --root $STUDY --plan-file final_clean_plan.md
   ```
3. 控制器自动归档前一版计划书、原子写入终版 `00_plan/project-plan.md`、更新 `01_analysis/README.md` 汇总表与 `PROJECT.md` 变更记录，并导出终版 `report.md` / `report.json` 供下游 `medfig-plan` 与 `medpaper-pipeline` 直接读取。

## 4. 贡献-证据闭环摘要（Contribution-to-Evidence Map）

`controller.py export` 会在 `report.md` 第 5 节与 `report.json` 的 `contribution_evidence_map` 中自动汇总每项核心贡献宣称的结构化证据链：

- **核心贡献宣称**（含条目 ID、所属单一创新轴、`claim_type`；凡已降级为 `engineering_preprocessing` 的条目显式标注常规工程预处理降级说明，防止下游包装为算法创新）；
- **对应 `run_id` 与对照 `run_id`**（自动绑定 `reference` 基线及 `required_controls` 中的独立消融/同骨干对照/等预算对照/真值遮挡或模拟退化-还原对照）；
- **总体及目标失效子集指标变化**（自动计算验证集总体与 `target_val_subgroup` 相对基线与各对照的 Δ，锁定测试完成后追加测试集实测变化），直接喂给下游 `Viz-Director` 规划核心图表与 `SCI-Writer` 撰写 Results/Discussion。
