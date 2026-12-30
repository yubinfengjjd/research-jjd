"""Unit tests for lightweight medical-research-plan validate_plan.py."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import validate_plan as vp


GOOD_ROLLING_PLAN = """# OCT 多分类滚动研究计划

- **阶段模式**：`start（第 1 步定锚）`
- **计划版本**：`v1` ｜ **更新日期**：`2026-11-21`

## 1. 临床问题、核心假设与已确立基础
临床筛查中罕见病种漏诊率高。核心假设：在患者级验证下，先建立强基线并定位错例模式。

## 2. 数据方案、独立划分与伦理
按 `patient_id` 患者级划分 train/val/test，跨划分不重叠。伦理审批：执行前待办。

## 3. 核心基线与文献定位
强基线 `baseline` 采用领域预训练模型微调；已摸底 4 篇核心竞争文献。

## 4. 当前阶段方法与实验设计
主指标 `bacc`（higher），多 seed（0, 1, 2）患者级统计；当前先跑 baseline 与诊断。

## 5. 下一步延伸分支（条件触发）
- 分支 A（若观察到跨域掉点）：引入领域不变特征约束。
- 分支 B（若观察到类别不平衡主导误差）：改用代价敏感损失。

## 6. 当前步骤滚动预算与实验交接
本步单卡预计 2 小时；配置见 `study-config.json`。

## 7. 审稿人风险、执行前待办与限制
最强反方质疑：更强预训练骨干能否直接解释收益。
"""


class TestValidatePlan(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='medplan-test-'))
        self.plan_dir = self.tmp / '00_plan'
        self.plan_dir.mkdir()
        self.plan_path = self.plan_dir / 'project-plan.md'

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_valid_rolling_plan_with_study_config(self):
        self.plan_path.write_text(GOOD_ROLLING_PLAN, encoding='utf-8')
        cfg = self.tmp / 'study-config.json'
        cfg.write_text(json.dumps({
            'schema_version': 3,
            'primary_metric': {'name': 'bacc', 'direction': 'higher'},
            'data': {'group_unit': 'patient_id'},
            'reference': 'baseline',
        }), encoding='utf-8')

        rep = vp.validate_plan(self.plan_path, mode='rolling', study_config_path=cfg)
        self.assertTrue(rep['valid'], rep)
        self.assertTrue(rep['config_checked'])
        self.assertEqual(rep['errors'], [])
        self.assertEqual(rep['warnings'], [])

    def test_rejects_template_placeholder_and_pollution(self):
        bad = GOOD_ROLLING_PLAN + '\n<details>old corpse</details>\n[TODO: fill]\n'
        self.plan_path.write_text(bad, encoding='utf-8')
        rep = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertFalse(rep['valid'])
        self.assertTrue(any('<details>' in e for e in rep['errors']))
        self.assertTrue(any('[TODO:' in e for e in rep['errors']))

    def test_converged_mode_rejects_leftover_branches_section(self):
        self.plan_path.write_text(GOOD_ROLLING_PLAN, encoding='utf-8')
        rep = vp.validate_plan(self.plan_path, mode='converged')
        self.assertFalse(rep['valid'])
        self.assertTrue(any('延伸分支' in e for e in rep['errors']))

        converged_text = GOOD_ROLLING_PLAN.replace(
            '## 5. 下一步延伸分支（条件触发）\n- 分支 A（若观察到跨域掉点）：引入领域不变特征约束。\n- 分支 B（若观察到类别不平衡主导误差）：改用代价敏感损失。\n\n',
            '',
        )
        self.plan_path.write_text(converged_text, encoding='utf-8')
        rep2 = vp.validate_plan(self.plan_path, mode='converged')
        self.assertTrue(rep2['valid'], rep2)

    def test_detects_mismatched_primary_metric_in_study_config(self):
        self.plan_path.write_text(GOOD_ROLLING_PLAN, encoding='utf-8')
        cfg = self.tmp / 'study-config.json'
        cfg.write_text(json.dumps({
            'schema_version': 3,
            'primary_metric': {'name': 'hd95', 'direction': 'lower'},
            'data': {'group_unit': 'patient_id'},
            'reference': 'baseline',
        }), encoding='utf-8')
        rep = vp.validate_plan(self.plan_path, mode='rolling', study_config_path=cfg)
        self.assertFalse(rep['valid'])
        self.assertTrue(any('hd95' in e for e in rep['errors']))

    def test_warns_on_draft_or_json_pollution_in_00_plan(self):
        self.plan_path.write_text(GOOD_ROLLING_PLAN, encoding='utf-8')
        (self.plan_dir / 'project-plan.draft.md').write_text('junk', encoding='utf-8')
        rep = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertTrue(rep['valid'])
        self.assertTrue(any('project-plan.draft.md' in w for w in rep['warnings']))


MEDAI_BENCHMARK_3_ROWS = """### 高一档期刊近期 3–5 篇同任务论文 4 列对标卡

| 论文/年份 | 核心方法与数据规模 | 主指标基线 | 本研究相对增量与局限 |
|---|---|---|---|
| Li 2024 | 领域预训练 CNN，1,200 患者 | bacc 0.80 | +0.03；单中心局限 |
| Wang 2025 | ViT 微调，2,000 患者 | bacc 0.82 | +0.01；缺少外部验证 |
| Chen 2023 | nnU-Net 强基线，800 患者 | bacc 0.79 | +0.04；小样本 |
"""

MEDAI_AXIS_SINGLE = """### 四轴单归属自查（问题/数据/方法/临床验证）

| 改动项 | 所属单一轴（问题/数据/方法/临床验证） | 对应验证与对照边界 |
|---|---|---|
| 引入边界感知多尺度模块 | 方法轴（method） | 独立消融与目标子群退化验证 |
"""


def make_medai_plan(track='Track M', declaration=None, benchmark_table=None, axis_block=None):
    declaration = declaration or f'- **MedAI 定位轨**：{track}'
    benchmark_table = MEDAI_BENCHMARK_3_ROWS if benchmark_table is None else benchmark_table
    axis_block = MEDAI_AXIS_SINGLE if axis_block is None else axis_block
    plan = GOOD_ROLLING_PLAN.replace(
        '- **计划版本**：`v1` ｜ **更新日期**：`2026-11-21`',
        declaration + '\n- **计划版本**：`v1` ｜ **更新日期**：`2026-11-21`',
    )
    plan = plan.replace(
        '## 4. 当前阶段方法与实验设计\n',
        benchmark_table + '\n## 4. 当前阶段方法与实验设计\n',
        1,
    )
    plan = plan.replace(
        '## 4. 当前阶段方法与实验设计\n',
        '## 4. 当前阶段方法与实验设计\n\n' + axis_block + '\n',
        1,
    )
    return plan


class TestValidatePlanMedAIUpgrade(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='medplan-medai-test-'))
        self.plan_dir = self.tmp / '00_plan'
        self.plan_dir.mkdir()
        self.plan_path = self.plan_dir / 'project-plan.md'

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_plan(self, text: str) -> None:
        self.plan_path.write_text(text, encoding='utf-8')

    def test_legacy_plan_is_not_medai_checked_by_default(self):
        self.write_plan(GOOD_ROLLING_PLAN)
        rep = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertTrue(rep['valid'], rep)
        self.assertEqual(rep['errors'], [])
        self.assertEqual(rep['warnings'], [])
        self.assertFalse(rep['medai_checked'])
        self.assertIsNone(rep['medai_track'])

    def test_legacy_plan_fails_cleanly_with_strict_medai_python_and_cli(self):
        self.write_plan(GOOD_ROLLING_PLAN)
        rep = vp.validate_plan(self.plan_path, mode='rolling', strict_medai=True)
        self.assertFalse(rep['valid'])
        self.assertTrue(rep['medai_checked'])
        self.assertIsNone(rep['medai_track'])
        self.assertTrue(any('MedAI' in e and '定位' in e for e in rep['errors']))
        self.assertTrue(any('对标卡' in e for e in rep['errors']))
        self.assertTrue(any('四轴' in e for e in rep['errors']))

        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / 'validate_plan.py'), str(self.plan_path), '--strict-medai'],
            capture_output=True, text=True, encoding='utf-8',
        )
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        cli_rep = json.loads(proc.stdout)
        self.assertFalse(cli_rep['valid'])
        self.assertTrue(cli_rep['medai_checked'])
        self.assertIsNone(cli_rep['medai_track'])
        self.assertTrue(cli_rep['errors'])

    def test_valid_new_medai_plans_auto_detect_each_track_and_pass(self):
        for track in ('Track M', 'Track C', 'Track MC'):
            with self.subTest(track=track):
                self.write_plan(make_medai_plan(track=track))
                rep = vp.validate_plan(self.plan_path, mode='rolling')
                self.assertTrue(rep['valid'], rep)
                self.assertEqual(rep['errors'], [])
                self.assertEqual(rep['warnings'], [])
                self.assertTrue(rep['medai_checked'])
                self.assertEqual(rep['medai_track'], track)

    def test_uncleaned_template_track_placeholder_is_rejected(self):
        declaration = (
            '- **MedAI 定位轨**（仅影像 DL 课题三选一并保留所选）：'
            '`Track M（方法创新向）` / `Track C（临床验证向）` / `Track MC（双轮均衡）`'
        )
        self.write_plan(make_medai_plan(declaration=declaration))
        rep = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertFalse(rep['valid'])
        self.assertTrue(rep['medai_checked'])
        self.assertTrue(any('未清理' in e and '模板占位' in e for e in rep['errors']))

    def test_ambiguous_dual_track_declaration_is_rejected(self):
        self.write_plan(make_medai_plan(declaration='- **MedAI 定位轨**：Track M / Track C'))
        rep = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertFalse(rep['valid'])
        self.assertTrue(any('冲突' in e or '三选一' in e for e in rep['errors']))

    def test_benchmark_card_with_only_two_real_rows_is_rejected(self):
        table = """### 高一档期刊近期 3–5 篇同任务论文 4 列对标卡

| 论文/年份 | 核心方法与数据规模 | 主指标基线 | 本研究相对增量与局限 |
|---|---|---|---|
| Li 2024 | CNN，1,200 患者 | bacc 0.80 | +0.03；单中心 |
| Wang 2025 | ViT，2,000 患者 | bacc 0.82 | +0.01；无外部 |
"""
        self.write_plan(make_medai_plan(benchmark_table=table))
        rep = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertFalse(rep['valid'])
        self.assertTrue(any('有效不同论文数不足' in e for e in rep['errors']), rep['errors'])

    def test_benchmark_card_placeholder_rows_do_not_count(self):
        table = """### 高一档期刊近期 3–5 篇同任务论文 4 列对标卡

| 论文/年份 | 核心方法与数据规模 | 主指标基线 | 本研究相对增量与局限 |
|---|---|---|---|
| Li 2024 | CNN，1,200 患者 | bacc 0.80 | +0.03；单中心 |
| {待填} | {待填} | {待填} | {待填} |
| TODO | TODO | TODO | TODO |
| ... | ... | ... | ... |
| — | — | — | — |
"""
        self.write_plan(make_medai_plan(benchmark_table=table))
        rep = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertFalse(rep['valid'])
        self.assertTrue(any('有效不同论文数不足' in e for e in rep['errors']), rep['errors'])
        self.assertTrue(any('纯占位符行' in e for e in rep['errors']), rep['errors'])

    def test_five_column_only_benchmark_table_is_rejected(self):
        table = """### 高一档期刊近期 3–5 篇同任务论文 4 列对标卡

| 论文/年份 | 核心方法与数据规模 | 主指标基线 | 本研究相对增量与局限 | 额外备注 |
|---|---|---|---|---|
| Li 2024 | CNN，1,200 患者 | bacc 0.80 | +0.03；单中心 | 无 |
| Wang 2025 | ViT，2,000 患者 | bacc 0.82 | +0.01；无外部 | 无 |
| Chen 2023 | nnU-Net，800 患者 | bacc 0.79 | +0.04；小样本 | 无 |
"""
        self.write_plan(make_medai_plan(benchmark_table=table))
        rep = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertFalse(rep['valid'])
        self.assertTrue(any('4 列对标卡' in e for e in rep['errors']))

    def test_benchmark_card_accepts_five_and_rejects_six_distinct_rows(self):
        rows_5 = '\n'.join(
            f'| Paper{i} 202{i % 10} | Model{i}，{800 + i * 100} 患者 | bacc 0.7{i} | +0.0{i}；局限{i} |'
            for i in range(1, 6)
        )
        table_5 = """### 高一档期刊近期 3–5 篇同任务论文 4 列对标卡

| 论文/年份 | 核心方法与数据规模 | 主指标基线 | 本研究相对增量与局限 |
|---|---|---|---|
""" + rows_5 + '\n'
        self.write_plan(make_medai_plan(benchmark_table=table_5))
        rep_5 = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertTrue(rep_5['valid'], rep_5)
        self.assertEqual(rep_5['errors'], [])

        rows_6 = '\n'.join(
            f'| Paper{i} 202{i % 10} | Model{i}，{800 + i * 100} 患者 | bacc 0.7{i} | +0.0{i}；局限{i} |'
            for i in range(1, 7)
        )
        table_6 = """### 高一档期刊近期 3–5 篇同任务论文 4 列对标卡

| 论文/年份 | 核心方法与数据规模 | 主指标基线 | 本研究相对增量与局限 |
|---|---|---|---|
""" + rows_6 + '\n'
        self.write_plan(make_medai_plan(benchmark_table=table_6))
        rep_6 = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertFalse(rep_6['valid'], rep_6)
        self.assertTrue(any('超出精炼范围' in e and '3–5' in e for e in rep_6['errors']), rep_6['errors'])

    def test_dirty_markdown_positive_case_passes_cleanly(self):
        declaration = '- **MedAI 定位轨** ： **Track M**（方法创新向，非 Track C 临床验证路线）'
        dirty_table = """### 高一档期刊近期 3–5 篇同任务论文 4 列对标卡

论文/年份 | 核心方法与数据规模 | 主指标基线 | 本研究相对增量与局限
:--- | ---: | :--- | ---
Li 2024 | CNN + Transformer \\| hybrid（n=1,200） | bacc 0.81 | +0.02；单中心
Wang 2025 | ViT 微调（n=2,000） | bacc 0.82 | +0.01；无外部验证
Chen 2023 | nnU-Net（n=800） | bacc 0.79 | +0.04；小样本
"""
        dirty_axis = """### 四轴单归属自查（问题/数据/方法/临床验证）

| 改动项 | 所属单一轴（问题/数据/方法/临床验证） | 对应验证与对照边界 |
|:---|:---|:---|
| 完成跨中心临床验证 | 临床验证轴 (clinical_validation) | 外部中心验证，不复计为方法创新 |
"""
        self.write_plan(make_medai_plan(declaration=declaration, benchmark_table=dirty_table, axis_block=dirty_axis))
        rep = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertTrue(rep['valid'], rep)
        self.assertEqual(rep['errors'], [])
        self.assertEqual(rep['warnings'], [])
        self.assertEqual(rep['medai_track'], 'Track M')

    def test_multi_axis_change_assignments_are_rejected_cleanly(self):
        for axis_expr in ('方法轴+数据轴', 'method/data', '数据与方法轴', '方法与临床验证轴', '双轴'):
            with self.subTest(axis_expr=axis_expr):
                axis_block = """### 四轴单归属自查（问题/数据/方法/临床验证）

| 改动项 | 所属单一轴（问题/数据/方法/临床验证） | 对应验证与对照边界 |
|---|---|---|
| 引入多尺度模块并扩充数据 | """ + axis_expr + """ | 独立消融 |
"""
                self.write_plan(make_medai_plan(axis_block=axis_block))
                rep = vp.validate_plan(self.plan_path, mode='rolling')
                self.assertFalse(rep['valid'])
                self.assertTrue(any('四轴单归属违规' in e for e in rep['errors']), rep['errors'])

    def test_bullet_change_to_single_axis_mapping_is_accepted(self):
        bullet_variants = (
            '- 改动项：增加多中心训练数据；所属单一轴：数据轴',
            '- 改动内容：完成跨中心临床验证，归属轴：clinical_validation',
            '- 增加多中心训练数据 → 数据轴',
            '- 引入边界感知模块 — method',
        )
        for bullet in bullet_variants:
            with self.subTest(bullet=bullet):
                axis_block = '### 四轴单归属自查\n\n' + bullet + '\n'
                self.write_plan(make_medai_plan(axis_block=axis_block))
                rep = vp.validate_plan(self.plan_path, mode='rolling')
                self.assertTrue(rep['valid'], rep)
                self.assertEqual(rep['errors'], [])

    def test_track_mention_in_plain_prose_is_not_a_structural_anchor(self):
        prose_plan = GOOD_ROLLING_PLAN + '\n后续文献讨论可比较 Track M 风格研究，但本行不是 MedAI v2 定位声明。\n'
        self.write_plan(prose_plan)
        rep = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertTrue(rep['valid'], rep)
        self.assertFalse(rep['medai_checked'])
        self.assertIsNone(rep['medai_track'])

    def test_arrow_prose_outside_four_axis_and_contrast_parenthetical_do_not_false_positive(self):
        declaration = '- **MedAI 定位轨**：`Track M`（方法创新向，区别于 Track C 与 Track MC）'
        plan = make_medai_plan(declaration=declaration) + (
            '\n- **动机因果链**：Raw 3D CT input → clinical risk prediction with multicenter data and method baseline\n'
        )
        self.write_plan(plan)
        rep = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertTrue(rep['valid'], rep)
        self.assertEqual(rep['errors'], [])
        self.assertEqual(rep['medai_track'], 'Track M')

    def test_legacy_plan_colon_track_cohort_code_is_not_medai_triggered_api_and_cli(self):
        legacy_with_cohort_code = GOOD_ROLLING_PLAN + (
            '\n- 比较队列：Track C（数据中心的外部队列代号）\n'
            '- 辅助队列: Track M（历史项目批次名）\n'
        )
        self.write_plan(legacy_with_cohort_code)
        rep = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertTrue(rep['valid'], rep)
        self.assertEqual(rep['errors'], [])
        self.assertEqual(rep['warnings'], [])
        self.assertFalse(rep['medai_checked'])
        self.assertIsNone(rep['medai_track'])

        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / 'validate_plan.py'), str(self.plan_path)],
            capture_output=True, text=True, encoding='utf-8',
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        cli_rep = json.loads(proc.stdout)
        self.assertTrue(cli_rep['valid'])
        self.assertEqual(cli_rep['errors'], [])
        self.assertEqual(cli_rep['warnings'], [])
        self.assertFalse(cli_rep['medai_checked'])
        self.assertIsNone(cli_rep['medai_track'])

    def test_benchmark_card_rejects_duplicate_papers_and_incomplete_placeholder_columns(self):
        # 1. Exact T4-R1 cold case: same paper repeated 3 times AND 2 columns placeholder.
        repeated_incomplete = """### 高一档期刊近期 3–5 篇同任务论文 4 列对标卡

| 论文/年份 | 核心方法与数据规模 | 主指标基线 | 本研究相对增量与局限 |
|---|---|---|---|
| Li 2024 | CNN，1,200 患者 | 待填 | 待补 |
| Li 2024 | CNN，1,200 患者 | 待填 | TBD |
| Li 2024 | CNN，1,200 患者 | — | N/A |
"""
        self.write_plan(make_medai_plan(benchmark_table=repeated_incomplete))
        rep1 = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertFalse(rep1['valid'], rep1)
        self.assertTrue(any('未填齐或含占位词' in e for e in rep1['errors']), rep1['errors'])
        self.assertTrue(any('有效不同论文数不足' in e for e in rep1['errors']), rep1['errors'])

        # 2. Dirty-format duplicate papers (Markdown bold/punctuation variations) with all 4 columns filled.
        dirty_dups = """### 高一档期刊近期 3–5 篇同任务论文 4 列对标卡

| 论文/年份 | 核心方法与数据规模 | 主指标基线 | 本研究相对增量与局限 |
|---|---|---|---|
| Li 2024 | CNN，1,200 患者 | bacc 0.80 | +0.03；单中心 |
| **Li, 2024** | CNN，1,200 患者 | bacc 0.80 | +0.03；单中心 |
| `Li-2024` | CNN，1,200 患者 | bacc 0.80 | +0.03；单中心 |
"""
        self.write_plan(make_medai_plan(benchmark_table=dirty_dups))
        rep2 = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertFalse(rep2['valid'], rep2)
        self.assertTrue(any('重复论文条目' in e for e in rep2['errors']), rep2['errors'])
        self.assertTrue(any('有效不同论文数不足' in e for e in rep2['errors']), rep2['errors'])

        # 3. 3 valid distinct papers + 1 incomplete row (blank 4th col) + 1 all-placeholder row.
        mixed_dirty = """### 高一档期刊近期 3–5 篇同任务论文 4 列对标卡

| 论文/年份 | 核心方法与数据规模 | 主指标基线 | 本研究相对增量与局限 |
|---|---|---|---|
| Li 2024 | CNN，1,200 患者 | bacc 0.80 | +0.03；单中心 |
| Wang 2025 | ViT，2,000 患者 | bacc 0.82 | +0.01；无外部 |
| Chen 2023 | nnU-Net，800 患者 | bacc 0.79 | +0.04；小样本 |
| Zhou 2024 | Swin，900 患者 | bacc 0.81 |  |
| {待填} | {待填} | {待填} | {待填} |
"""
        self.write_plan(make_medai_plan(benchmark_table=mixed_dirty))
        rep3 = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertFalse(rep3['valid'], rep3)
        self.assertTrue(any('未填齐或含占位词' in e for e in rep3['errors']), rep3['errors'])
        self.assertTrue(any('纯占位符行' in e for e in rep3['errors']), rep3['errors'])

    def test_four_axis_rejects_cross_row_conflict_and_placeholder_rows(self):
        # 1. Exact T4-R1 cold case: same change mapped to method & clinical_validation across rows + placeholder row.
        cross_and_placeholder = """### 四轴单归属自查（问题/数据/方法/临床验证）

| 改动项 | 所属单一轴（问题/数据/方法/临床验证） | 对应验证与对照边界 |
|---|---|---|
| 边界感知多尺度模块 | method | 独立消融 |
| **边界感知多尺度模块** | clinical_validation | 外部中心复核 |
| 待补充改动 | 待填 | 待补 |
"""
        self.write_plan(make_medai_plan(axis_block=cross_and_placeholder))
        rep1 = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertFalse(rep1['valid'], rep1)
        self.assertTrue(any('跨行冲突' in e for e in rep1['errors']), rep1['errors'])
        self.assertTrue(any('未填或占位映射行' in e for e in rep1['errors']), rep1['errors'])

        # 2. Dirty cross-source conflict (table row vs bullet line for same change item with punctuation variance).
        mixed_cross = """### 四轴单归属自查（问题/数据/方法/临床验证）

| 改动项 | 所属单一轴（问题/数据/方法/临床验证） | 对应验证与对照边界 |
|---|---|---|
| 难例重采样策略 | 数据轴 | 验证集对照 |

- **改动项**：`难例重采样策略`；**所属单一轴**：方法轴
"""
        self.write_plan(make_medai_plan(axis_block=mixed_cross))
        rep2 = vp.validate_plan(self.plan_path, mode='rolling')
        self.assertFalse(rep2['valid'], rep2)
        self.assertTrue(any('跨行冲突' in e for e in rep2['errors']), rep2['errors'])

        # 3. Valid row plus trailing empty/TBD bullet axis mapping.
        for bad_bullet in (
            '- 改动项：裁剪增强；所属单一轴：',
            '- 数据重采样 → TBD',
            '- 改动项：损失调整；所属单一轴：待补',
        ):
            with self.subTest(bad_bullet=bad_bullet):
                block = MEDAI_AXIS_SINGLE + '\n' + bad_bullet + '\n'
                self.write_plan(make_medai_plan(axis_block=block))
                rep3 = vp.validate_plan(self.plan_path, mode='rolling')
                self.assertFalse(rep3['valid'], rep3)
                self.assertTrue(any('未填或占位映射行' in e for e in rep3['errors']), rep3['errors'])

    def test_short_column_rows_in_benchmark_and_axis_tables_are_rejected_and_keep_scanning(self):
        # 1. Exact T4-R2 A5 benchmark cold case: 3 valid papers + appended 3-col row `| Lin 2024 | CNN | Dice .85 |`
        #    PLUS a trailing duplicate paper AFTER the short row to prove parser never breaks early.
        bench_with_short = """### 高一档期刊近期 3–5 篇同任务论文 4 列对标卡

| 论文/年份 | 核心方法与数据规模 | 主指标基线 | 本研究相对增量与局限 |
|---|---|---|---|
| Li 2024 | 领域预训练 CNN，1,200 患者 | bacc 0.80 | +0.03；单中心局限 |
| Wang 2025 | ViT 微调，2,000 患者 | bacc 0.82 | +0.01；缺少外部验证 |
| Chen 2023 | nnU-Net 强基线，800 患者 | bacc 0.79 | +0.04；小样本 |
| Lin 2024 | CNN | Dice .85 |
| Li 2024 | 重复项 | bacc 0.80 | +0.03；重复验证 |
"""
        self.write_plan(make_medai_plan(benchmark_table=bench_with_short))
        rep_b = vp.validate_plan(self.plan_path, mode='rolling', strict_medai=True)
        self.assertFalse(rep_b['valid'], rep_b)
        self.assertTrue(any('缺列' in e for e in rep_b['errors']), rep_b['errors'])
        self.assertTrue(any('重复论文条目' in e for e in rep_b['errors']), rep_b['errors'])

        proc_b = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / 'validate_plan.py'), str(self.plan_path), '--strict-medai'],
            capture_output=True, text=True, encoding='utf-8',
        )
        self.assertEqual(proc_b.returncode, 1, proc_b.stdout + proc_b.stderr)

        # Also test exact 3 valid papers + ONLY the 3-col row (no trailing duplicate).
        bench_short_only = """### 高一档期刊近期 3–5 篇同任务论文 4 列对标卡

| 论文/年份 | 核心方法与数据规模 | 主指标基线 | 本研究相对增量与局限 |
|---|---|---|---|
| Li 2024 | 领域预训练 CNN，1,200 患者 | bacc 0.80 | +0.03；单中心局限 |
| Wang 2025 | ViT 微调，2,000 患者 | bacc 0.82 | +0.01；缺少外部验证 |
| Chen 2023 | nnU-Net 强基线，800 患者 | bacc 0.79 | +0.04；小样本 |
| Lin 2024 | CNN | Dice .85 |
"""
        self.write_plan(make_medai_plan(benchmark_table=bench_short_only))
        rep_b2 = vp.validate_plan(self.plan_path, mode='rolling', strict_medai=True)
        self.assertFalse(rep_b2['valid'], rep_b2)
        self.assertTrue(any('缺列' in e for e in rep_b2['errors']), rep_b2['errors'])

        # 2. Exact T4-R2 A5 four-axis cold case: valid mapping + appended 1-col row `| 阈值分层 |`
        #    PLUS a trailing cross-row conflict AFTER the short row to prove subsequent rows are still audited.
        axis_with_short = """### 四轴单归属自查（问题/数据/方法/临床验证）

| 改动项 | 所属单一轴（问题/数据/方法/临床验证） | 对应验证与对照边界 |
|---|---|---|
| 温度标定 | method | 独立消融 |
| 阈值分层 |
| 温度标定 | clinical_validation | 外部验证 |
"""
        self.write_plan(make_medai_plan(axis_block=axis_with_short))
        rep_a = vp.validate_plan(self.plan_path, mode='rolling', strict_medai=True)
        self.assertFalse(rep_a['valid'], rep_a)
        self.assertTrue(any('缺列' in e for e in rep_a['errors']), rep_a['errors'])
        self.assertTrue(any('跨行冲突' in e for e in rep_a['errors']), rep_a['errors'])

        proc_a = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / 'validate_plan.py'), str(self.plan_path), '--strict-medai'],
            capture_output=True, text=True, encoding='utf-8',
        )
        self.assertEqual(proc_a.returncode, 1, proc_a.stdout + proc_a.stderr)

        # Also test valid mapping + ONLY `| 阈值分层 |` (exit 1).
        axis_short_only = """### 四轴单归属自查（问题/数据/方法/临床验证）

| 改动项 | 所属单一轴（问题/数据/方法/临床验证） | 对应验证与对照边界 |
|---|---|---|
| 引入边界感知多尺度模块 | 方法轴（method） | 独立消融与目标子群退化验证 |
| 阈值分层 |
"""
        self.write_plan(make_medai_plan(axis_block=axis_short_only))
        rep_a2 = vp.validate_plan(self.plan_path, mode='rolling', strict_medai=True)
        self.assertFalse(rep_a2['valid'], rep_a2)
        self.assertTrue(any('缺列' in e for e in rep_a2['errors']), rep_a2['errors'])

    def test_benchmark_card_deduplicates_normalized_doi_pmid_pmcid_and_arxiv(self):
        # 1. Exact T4-R1 A2 cold case: same DOI with "DOI: ..." vs "https://doi.org/..." across different titles.
        same_doi_table = MEDAI_BENCHMARK_3_ROWS.replace(
            'Li 2024', 'Li 2024（DOI: 10.99999/qa-synthetic-a）',
        ).replace(
            'Wang 2025', 'Boundary Models 2024（https://doi.org/10.99999/qa-synthetic-a）',
        )
        self.write_plan(make_medai_plan(benchmark_table=same_doi_table))
        rep_doi = vp.validate_plan(self.plan_path, mode='rolling', strict_medai=True)
        self.assertFalse(rep_doi['valid'], rep_doi)
        self.assertTrue(any('对标文献重复' in e and 'doi:10.99999/qa-synthetic-a' in e for e in rep_doi['errors']), rep_doi['errors'])
        self.assertTrue(any('有效不同论文数不足' in e and '仅 2 篇' in e for e in rep_doi['errors']), rep_doi['errors'])

        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / 'validate_plan.py'), str(self.plan_path), '--strict-medai'],
            capture_output=True, text=True, encoding='utf-8',
        )
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)

        # 2. Adversarial DOI variants: http://dx.doi.org/, uppercase DOI, trailing punctuation, URL-encoded %2F.
        doi_variants_table = """### 高一档期刊近期 3–5 篇同任务论文 4 列对标卡

| 论文/年份 | 核心方法与数据规模 | 主指标基线 | 本研究相对增量与局限 |
|---|---|---|---|
| Smith 2024 (DOI: 10.1038/S41591-024-0001.) | CNN，1,200 患者 | bacc 0.80 | +0.03；单中心 |
| Multi-Scale OCT 2024 (http://dx.doi.org/10.1038%2Fs41591-024-0001/) | CNN，1,200 患者 | bacc 0.80 | +0.03；同文异写 |
| Chen 2023 (DOI: 10.1148/radiol.20230001) | nnU-Net，800 患者 | bacc 0.79 | +0.04；小样本 |
"""
        self.write_plan(make_medai_plan(benchmark_table=doi_variants_table))
        rep_enc = vp.validate_plan(self.plan_path, mode='rolling', strict_medai=True)
        self.assertFalse(rep_enc['valid'], rep_enc)
        self.assertTrue(any('doi:10.1038/s41591-024-0001' in e for e in rep_enc['errors']), rep_enc['errors'])
        self.assertTrue(any('有效不同论文数不足' in e for e in rep_enc['errors']), rep_enc['errors'])

        # 3. Same PMID, PMCID, or arXiv ID (v1 vs v2 / pdf URL) under completely different titles must fail.
        id_collision_cases = (
            (
                'pmid',
                'pmid:38123456',
                'Li 2024（PMID: 38123456）',
                'Deep OCT Net [PubMed](https://pubmed.ncbi.nlm.nih.gov/38123456/)',
            ),
            (
                'pmcid',
                'pmcid:pmc10987654',
                'Li 2024（PMCID: PMC10987654）',
                'Retinal Seg 2024（https://pmc.ncbi.nlm.nih.gov/articles/PMC10987654/）',
            ),
            (
                'arxiv',
                'arxiv:2401.12345',
                'Li 2024（arXiv:2401.12345v1）',
                'BoundaryNet 2024（https://arxiv.org/pdf/2401.12345v2.pdf）',
            ),
        )
        for label, expected_id, col1, col2 in id_collision_cases:
            with self.subTest(id_scheme=label):
                tbl = MEDAI_BENCHMARK_3_ROWS.replace('Li 2024', col1).replace('Wang 2025', col2)
                self.write_plan(make_medai_plan(benchmark_table=tbl))
                rep_id = vp.validate_plan(self.plan_path, mode='rolling', strict_medai=True)
                self.assertFalse(rep_id['valid'], rep_id)
                self.assertTrue(any(expected_id in e for e in rep_id['errors']), rep_id['errors'])
                self.assertTrue(any('有效不同论文数不足' in e for e in rep_id['errors']), rep_id['errors'])

        # 4. Three genuinely distinct papers with distinct DOIs / PMID / arXiv MUST pass cleanly (exit 0).
        distinct_ids_table = """### 高一档期刊近期 3–5 篇同任务论文 4 列对标卡

| 论文/年份 | 核心方法与数据规模 | 主指标基线 | 本研究相对增量与局限 |
|---|---|---|---|
| Li 2024（DOI: 10.1038/s41591-024-0001，Nature Medicine） | CNN，1,200 患者 | bacc 0.80 | +0.03；单中心 |
| Wang 2025（https://doi.org/10.1148/radiol.20250002，PMID: 39111111） | ViT，2,000 患者 | bacc 0.82 | +0.01；无外部 |
| Chen 2023（arXiv:2312.54321v2，PMCID: PMC10999999） | nnU-Net，800 患者 | bacc 0.79 | +0.04；小样本 |
"""
        self.write_plan(make_medai_plan(benchmark_table=distinct_ids_table))
        rep_ok = vp.validate_plan(self.plan_path, mode='rolling', strict_medai=True)
        self.assertTrue(rep_ok['valid'], rep_ok)
        self.assertEqual(rep_ok['errors'], [])

    def test_benchmark_card_primary_col_only_and_arxiv_doi_equivalence(self):
        heading = MEDAI_BENCHMARK_3_ROWS.split('| Li 2024', 1)[0]
        first = '| Myronenko 2018 (arXiv:1810.11654) | 3D encoder-decoder with autoencoder regularization, BraTS 2018 | Dice per tumor region | Recheck across dataset years |'
        second = '| Isensee et al. 2020 (arXiv:2011.00848) | BraTS-specific nnU-Net, BraTS 2020 | Dice and HD95 | Match post-processing when comparing |'
        third = '| Myronenko and Hatamizadeh 2020 (arXiv:2001.02040) | Encoder-decoder approach, BraTS 2019 | Dice per tumor region | Match challenge protocol |'

        # 1. Three distinct primary papers MUST pass cleanly.
        self.write_plan(make_medai_plan(benchmark_table=heading + '\n'.join([first, second, third]) + '\n'))
        rep_distinct = vp.validate_plan(self.plan_path, mode='rolling', strict_medai=True)
        self.assertTrue(rep_distinct['valid'], rep_distinct)
        self.assertEqual(rep_distinct['errors'], [])

        # 2. Exact T4-R2 A2 case: shared background method citation in column 4 (and even citing row 1's ID
        #    as predecessor in row 2's col 4 remark) MUST NOT pollute primary-paper identity in col 0 (exit 0).
        shared_method_rows = [
            first[:-2] + ' (shared method reference arXiv:1606.06650; backbone DOI: 10.1007/978-3-319-46723-8_49) |',
            second[:-2] + ' (improves over arXiv:1810.11654) |',
            third[:-2] + ' (shared method reference arXiv:1606.06650; backbone DOI: 10.1007/978-3-319-46723-8_49) |',
        ]
        self.write_plan(make_medai_plan(benchmark_table=heading + '\n'.join(shared_method_rows) + '\n'))
        rep_shared = vp.validate_plan(self.plan_path, mode='rolling', strict_medai=True)
        self.assertTrue(rep_shared['valid'], rep_shared)
        self.assertEqual(rep_shared['errors'], [])
        proc_shared = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / 'validate_plan.py'), str(self.plan_path), '--strict-medai'],
            capture_output=True, text=True, encoding='utf-8',
        )
        self.assertEqual(proc_shared.returncode, 0, proc_shared.stdout + proc_shared.stderr)

        # 3. Same arXiv paper via v1 ID vs versioned abs URL, or arXiv ID vs DataCite official arXiv DOI
        #    (plain, versioned, percent-encoded, old-style category ID), plus encoded vs bare DOI and NCBI URLs -> exit 1.
        equiv_cases = (
            (
                'same_arxiv_v1_and_versioned_url',
                'arxiv:1810.11654',
                [
                    first.replace('1810.11654', '1810.11654v1'),
                    first.replace('Myronenko 2018 (arXiv:1810.11654)', '3D MRI brain tumor segmentation (https://arxiv.org/abs/1810.11654v2)'),
                    second,
                ],
            ),
            (
                'same_paper_arxiv_id_and_its_resolver_doi',
                'arxiv:1810.11654',
                [
                    first,
                    first.replace('Myronenko 2018 (arXiv:1810.11654)', '3D MRI brain tumor segmentation (https://doi.org/10.48550/arXiv.1810.11654)'),
                    second,
                ],
            ),
            (
                'same_paper_arxiv_url_and_encoded_versioned_resolver_doi',
                'arxiv:1810.11654',
                [
                    first.replace('arXiv:1810.11654', 'https://arxiv.org/pdf/1810.11654v1.pdf'),
                    first.replace('Myronenko 2018 (arXiv:1810.11654)', 'Autoencoder Brain Seg (https://dx.doi.org/10.48550%2FarXiv.1810.11654v2)'),
                    second,
                ],
            ),
            (
                'same_old_style_arxiv_and_resolver_doi',
                'arxiv:hep-th/9901001',
                [
                    first.replace('arXiv:1810.11654', 'arXiv:hep-th/9901001v1'),
                    first.replace('Myronenko 2018 (arXiv:1810.11654)', 'Legacy Preprint (https://doi.org/10.48550/arXiv.hep-th/9901001)'),
                    second,
                ],
            ),
            (
                'same_doi_encoded_and_bare',
                'doi:10.99999/qa-doi',
                [
                    first.replace('arXiv:1810.11654', 'https://dx.doi.org/10.99999%2FQA-DOI'),
                    first.replace('Myronenko 2018 (arXiv:1810.11654)', '3D MRI brain tumor segmentation (10.99999/qa-doi)'),
                    second,
                ],
            ),
            (
                'same_pmcid_and_ncbi_url',
                'pmcid:pmc10987654',
                [
                    first.replace('arXiv:1810.11654', 'PMCID: PMC10987654'),
                    first.replace('Myronenko 2018 (arXiv:1810.11654)', 'Brain Seg (https://www.ncbi.nlm.nih.gov/pmc/articles/PMC10987654/)'),
                    second,
                ],
            ),
        )
        for label, expected_cid, rows in equiv_cases:
            with self.subTest(equiv_case=label):
                self.write_plan(make_medai_plan(benchmark_table=heading + '\n'.join(rows) + '\n'))
                rep_eq = vp.validate_plan(self.plan_path, mode='rolling', strict_medai=True)
                self.assertFalse(rep_eq['valid'], rep_eq)
                self.assertTrue(any(expected_cid in e for e in rep_eq['errors']), rep_eq['errors'])
                self.assertTrue(any('有效不同论文数不足' in e and '仅 2 篇' in e for e in rep_eq['errors']), rep_eq['errors'])
                proc_eq = subprocess.run(
                    [sys.executable, str(SCRIPTS_DIR / 'validate_plan.py'), str(self.plan_path), '--strict-medai'],
                    capture_output=True, text=True, encoding='utf-8',
                )
                self.assertEqual(proc_eq.returncode, 1, proc_eq.stdout + proc_eq.stderr)


if __name__ == '__main__':
    unittest.main()
