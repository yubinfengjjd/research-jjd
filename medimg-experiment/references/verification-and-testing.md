# 测试前独立核查与锁定测试集保护

为了兼顾研发效率与科学严谨性，本技能在探索期不做每轮小改动的繁琐双代理审查，而是把审核力集中到**冻结方案、首次触碰锁定测试集前的唯一硬关口**。

## 1. 测试前独立核查（`pretest-check`）

当探索收敛、作者从 `report.md` 中选定拟冻结的最终路线后，在运行 `freeze` 与 `test` 之前，安排一次**独立只读核查**（可由新上下文只读子代理或独立人工审阅完成），重点只查 4 件事：

1. **无测试集泄漏**：训练/预处理/调参脚本全程只读取 train/val，未触碰锁定测试集路径或标签；
2. **划分一致性**：当前代码读取的划分与 `audit` 锁定的 `split_hash` 一致；
3. **代码与最终路线一致**：`00_plan/project-plan.md` 描述的最终方法、对比基线、消融设计与实际运行代码吻合；
4. **基线公平性与指标真实性**：主方法与基线使用相同评价口径与充分训练，原始日志与 `result.json` 无异常篡改。

核查前先用零写入命令读取实时身份快照，核查通过后绑定快照摘要登记：

```powershell
& $PY -X utf8 $CTRL snapshot --root $STUDY
& $PY -X utf8 $CTRL pretest-check --root $STUDY `
  --reviewer "independent-readonly-reviewer" `
  --verdict pass `
  --expect-snapshot-digest "<snapshot_digest>" `
  --qa-message-id "<qa_msg_id>" `
  --summary "已核对 split_hash、训练脚本无测试读取、代码与 v2 路线一致" `
  --checked-files "train.py,audit_split.py,evaluate_test.py"
```

- `snapshot` 对课题树严格只读零写入（不创建 `.control.lock`、不在课题树内创建临时文件，也不修改 `state.json`），返回 `snapshot_digest`、`code_sha256`、`config_sha256`、`split_hash`、`train_val_split_sha256`、`val_run_ids` 等摘要；若配置开启 `split_audit.verify_on_snapshot: true`，控制器仅在课题外部系统临时工作区运行 `ME_PHASE=audit_verify` 校验（并强制注入 `PYTHONDONTWRITEBYTECODE=1` 与外部 `TMP`/`TEMP`/`TMPDIR`），自定义 `audit_verify` 钩子亦须严守对课题树的只读义务。
- `pretest-check --verdict pass` 默认要求至少提供 `--expect-snapshot-digest`、或 `--expect-route-id` + `--expect-split-hash` + `--expect-val-run-ids`、或 `--verdict-token-file`（与实时快照在锁内比对，任何篡改立即拒绝；仅旧兼容测试可使用 `--legacy-unverified`）。
- 若核查返回 `block`，CLI 以非零退出码 `1` 返回；修复问题并在当前路线补跑受影响验证条目后重新执行 `pretest-check`。任何 `revise` 都会清空旧的 `pretest_check` 记录。

## 1.5 冻结前 `Editorial-QA` `E1.5` 审稿完备度与期刊对标预检钩子（与 `T2` 只读 `snapshot` 并行）

在不可逆的 `freeze` 锁测试集之前，与 `Reviewer-QA` `T2` 只读 `controller.py snapshot` 核查并行触发一次轻量级 **`Editorial-QA` `E1.5` 审稿完备度与期刊对标预检**（`Reviewer-QA` 与 `Editorial-QA` 均严格只读；收到 `Reviewer-QA` 签发的 T2 `PASS` 凭据后，由 `MedAI-Lead` 登记有状态 `controller.py pretest-check`，再将 T2 与 E1.5 结论一并呈报老板拍板 `freeze`）：

- **100% 零触碰锁定测试集与物理输出隔离**：`E1.5` 严格只读且在 `test_looks == 0` 阶段运行，不读取测试集数据或任何测试指标；通过 `controller.py export --root $STUDY --e15-brief <out.md>` 导出独立纯验证集简报（`--e15-brief` 须指定独立简报路径，不可指向 `<STUDY>/report.md` 或 `<STUDY>/report.json`）——该模式**仅计算、仅写出并在 stdout 仅返回 `<out.md>` 纯验证集元数据**，不读取锁定测试成绩、绝不生成或覆盖 `report.json` / `report.md`（常规 `controller.py export` 不传 `--e15-brief` 时照常生成完整 `report.json` / `report.md` 及其第 6 节验证专节）。
- **只读输入三件套**：① `controller.py export --root $STUDY --e15-brief <out.md>` 导出的独立纯验证集简报（含验证集贡献-证据闭环表与消融绑定核对提示；**严禁将完整 `report.md` / `report.json` 交给 `E1.5`**）；② Step 1.5 纯验证集基线失效解剖 `<STUDY>/val_error_autopsy.md`；③ `00_plan/project-plan.md` 中的 MedAI 定位轨、高一档期刊 4 列对标卡与四轴单归属自查。
- **核心产出与决策门禁**：仅筛查最缺的 **1–2 组高价值对照或子群实验**（如缺失的同骨干/等预算对照或目标失效子群退化验证），与 `T2` 技术结论一同呈交老板拍板——若决定补跑则仍在验证集 `revise`/补测，确认无需补跑后再执行不可逆 `freeze`（`freeze` 支持可选 `--e15-message-id` 与 `--e15-summary` 留痕）。

## 2. 冻结与锁定测试（`freeze` → `test` → `finalize`）

1. **作者确认冻结**：
   ```powershell
   & $PY -X utf8 $CTRL freeze --root $STUDY `
     --entries "baseline,proposed_v2,ablation_no_aux" `
     --statement "作者审阅 v1/v2 验证集报告及 T2/E1.5 结论，确认冻结 v2 路线并执行锁定测试" `
     --e15-message-id "<e15_msg_id>" `
     --e15-summary "E1.5 对标高一档期刊 4 列卡无缺漏关键对照"
   ```
   - `--e15-message-id` 与 `--e15-summary` 均为可选留痕参数（存量调用省略时完全兼容）；若配置启用 `medai_gates.require_ablation_binding: true`，`freeze` 同时核验待冻结 `proposed` 条目所绑定的必选对照条目均已完成验证集运行。
   - 冻结后，控制器拒绝任何进一步的 `run` 与 `revise`。
   - 若遇到历史版本遗留的缺 `freeze_id`/`snapshot` 冻结状态（`status` 显示 `legacy_frozen_missing_snapshot: true`），`test` 会按 fail-closed 原则阻断；仅当 `test_looks == 0` 且 `tests == []` 时，可在重新完成绑定 `pretest-check` 后通过 `freeze --rebind-legacy` 安全迁移。
2. **执行锁定测试集评估**：
   ```powershell
   & $PY -X utf8 $CTRL test --root $STUDY --entry baseline
   & $PY -X utf8 $CTRL test --root $STUDY --entry proposed_v2
   ```
   - 控制器在 `pretest-check`、`freeze`、`test` 三阶段均递归哈希全部代码/脚本树、所有嵌套验证产物目录 `runs/<run_id>/**`、解析后的符号链接真实目标字节、`config.json` 与实时 `split_hash`（损坏符号链接、循环链接与相对 `..` 逃逸一律 fail-closed 拒绝），并在启动子进程的同一把 `locked(root)` 临界区内完成校验，消除检查到启动的窗口期；任意漂移均零次拉起测试命令；
   - `test` 严格区分 `phase="pre_spawn"`（`spawned=False`）与 `phase="spawned"`（`spawned=True`）：一旦启动子进程或 `test_dir` 产生任何子目录/非空日志/输出/`remote_execution.json`，该冻结条目的锁定测试配额即永久消费（`quota_consumed=True`），即使子进程非零退出（`status="failed"`）、超时（`status="timed_out"`）或仅在 `test.log` 泄漏指标而未写 `result.json`，均禁止重跑，且 `controller.py` 以退出码 `1` 返回；
   - 若进程异常中断遗留 `in_flight` 记录，后续 `test` 保持阻断，需显式执行 `reconcile-test`：
     ```powershell
     & $PY -X utf8 $CTRL reconcile-test --root $STUDY --entry proposed_v2 --reason "确认中断进程已终止"
     ```
     和解基于 OS 进程创建标识（Windows `GetProcessTimes` / POSIX `starttime`）识别真实存活 vs PID 复用，并核查 `remote_execution.json`（远端仍为 `running`/`unknown` 时须提供 `--confirm-remote-terminated --remote-terminal-receipt <json>`）；仅当可证明 `spawned=False`、无远端句柄且 `test_dir` 零子文件/零子目录/零非空日志时才归档为 `reconciled_aborted`（允许重跑），其余全部标记为 `reconciled_consumed`（永久消费配额）；
   - 远端 Colab/Drive 执行可使用 `scripts/colab_bridge.py`：探索期（`--split val`）剥离 `test` 分集并校验 `train_val_split_sha256`，测试期（`--split test`）校验完整 `split_hash`，落地 `remote_execution.json`，并在导入产物时强制执行 `<2.0 MB` `.partXX` 分片重组、`<=2.9 MB` 单文件上限、SHA-256 校验与 PHI 敏感列拦截；
   - 控制器依次对每个冻结条目的各 seed 运行目录调用 `test.command`；
   - 若测试脚本生成 `cases.jsonl`，自动校验其 `case_id` 集合与 `audit` 登记的 `test` 分组完全一致；
   - 每次调用累加 `test_looks`，测试成绩仅写入 `tests/` 与 `report.md`，绝不回流用于继续搜索。若测试表现低于预期，如实报告并记录原因。
3. **定稿收口（`finalize`）**：
   - 在 `test.policy == "locked"` 下，`finalize` 默认要求全部冻结条目均已完成与当前 `freeze_id` 绑定的 `completed` 锁定测试（否则须同时提供非空 `--allow-incomplete-test-reason` 与 `--approved-by` 并原文留痕）；
   - 一旦进入 `finalized` 状态，`run`、`test`、`freeze`、`pretest-check`、`revise` 与再次 `finalize` 均在锁内直接拒绝且零次拉起子进程。
