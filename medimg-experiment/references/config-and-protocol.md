# 轻量配置与最小侵入训练协议

## 1. 配置文件（`schema_version: 3`）

复制 `assets/study-config-template.json` 并按实际课题填写。控制器只锁定与科学公平性直接相关的字段，不再要求预填全量 Python 包版本、静态依赖清单或硬编码方差上限。

| 字段 | 说明 | 是否探索期锁死 |
|---|---|---|
| `study_id` / `task` | 课题标识与任务描述（任意任务，如 `multiclass_classification`、`3d_segmentation`、`regression`） | `study_id` 固定 |
| `hypothesis` | 当前研究假设 | 可随 `revise` 更新 |
| `plan_path` / `project_root` | 初始计划书绝对路径；可选论文项目根目录（省略时自动向上查找 `PROJECT.md`） | 固定 |
| `code_dir` | 实验代码目录绝对路径（控制器直接以此为工作目录运行，不强制拷贝白名单） | 固定 |
| `primary_metric` | `{name, direction ("higher"\|"lower"), target (可选)}`；保证多轮路线横向可比 | **`name` 与 `direction` 锁死** |
| `secondary_metrics` | 可选辅助指标列表 `[{name, direction}]` | 可扩展 |
| `data` / `split_audit` | 只读数据路径、分组单位（如 `patient_id`）、防泄漏审计命令及可选布尔开关 `split_audit.verify_on_snapshot`（默认 `false`；设为 `true` 时只读 `snapshot` 也零写入调用 `ME_PHASE=audit_verify` 校验冻前制品完整性） | **审计通过后锁死 `split_hash`** |
| `test` | `policy: "locked"`（附冻结测试命令）或 `"none"`（附理由） | **探索期严格禁止运行** |
| `reference` / `entries` | 参照基线 ID 与实验条目列表（`baseline` / `proposed` / `ablation` / `comparison`） | **可随 `revise` 自由增删改** |
| `seeds` | 正式评估推荐 `>= 3` 个不重复整数 seed | 可按需跑指定 seed |
| `budgets` | `max_training_seconds`（跨轮总训练秒数）、`run_timeout_seconds`（单次超时）、`max_routes`（路线修订上限）、可选 `deadline_utc` | 全局累计不重置 |
| `environment` | `python`（真实绝对路径，拒绝 WindowsApps 占位）、`device`（`cuda`/`cpu`/`mps`）、`inherit_cache`（默认 `true`，复用本机 `TORCH_HOME`/`HF_HOME`） | 不强制包版本全等 |
| `ci` | 可选 `null` 或 `{statistic: "mean_per_case"\|"binary_auroc", resamples, level, seed}` | 可选增强，不阻断训练 |
| `medai_gates` | 可选 MedAI 审稿证据门禁开关：`{track ("Track M"\|"Track C"\|"Track MC"), require_val_error_autopsy, require_revise_binding, require_ablation_binding}`；存量旧配置省略时默认全为 `false`（100% 向后兼容） | 可选增强，新模板默认开启 |

### 1.1 消融「宣称-对照强绑定」与条目元数据（可选字段）

在 `entries[]` 中可为提出的方法条目补充可选元数据：`claim`（核心贡献宣称）、`claim_type`、`innovation_axis`（四轴单归属：`problem` / `data` / `method` / `clinical_validation`，禁多轴混写）、`target_failure_mode`、`target_val_subgroup` 与 `required_controls`。凡显式声明 `claim_type`（或开启 `medai_gates.require_ablation_binding: true`）时，控制器强制校验三类强绑定与降级边界：

1. **模块创新（`claim_type: "module"`）**：必须绑定独立消融条目（`required_controls.ablation_entry`，默认禁止直接指向 `reference` 基线；仅当单模块净增无任何混杂改动时，方可显式提供非空且非待办的 `required_controls.ablation_is_reference_rationale` 说明基线为何可兼任独立消融对照，导出 `contribution_evidence_map` 时同时保留 `reference_baseline` 与 `module_ablation` 双重关系、对应 `run_ids`、总体/子群 Δ 与说明）+ 目标失效子群退化验证（`target_val_subgroup` 或 `required_controls.target_subgroup_degradation_check`）+ 可行时等参量/同算力预算对照（`required_controls.matched_budget_control_entry` 或 `matched_budget_rationale`）。
2. **损失/训练范式创新（`claim_type: "loss_or_training"`）**：必须绑定同骨干单变量对照条目（`required_controls.same_backbone_control_entry`，仅变损失/训练策略，不换骨干）。
3. **数据增强/预处理创新（`claim_type: "augmentation_or_preprocessing"`）**：必须绑定已知真值遮挡或模拟退化-还原对照（`required_controls.ground_truth_occlusion_control`），且在启用严格消融冻结时须具备已完成、可与 `state` 对账的对照条目运行（严禁以 `TBD`/`will run after freeze` 等文本待办冒充完成证据）；若缺少已完成实证对照，必须降级为 `claim_type: "engineering_preprocessing"`（常规工程预处理，且最终解析轴——含 `revise` 绑定——严禁归属 `method` 创新轴）。
4. **临床验证向（`claim_type: "clinical_validation"`）**：适用于 `Track C` 临床效用/外部泛化课题，不强迫构造冗余网络模块消融。

## 2. 最小侵入命令与输出约定

命令支持任意 `argv` 字符串数组（支持自写 PyTorch、`python -m`、MONAI、timm 或包装 nnU-Net CLI），控制器在启动前替换以下占位符，同时通过环境变量传给子进程：

- 占位符：`{python}`、`{seed}`、`{output_dir}`、`{entry}`、`{phase}`
- 环境变量：`ME_RUN_ID`、`ME_ENTRY`、`ME_PHASE`、`ME_SEED`、`ME_OUTPUT_DIR`、`ME_STUDY_ROOT`、`ME_DEVICE`、`ME_SPLIT_HASH`、`TMP`、`TEMP`

**训练脚本唯一硬要求**：退出码为 `0`，并在 `{output_dir}/result.json` 写入 JSON：

```json
{
  "metrics": {
    "bacc": 0.8612,
    "macro_f1": 0.8490
  },
  "subgroup_metrics": {
    "small_lesion_low_contrast": {
      "bacc": 0.8120,
      "n_cases": 18
    }
  },
  "artifacts": ["best.pt"],
  "notes": "可选：关键超参或诊断备注"
}
```

- `subgroup_metrics` 为可选字段（旧脚本可省略）；提供后控制器会自动跨 seed 聚合，并在 `export` 的「贡献-证据闭环摘要（Contribution-to-Evidence Map）」中计算总体与目标失效子集相对基线/消融对照的指标变化；
- 不再强制实时逐行写带时区 `metrics.jsonl`；
- 不再强制 `worktree` 结束时零未跟踪文件；
- 若课题使用逐病例标量均值或二分类 AUROC，可额外写入 `{output_dir}/cases.jsonl`（每行 `{"case_id": "...", "value": ...}` 或 `{"case_id": "...", "label": 0/1, "score": ...}`），`export` 时自动计算相对基线的配对 bootstrap 区间；多分类/多标签/全局指标直接忽略即可。

## 3. 划分审计脚本输出约定

`split_audit.command` 将 JSON 写入 `{output}`：

```json
{
  "group_unit": "patient_id",
  "splits": {
    "train": {"group_ids": ["P001", "P002"], "class_counts": {"c0": 1, "c1": 1}},
    "val": {"group_ids": ["P003"], "class_counts": {"c0": 1, "c1": 0}},
    "test": {"group_ids": ["P004"], "class_counts": {"c0": 0, "c1": 1}}
  }
}
```

控制器校验 `group_unit` 一致、各划分内部无重复且跨划分零重叠，生成不可变 `split_hash`。
