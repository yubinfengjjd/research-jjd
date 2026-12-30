---
name: medimg-experiment
description: Use when running a local medical-imaging AI experiment that co-evolves with the research plan (including bounded overnight exploration, route revision with baseline reuse, split-leakage audit, pre-test independent check, locked test evaluation, and clean final plan convergence). Supports classification (binary/multi-class/multi-label), 2D/3D segmentation, and regression.
---

# 医学影像实验（计划书协同版）

本技能让 **研究计划书（`00_plan/project-plan.md`）与实验执行双向协同**：按计划跑基线和初版方案，若验证集结果不理想，在授权预算内诊断问题、调整架构/损失/预处理/消融条目并同步更新计划书，最后由作者选定胜出路线、经一次独立测试前核查后跑锁定测试集，并将计划书收口为**唯一干净的最终路线**。

支持通用医学影像 AI 任务（二分类、多分类、多标签、2D/3D 分割、回归等）与任意主指标（BACC、Macro-F1、Macro-AUROC、Dice、HD95、AUPRC 等）；最小侵入接入自写 PyTorch、timm、MONAI、nnU-Net 等代码，默认继承本机预训练权重缓存。

## 三条不可妥协的科学红线

其余流程保持轻量化，但以下三条由控制器硬性守住：

1. **患者/分组划分零泄漏**：任何训练开始前必须通过 `audit`，确保 `train / val / test` 的 `group_ids` 严格互斥并锁定 `split_hash`。发现泄漏立即停止，不得为了提分重划数据。
2. **锁定测试集严格隔离**：探索期禁止触碰测试集；仅在作者选定最终路线、完成一次独立只读核查（`pretest-check`）并执行 `freeze` 后，才能运行 `test`。测试成绩只报告、不回流选型。
3. **证据真实与目录干净**：所有运行日志、原始指标、失败记录和路线演变完整保存在 `01_analysis/<study-id>/`（不编造或篡改数字）；`00_plan/project-plan.md` 永远只保留当前唯一可读计划书，旧版整份归档至 `_archive/`，**绝不在 `00_plan/` 留草案、裸 JSON 块或折叠历史残骸**。

## 协作节奏：半自动有界探索

本技能由**当前宿主 Agent 长会话直接驱动**（如 Claude Code / Codex / Antigravity `/goal`），不再拉起易崩溃的后台多 CLI 守护进程。

1. **首次确认（开跑前一次对齐）**：
   - 与作者确认：数据路径与只读权限、患者划分脚本、主指标与方向（固定用于跨路线公平对比）、锁定测试策略、本机真实 Python 解释器（拒绝 WindowsApps 占位程序）与 GPU 设备，以及**探索预算**（例如最多 `max_routes: 3` 轮路线尝试、`max_training_seconds: 28800` 总训练时长、可选 `deadline_utc`）。
   - 填写轻量配置 [study-config-template.json](assets/study-config-template.json)（字段说明见 [config-and-protocol.md](references/config-and-protocol.md)）。
2. **初始化与划分审计**：
   ```powershell
   & $PY -X utf8 $CTRL init --root $STUDY --config $CFG --authorization "作者确认的预算与探索范围"
   & $PY -X utf8 $CTRL audit --root $STUDY
   ```
3. **授权内自主探索循环（可通宵连续推进，绝不碰测试集）**：
   - 先跑强 `baseline` 建立可靠参照，再跑 `proposed` / `ablation` / `comparison`（可先用 `screening` 快速验证，有希望再补全多 seed `formal`）：
     ```powershell
     & $PY -X utf8 $CTRL run --root $STUDY --entry baseline --seed 0 --phase formal
     ```
   - 遇到 OOM/报错/非零退出时，读取 `runs/<run-id>/train.log` 诊断修复代码后继续重跑（失败耗时自动计入总预算，不触发死锁停机）。
   - **Step 1.5 基线失效解剖（`val_error_autopsy.md`）与 `revise` 四元组绑定**：首轮 `baseline` 正式验证完成后、`controller.py revise` 迭代新路线前，须先在探索目录产出**仅基于验证集（显式声明纯验证集、零触碰锁定测试集）**的 `val_error_autopsy.md`（模板见 [val-error-autopsy-template.md](assets/val-error-autopsy-template.md)），解剖高发失效模式与难例子群；每次 `revise` 记录「改动项 → 针对的基线失效模式 → 目标受益验证子集 → 所属单一创新轴」（可选传 `--change-entry-id <entry_id>` 将单条内联改动显式绑定到目标实验条目 ID；在 `medai_gates` 开启对应开关，或 CLI 分别传 `--require-autopsy` 校验基线验证完成+纯验证集解剖、`--require-revise-binding` 校验四元组绑定；两者可联合使用，存量旧配置不启开关时 100% 向后兼容）：
     ```powershell
     & $PY -X utf8 $CTRL revise --root $STUDY --summary "v1 未优于基线，改为方案 v2 并调整消融矩阵" --entries-json entries_v2.json --plan-file new_plan_v2.md --autopsy-file $STUDY\val_error_autopsy.md --change-item "边界感知多尺度融合" --target-failure-mode "小病灶低对比度边界漏检" --target-val-subgroup "small_lesion_low_contrast" --innovation-axis method --change-entry-id proposed --require-autopsy --require-revise-binding
     ```
   - **消融「宣称-对照强绑定」规则**（详见 [config-and-protocol.md](references/config-and-protocol.md)）：① 模块创新（`module`）须含独立消融 + 目标失效子群退化验证 + 可行时等参量/同算力预算对照；② 损失/训练范式创新（`loss_or_training`）须含同骨干单变量对照；③ 数据增强/预处理创新（`augmentation_or_preprocessing`）须含已完成且可与状态对账的已知真值遮挡或模拟退化-还原对照（仅文本待办不可放行 `freeze`），否则须降级表述为常规工程预处理（`engineering_preprocessing`，且严禁归属或经 `revise` 继承 `method` 轴）；`Track C` 临床验证向标注 `clinical_validation`，不强造无意义模块消融。
   - 达到预期目标、耗尽 `max_routes` / `max_training_seconds` 或到达 `deadline_utc` 时，调用 `export` 生成 [report.md](references/plan-sync.md)（自动包含**贡献-证据闭环摘要 Contribution-to-Evidence Map** 供下游 `Viz-Director` 与 `SCI-Writer` 使用）；在不可逆 `freeze` 前给 `Editorial-QA` 做 `E1.5` 预检时，**必须单独调用 `export --e15-brief <path>`**（仅生成并返回纯验证集独立简报，不计算、不写出也不返回含测试结果的 `report.json` / `report.md`）。
4. **独立只读预检（T2 `snapshot` ∥ E1.5）→ 登记 `pretest-check` → 冻结 → 锁定测试 → 定稿收口**：
   - 作者选定最终路线后、不可逆 `freeze` 之前，并行运行两项 **100% 零触碰锁定测试集** 的只读预检（详见 [verification-and-testing.md](references/verification-and-testing.md)）：
     - **技术防泄漏核查（`Reviewer-QA` `T2` 只读 `snapshot`）**：由严格只读审查者运行零写入的 `controller.py snapshot` 获取执行身份摘要、核验划分/代码与验证产物一致性并签发 T2 `PASS` 凭据；收到该凭据后，由执行者（`MedAI-Lead`）登记绑定快照的有状态 `controller.py pretest-check`；
     - **审稿完备度与期刊对标预检（`Editorial-QA` `E1.5`）**：与 `Reviewer-QA` `T2` 只读 `snapshot` 并行运行，**100% 零触碰锁定测试集**，**仅基于 `controller.py export --root $STUDY --e15-brief <out.md>` 导出的纯验证集独立简报**（严禁传入完整 `report.md`/`report.json`）、`val_error_autopsy.md` 与计划书高一档期刊 4 列对标卡，筛查最缺的 1–2 组对照或子群实验；待 `pretest-check` 登记后，将 `T2` 与 `E1.5` 结论一并呈交老板拍板 `freeze`。
   - 执行 `freeze` 锁定最终条目（可附 `--e15-message-id` / `--e15-summary` 留痕；旧版缺快照的冻结状态在 `test_looks==0` 且 `tests==[]` 时可通过 `freeze --rebind-legacy` 安全迁移），再逐条目运行 `test`（仅报告，启动子进程后即永久消费配额；中断记录需显式 `reconcile-test`）；
   - 如需在 Colab/Drive 远端执行，可接入内置桥接脚本 `scripts/colab_bridge.py`（探索期剥离 `test` 分集并校验 `train_val_split_sha256`，导入产物时执行 `<2 MB` 分片重组、`<=2.9 MB` 上限、SHA-256 与 PHI 敏感列拦截）；
   - 全部冻结条目完成锁定测试后执行 `finalize`（未测完需显式审批例外参数；定稿后禁止一切新训练与测试），将 `00_plan/project-plan.md` 收口为**唯一干净的最终定稿路线**，同步 `01_analysis/README.md` 与 `PROJECT.md`。

## 重要边界

- **外部编辑零互锁**：作者或其他技能随时可以直接编辑 `00_plan/project-plan.md` 与 `PROJECT.md`，控制器不再因字节哈希变动而报错停机；每次替换前都会先将现有版本完整归档到 `_archive/`。
- **不自动安装全局驱动或私自联网下载未授权权重**：默认继承本机已有 `TORCH_HOME` / `HF_HOME` / `TIMM_CACHE_DIR` 缓存；需要下载新的大型预训练权重或外部研究代码仓库时，先向作者确认。
- **无 `PROJECT.md` 时保持独立 study**：所有历史计划快照存于 `<STUDY>/plans/history/`，不擅自新建论文项目目录。
