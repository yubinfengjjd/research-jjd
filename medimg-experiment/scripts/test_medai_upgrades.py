"""Regression tests for MedAI upgrades ②–⑤ in medimg-experiment.

These tests use fast deterministic synthetic training / locked-test scripts.  They
cover the Python APIs in medexp.* as well as the controller.py CLI surface without
requiring any real dataset, GPU, or long-running model training.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPTS_DIR.parent
CONTROLLER_PATH = SCRIPTS_DIR / 'controller.py'
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from medexp import medai_gates, study  # noqa: E402
from medexp.common import GateError, read_json  # noqa: E402
from medexp.config import validate_config  # noqa: E402


TRAIN_SCRIPT = r'''
import argparse
import json
from pathlib import Path

VAL = {
    'baseline': (0.700, 0.550),
    'proposed': (0.820, 0.750),
    'proposed_v1': (0.820, 0.750),
    'ablation_no_module': (0.760, 0.620),
    'engineering_prep': (0.770, 0.600),
    'budget_control': (0.800, 0.720),
    'same_backbone_control': (0.760, 0.640),
    'gt_control': (0.750, 0.630),
}

parser = argparse.ArgumentParser()
parser.add_argument('--model', required=True)
parser.add_argument('--seed', type=int, required=True)
parser.add_argument('--output-dir', required=True)
parser.add_argument('--epochs', type=int, default=1)
args = parser.parse_args()

if args.model not in VAL:
    raise SystemExit(f'unknown synthetic model: {args.model}')
overall, hard_subgroup = VAL[args.model]
out = Path(args.output_dir)
out.mkdir(parents=True, exist_ok=True)
(out / 'model.json').write_text(json.dumps({'model': args.model, 'seed': args.seed}), encoding='utf-8')
result = {
    'metrics': {
        'bacc': overall,
        'macro_f1': round(overall - 0.01, 6),
    },
    'subgroup_metrics': {
        'hard_subgroup': {
            'bacc': hard_subgroup,
            'n_cases': 12,
        },
    },
    'artifacts': ['model.json'],
    'notes': 'deterministic synthetic validation run',
}
(out / 'result.json').write_text(json.dumps(result), encoding='utf-8')
'''


TEST_SCRIPT = r'''
import argparse
import json
from pathlib import Path

TEST = {
    'baseline': (0.666, 0.501),
    'proposed': (0.799, 0.709),
    'proposed_v1': (0.799, 0.709),
    'ablation_no_module': (0.706, 0.556),
    'engineering_prep': (0.733, 0.522),
}

parser = argparse.ArgumentParser()
parser.add_argument('--run-dir', required=True)
parser.add_argument('--output', required=True)
args = parser.parse_args()

run_dir = Path(args.run_dir)
checkpoint = json.loads((run_dir / 'model.json').read_text(encoding='utf-8'))
model = checkpoint['model']
overall, hard_subgroup = TEST[model]
out = Path(args.output)
out.mkdir(parents=True, exist_ok=True)
result = {
    'metrics': {
        'bacc': overall,
        'macro_f1': round(overall - 0.01, 6),
    },
    'subgroup_metrics': {
        'hard_subgroup': {
            'bacc': hard_subgroup,
            'n_cases': 9,
        },
    },
}
(out / 'result.json').write_text(json.dumps(result), encoding='utf-8')
'''


AUDIT_SCRIPT = r'''
import argparse
import json
from pathlib import Path

parser = argparse.ArgumentParser()
parser.add_argument('--output', required=True)
args = parser.parse_args()
result = {
    'group_unit': 'patient_id',
    'splits': {
        'train': {
            'group_ids': ['TRAIN_P001', 'TRAIN_P002', 'TRAIN_P003'],
            'class_counts': {'0': 2, '1': 1},
        },
        'val': {
            'group_ids': ['VAL_P001', 'VAL_P002'],
            'class_counts': {'0': 1, '1': 1},
        },
        'test': {
            'group_ids': ['TEST_P001', 'TEST_P002'],
            'class_counts': {'0': 1, '1': 1},
        },
    },
}
out = Path(args.output)
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(json.dumps(result), encoding='utf-8')
'''


VALID_AUTOPSY_SPLIT_LINE = '数据分集：val（仅验证集，零触碰锁定测试集）'
LOCKED_TEST_SENTINELS = {0.666, 0.501, 0.799, 0.709, 0.706, 0.556, 0.733, 0.522}


def write_json_file(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def valid_autopsy_text(split_line: str = VALID_AUTOPSY_SPLIT_LINE) -> str:
    return f'''# Step 1.5 验证集基线失效解剖

- **{split_line}**

## 1. 基线高发失效模式解剖

FM-1：小病灶低对比度漏检是主要失效模式。该判断只来自验证集错误案例复核，
不读取、不统计、不派生任何锁定测试集信息。

## 2. 难例子群定位

目标难例子群为 `hard_subgroup`（小病灶 / 低对比度验证病例）。
后续路线修订必须说明改动项如何针对该失效模式并改善该子群。
'''


def meta_entry(entry_id: str, role: str = 'proposed', **metadata) -> dict:
    item = {'id': entry_id, 'role': role}
    item.update(metadata)
    return item


class MedAIStudyCase(unittest.TestCase):
    """Shared fast synthetic-study harness."""

    def setUp(self) -> None:
        self._tmp_obj = tempfile.TemporaryDirectory(prefix='medai-upgrades-')
        self.tmp = Path(self._tmp_obj.name)
        self.project = self.tmp / 'project'
        self.code_dir = self.project / '01_analysis' / 'src'
        self.data_dir = self.tmp / 'readonly_dataset'
        self.plan_file = self.project / '00_plan' / 'project-plan.md'
        self.code_dir.mkdir(parents=True)
        self.data_dir.mkdir(parents=True)
        self.plan_file.parent.mkdir(parents=True)
        self.plan_file.write_text('# synthetic plan\n\nMedAI regression-test fixture.\n', encoding='utf-8')
        (self.data_dir / 'README.txt').write_text('synthetic read-only dataset placeholder\n', encoding='utf-8')
        (self.code_dir / 'train.py').write_text(TRAIN_SCRIPT, encoding='utf-8')
        (self.code_dir / 'evaluate_test.py').write_text(TEST_SCRIPT, encoding='utf-8')
        (self.code_dir / 'audit_split.py').write_text(AUDIT_SCRIPT, encoding='utf-8')

    def tearDown(self) -> None:
        self._tmp_obj.cleanup()

    def train_command(self, model: str) -> list[str]:
        return [
            '{python}', 'train.py', '--model', model,
            '--seed', '{seed}', '--output-dir', '{output_dir}', '--epochs', '1',
        ]

    def make_entry(self, entry_id: str, role: str, description: str, model: str | None = None) -> dict:
        return {
            'id': entry_id,
            'role': role,
            'description': description,
            'command': self.train_command(model or entry_id),
        }

    def legacy_entries(self) -> list[dict]:
        return [
            self.make_entry('baseline', 'baseline', '强基线模型'),
            self.make_entry('proposed', 'proposed', '候选方法'),
        ]

    def module_entries(self) -> list[dict]:
        proposed = self.make_entry('proposed', 'proposed', '边界感知多尺度候选方法')
        proposed.update({
            'claim': '边界感知多尺度模块改善小病灶低对比度漏检',
            'claim_type': 'module',
            'innovation_axis': 'method',
            'target_failure_mode': '小病灶低对比度漏检',
            'target_val_subgroup': 'hard_subgroup',
            'required_controls': {
                'ablation_entry': 'ablation_no_module',
                'target_subgroup_degradation_check': True,
                'matched_budget_rationale': '参数量与训练预算已匹配；无额外可行的独立同预算对照',
            },
        })
        return [
            self.make_entry('baseline', 'baseline', '强基线模型'),
            proposed,
            self.make_entry('ablation_no_module', 'ablation', '移除核心模块的独立消融对照'),
        ]

    def evidence_entries(self) -> list[dict]:
        entries = self.module_entries()
        engineering = self.make_entry('engineering_prep', 'proposed', '重采样与裁剪工程预处理')
        engineering.update({
            'claim': '重采样与裁剪仅作为常规工程预处理',
            'claim_type': 'engineering_preprocessing',
            'innovation_axis': 'data',
        })
        entries.append(engineering)
        return entries

    def medai_gates_config(self, **overrides) -> dict:
        gates = {
            'track': 'Track M',
            'require_val_error_autopsy': True,
            'require_revise_binding': True,
            'require_ablation_binding': True,
        }
        gates.update(overrides)
        return gates

    def make_config(
        self,
        *,
        entries: list[dict] | None = None,
        gates: dict | None = None,
        study_id: str = 'medai-upgrades-demo',
        max_routes: int = 8,
    ) -> dict:
        cfg = {
            'schema_version': 3,
            'study_id': study_id,
            'task': 'multiclass_classification',
            'hypothesis': '合成回归测试：候选方法在验证集总体与 hard_subgroup 上优于基线',
            'plan_path': str(self.plan_file),
            'project_root': str(self.project),
            'code_dir': str(self.code_dir),
            'sync_parent_project': False,
            'primary_metric': {'name': 'bacc', 'direction': 'higher', 'target': 0.8},
            'secondary_metrics': [{'name': 'macro_f1', 'direction': 'higher'}],
            'data': {
                'paths': [str(self.data_dir)],
                'group_unit': 'patient_id',
                'labels_source': 'synthetic labels',
                'split_reference': 'deterministic synthetic split audit',
            },
            'split_audit': {
                'command': ['{python}', 'audit_split.py', '--output', '{output}'],
                'timeout_seconds': 30,
            },
            'test': {
                'policy': 'locked',
                'reference': 'synthetic locked test cohort',
                'command': ['{python}', 'evaluate_test.py', '--run-dir', '{run_dir}', '--output', '{output}'],
                'timeout_seconds': 30,
            },
            'reference': 'baseline',
            'entries': entries if entries is not None else self.legacy_entries(),
            'seeds': [0],
            'budgets': {
                'max_training_seconds': 600,
                'run_timeout_seconds': 60,
                'max_routes': max_routes,
            },
            'environment': {
                'python': sys.executable,
                'device': 'cpu',
                'inherit_cache': True,
            },
            'ci': None,
        }
        if gates is not None:
            cfg['medai_gates'] = gates
        return cfg

    def init_study(self, cfg: dict) -> tuple[dict, Path]:
        validate_config(cfg)
        cfg_path = self.tmp / f'{cfg["study_id"]}-config.json'
        write_json_file(cfg_path, cfg)
        root = self.project / '01_analysis' / cfg['study_id']
        state = study.init(root, cfg_path, 'pytest synthetic authorization', no_project_sync=True)
        return state, root

    def run_formal_entries(self, root: Path, entry_ids: list[str]) -> dict[str, dict]:
        study.audit(root, no_project_sync=True)
        records = {}
        for entry_id in entry_ids:
            rec = study.run_entry(root, entry_id, 0, 'formal', no_project_sync=True)
            self.assertEqual('completed', rec['status'], rec.get('error'))
            records[entry_id] = rec
        return records

    def snapshot_and_pretest(self, root: Path) -> dict:
        snap = study.snapshot(root)
        return study.pretest_check(
            root,
            'pytest-independent-reviewer',
            'pass',
            'synthetic independent pre-test check passed',
            ['train.py', 'evaluate_test.py', 'audit_split.py'],
            expect_snapshot_digest=snap['snapshot_digest'],
            expect_route_id=snap['route_id'],
            expect_route_revision=snap['route_revision'],
            expect_split_hash=snap['split_hash'],
            expect_code_sha256=snap['code_sha256'],
            expect_config_sha256=snap['config_sha256'],
            expect_val_run_ids=list(snap['val_run_ids']),
            qa_message_id='qa-msg-synthetic-001',
        )

    def run_controller(self, *args, expect: int = 0) -> tuple[subprocess.CompletedProcess, dict | None]:
        cmd = [sys.executable, '-X', 'utf8', str(CONTROLLER_PATH)] + [str(a) for a in args]
        proc = subprocess.run(
            cmd,
            cwd=str(SCRIPTS_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=60,
        )
        self.assertEqual(
            expect,
            proc.returncode,
            f'controller exit mismatch\ncmd={cmd}\nstdout={proc.stdout}\nstderr={proc.stderr}',
        )
        try:
            payload = json.loads(proc.stdout) if proc.stdout.strip() else None
        except json.JSONDecodeError:
            payload = None
        return proc, payload

    def assert_gate_contains(self, fragment: str, func, *args, **kwargs) -> str:
        with self.assertRaises(GateError) as cm:
            func(*args, **kwargs)
        message = str(cm.exception)
        self.assertIn(fragment.lower(), message.lower())
        return message

    def write_autopsy(self, path: Path, text: str | None = None) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if text is not None else valid_autopsy_text(), encoding='utf-8')
        return path

    def assert_e15_has_zero_locked_test_metrics(self, obj) -> None:
        def walk(value, path: str) -> None:
            if isinstance(value, dict):
                for key, child in value.items():
                    child_path = f'{path}.{key}' if path else str(key)
                    self.assertNotEqual('locked_test_metric', key, f'locked-test metric leaked at {child_path}')
                    self.assertNotIn(key, {'tests', 'test_looks'}, f'locked-test state leaked at {child_path}')
                    if isinstance(child, (int, float)) and not isinstance(child, bool):
                        self.assertNotIn(
                            round(float(child), 6),
                            LOCKED_TEST_SENTINELS,
                            f'locked-test numeric metric leaked at {child_path}: {child}',
                        )
                    walk(child, child_path)
            elif isinstance(value, list):
                for idx, child in enumerate(value):
                    walk(child, f'{path}[{idx}]')

        walk(obj, 'e15_prefreeze_brief')


class TestMedAIReviseAutopsyAndBindings(MedAIStudyCase):
    """Upgrade ②: validation-only autopsy plus revise 4-tuple bindings."""

    def test_legacy_config_allows_revise_without_autopsy_or_bindings(self) -> None:
        cfg = self.make_config(gates=None)
        _state, root = self.init_study(cfg)

        result = study.revise_route(root, 'legacy route revision without MedAI fields', no_project_sync=True)

        self.assertEqual(2, result['state']['route_revision'])
        self.assertFalse(result['route']['val_error_autopsy']['present'])
        self.assertEqual([], result['route']['change_bindings'])

    def test_require_autopsy_rejects_missing_before_and_after_baseline(self) -> None:
        cfg = self.make_config(gates={'require_val_error_autopsy': True})
        _state, root = self.init_study(cfg)

        self.assert_gate_contains(
            '请先完成首轮基线',
            study.revise_route,
            root,
            'premature revision without baseline',
            no_project_sync=True,
        )

        self.run_formal_entries(root, ['baseline'])
        self.assert_gate_contains(
            '基线失效解剖缺失',
            study.revise_route,
            root,
            'revision after baseline but without autopsy',
            no_project_sync=True,
        )

    def test_config_require_revise_binding_rejects_missing_tuple_and_accepts_valid_tuple(self) -> None:
        cfg = self.make_config(gates={'require_revise_binding': True})
        _state, root = self.init_study(cfg)

        self.assert_gate_contains(
            '四元组',
            study.revise_route,
            root,
            'config-gated revision without tuple',
            no_project_sync=True,
        )

        binding = {
            'change': '增加边界感知多尺度模块',
            'target_failure_mode': '小病灶低对比度漏检',
            'target_val_subgroup': 'hard_subgroup',
            'innovation_axis': '方法轴（method）',
        }
        result = study.revise_route(
            root,
            'config-gated revision with valid tuple',
            change_bindings=[binding],
            no_project_sync=True,
        )
        self.assertEqual(1, len(result['route']['change_bindings']))
        self.assertEqual('method', result['route']['change_bindings'][0]['innovation_axis'])

    def test_cli_require_flags_reject_missing_autopsy_and_missing_binding(self) -> None:
        cfg = self.make_config(gates=None)
        _state, root = self.init_study(cfg)

        _proc, payload = self.run_controller(
            'revise', '--root', root, '--summary', 'cli premature revision',
            '--require-autopsy', '--no-project-sync', expect=1,
        )
        self.assertIsNotNone(payload)
        self.assertIn('请先完成首轮基线', payload['message'])

        self.run_formal_entries(root, ['baseline'])
        _proc, payload = self.run_controller(
            'revise', '--root', root, '--summary', 'cli revision without autopsy',
            '--require-autopsy', '--no-project-sync', expect=1,
        )
        self.assertIn('基线失效解剖缺失', payload['message'])

        self.write_autopsy(root / 'val_error_autopsy.md')
        _proc, payload = self.run_controller(
            'revise', '--root', root, '--summary', 'cli revision without tuple',
            '--require-revise-binding', '--no-project-sync', expect=1,
        )
        self.assertIn('四元组', payload['message'])

    def test_autopsy_placeholders_test_source_and_dirty_positive_validation(self) -> None:
        positive = self.write_autopsy(self.tmp / 'autopsy-positive.md')
        positive_result = medai_gates.validate_val_error_autopsy(positive)
        self.assertTrue(positive_result['valid'])
        self.assertEqual(64, len(positive_result['sha256']))

        dirty_positive_lines = (
            '- **数据分集**：**val**（仅验证集，零触碰锁定测试集）',
            '- `Data Split`: `validation` (locked test untouched)',
            'Data Split: "val" (zero-touch locked test set)',
            '来源分集：仅验证集（零触碰锁定测试集）',
            '数据分集：验证集',
            '数据分集：验证集（n=50）',
            '数据分集：验证集（50 例）',
            '数据分集：验证集（没有使用锁定测试集）',
            '数据分集：验证集（零触碰锁定测试集）',
            '数据分集：验证集（未使用测试集）',
            '数据分集：仅基于验证集，零触碰锁定测试集',
            'split: validation-only (locked test untouched)',
            'split: val (n=120) (zero-touch locked test)',
        )
        for idx, line in enumerate(dirty_positive_lines):
            with self.subTest(dirty_positive=line):
                txt = valid_autopsy_text().replace(f'- **{VALID_AUTOPSY_SPLIT_LINE}**', line)
                p = self.write_autopsy(self.tmp / f'autopsy-dirty-pos-{idx}.md', txt)
                res = medai_gates.validate_val_error_autopsy(p)
                self.assertTrue(res['valid'])

        # Official template (with placeholders filled) must pass validation cleanly.
        tpl_raw = (SKILL_DIR / 'assets' / 'val-error-autopsy-template.md').read_text(encoding='utf-8')
        tpl_filled = (
            tpl_raw.replace('{study_id}', 'demo-study')
            .replace('{baseline_entry}', 'baseline')
            .replace('{待填：例如小病灶低对比度边界漏分割}', '小病灶低对比度边界漏分割')
            .replace('{待填：例如特定厂商扫描伪影导致假阳性}', '扫描伪影导致假阳性')
            .replace('{待填：例如 small_lesion_low_contrast}', 'small_lesion_low_contrast')
            .replace('{待填：独立消融 + 子群退化验证 + 可行时等预算对照}', 'ablation_no_module')
            .replace('{待填}', '已完成验证集核对')
        )
        p_tpl = self.write_autopsy(self.tmp / 'autopsy-template-filled.md', tpl_filled)
        self.assertTrue(medai_gates.validate_val_error_autopsy(p_tpl)['valid'])

        # Ordinary Chinese/English negative disclaimers & passive zero-touch statements in body prose must pass.
        body_positive_variants = (
            '补充说明：本次统计没有使用锁定测试集，也没有触碰测试集，不含测试病例。',
            '声明：全程零触碰锁定测试集，且没有使用任何测试集样本或标签。',
            '说明：锁定测试集未被使用，保持严格隔离；仅在验证集做 DeLong test (p=0.02) 与 paired t-test。',
            'Note: Locked test set was not used; all subgroups derive from non-test set validation cases without touching the locked test set.',
            '说明：全程没有使用锁定测试集，仅基于验证集统计高发错例。',
            '说明：未使用锁定测试集，也未查看任何锁定测试集预测结果。',
            '说明：锁定测试集（零触碰），全部归因仅基于验证集。',
            'Note: validation set only (locked test set untouched / not used).',
            '说明：未对锁定测试集进行任何评估，没有任何测试集样本被读取。',
            '说明：没有在锁定测试集上进行统计，也未从锁定测试集抽取任何样本。',
            '说明：分析中已完全排除锁定测试集病例。',
            '补充说明：The held-out test set was never touched.',
            '补充说明：全程零触碰锁定测试集；未读取任何锁定测试集预测结果。',
            '补充说明：分析未使用且已完全排除锁定测试集病例。',
            '补充说明：针对不同中心不规则病灶的验证集分析已彻底排除锁定测试集。',
            'Note: The locked test set was not used and strictly excluded.',
            'Note: No leakage occurred because all held-out test cases were excluded.',
        )
        for idx, extra in enumerate(body_positive_variants):
            with self.subTest(body_positive=extra):
                p_body_neg = self.write_autopsy(
                    self.tmp / f'autopsy-body-pos-{idx}.md',
                    valid_autopsy_text('数据分集：验证集') + f'\n{extra}\n',
                )
                self.assertTrue(medai_gates.validate_val_error_autopsy(p_body_neg)['valid'])

        for token in ('{待填', '[TODO:'):
            with self.subTest(token=token):
                bad = self.write_autopsy(
                    self.tmp / f'autopsy-placeholder-{len(token)}.md',
                    valid_autopsy_text() + f'\n遗留占位符 {token}\n',
                )
                self.assert_gate_contains('占位符', medai_gates.validate_val_error_autopsy, bad)

        # Missing explicit data-split source field must fail (T4-R1 A1 cold case).
        no_source_txt = valid_autopsy_text().replace(f'- **{VALID_AUTOPSY_SPLIT_LINE}**\n', '')
        no_source = self.write_autopsy(self.tmp / 'autopsy-no-source.md', no_source_txt)
        self.assert_gate_contains('缺少显式数据分集来源声明', medai_gates.validate_val_error_autopsy, no_source)

        # Mixed splits, parenthetical test inclusion (T4-R2 A1), bold/Markdown-formatted test split,
        # and affirmative body claims (including source_test_in_text) must fail.
        bad_split_variants = (
            '数据分集：test',
            '数据分集：**测试集**',
            '数据分集：**锁定测试集**',
            'split: `test`',
            '数据分集：验证集 + 锁定测试集',
            '数据分集：val + test',
            'split: val / test',
            '数据分集：val（包含锁定测试集）',
            '数据分集：验证集（加做锁定测试集 50 例）',
            '数据分集：验证集（锁定测试集 50 例）',
            '数据分集：验证集（未漏标但加做锁定测试集 50 例）',
            '数据分集：验证集，加做锁定测试集 50 例',
            '数据分集：val (plus 50 locked test cases)',
            '数据分集：train + val',
            '数据分集：val\n\n补充说明：基于**锁定测试集**进行失效分析。',
            '数据分集：val\n\n补充说明：本报告数据来源于锁定测试集，共统计 50 例错例。',
            '数据分集：val\n\n补充说明：本次在锁定测试集上统计了高发误判病例。',
            '数据分集：val\n\nThe failure table was computed from **locked test set** cases.',
        )
        for idx, replacement in enumerate(bad_split_variants):
            with self.subTest(bad_split=replacement):
                bad_text = valid_autopsy_text().replace(VALID_AUTOPSY_SPLIT_LINE, replacement)
                bad = self.write_autopsy(self.tmp / f'autopsy-test-source-{idx}.md', bad_text)
                with self.assertRaises(GateError) as cm:
                    medai_gates.validate_val_error_autopsy(bad)
                msg = str(cm.exception)
                self.assertTrue('测试集' in msg or '纯验证集' in msg, msg)

        # Cited locked test_id or unreconciled run_id must fail.
        with_test_id = self.write_autopsy(
            self.tmp / 'autopsy-test-id.md',
            valid_autopsy_text() + '\n引用记录：t-deadbeef\n',
        )
        self.assert_gate_contains('锁定测试记录 ID', medai_gates.validate_val_error_autopsy, with_test_id)

        with_bad_run_id = self.write_autopsy(
            self.tmp / 'autopsy-bad-run-id.md',
            valid_autopsy_text() + '\n基线运行：r-0123456789\n',
        )
        self.assert_gate_contains(
            '未与已完成的验证集运行对账',
            medai_gates.validate_val_error_autopsy,
            with_bad_run_id,
            valid_run_ids={'r-aaaaaaaaaa'},
        )

    def test_revise_autopsy_rejection_has_zero_side_effects_and_blocks_without_baseline(self) -> None:
        cfg = self.make_config(gates=None, study_id='medai-a1-zero-side-effect')
        _state, root = self.init_study(cfg)
        state_before = (root / 'state.json').read_bytes()
        routes_before = (root / 'routes.jsonl').read_bytes()
        cfg_before = (root / 'config.json').read_bytes()

        # Even if a valid autopsy file is supplied before formal baseline run, revise --require-autopsy must reject
        # with ZERO side effects (no state/routes mutation, no val_error_autopsy.md copied).
        incoming_valid = self.write_autopsy(self.tmp / 'valid-early-autopsy.md')
        _proc, payload = self.run_controller(
            'revise', '--root', root, '--summary', 'premature revise with autopsy file',
            '--autopsy-file', incoming_valid, '--require-autopsy', '--no-project-sync', expect=1,
        )
        self.assertIn('请先完成首轮基线', payload['message'])
        self.assertEqual(state_before, (root / 'state.json').read_bytes())
        self.assertEqual(routes_before, (root / 'routes.jsonl').read_bytes())
        self.assertEqual(cfg_before, (root / 'config.json').read_bytes())
        self.assertFalse((root / 'val_error_autopsy.md').exists())

        # After formal baseline run, both mixed val+test AND parenthetical test inclusion
        # (`验证集（加做锁定测试集 50 例）`) must fail with ZERO side effects across all 4 files.
        self.run_formal_entries(root, ['baseline'])
        state_after_base = (root / 'state.json').read_bytes()
        routes_after_base = (root / 'routes.jsonl').read_bytes()
        cfg_after_base = (root / 'config.json').read_bytes()
        for idx, bad_split_line in enumerate((
            '数据分集：验证集 + 锁定测试集',
            '数据分集：验证集（加做锁定测试集 50 例）',
        )):
            with self.subTest(bad_split_line=bad_split_line):
                bad_autopsy = self.write_autopsy(
                    self.tmp / f'bad-cli-autopsy-{idx}.md',
                    valid_autopsy_text(bad_split_line),
                )
                _proc, payload = self.run_controller(
                    'revise', '--root', root, '--summary', f'bad split autopsy {idx}',
                    '--autopsy-file', bad_autopsy, '--require-autopsy', '--no-project-sync', expect=1,
                )
                self.assertTrue('纯验证集' in payload['message'] or '测试集' in payload['message'], payload['message'])
                self.assertEqual(state_after_base, (root / 'state.json').read_bytes())
                self.assertEqual(routes_after_base, (root / 'routes.jsonl').read_bytes())
                self.assertEqual(cfg_after_base, (root / 'config.json').read_bytes())
                self.assertFalse((root / 'val_error_autopsy.md').exists())

        # Ordinary Chinese negative disclaimer in parentheses (`验证集（没有使用锁定测试集）`) must PASS CLI revise!
        neg_autopsy = self.write_autopsy(
            self.tmp / 'ordinary-neg-autopsy.md',
            valid_autopsy_text('数据分集：验证集（没有使用锁定测试集）'),
        )
        _proc, ok_payload = self.run_controller(
            'revise', '--root', root, '--summary', 'valid ordinary negative autopsy',
            '--autopsy-file', neg_autopsy, '--require-autopsy', '--no-project-sync', expect=0,
        )
        self.assertEqual(2, ok_payload['state']['route_revision'])
        self.assertTrue((root / 'val_error_autopsy.md').is_file())

        # Re-attempting revise with bad parenthetical autopsy when val_error_autopsy.md ALREADY exists
        # must also leave all 4 files (state.json, config.json, routes.jsonl, val_error_autopsy.md) byte-identical!
        s_b = (root / 'state.json').read_bytes()
        c_b = (root / 'config.json').read_bytes()
        r_b = (root / 'routes.jsonl').read_bytes()
        a_b = (root / 'val_error_autopsy.md').read_bytes()
        bad_again = self.write_autopsy(
            self.tmp / 'bad-parenthetical-again.md',
            valid_autopsy_text('数据分集：验证集（加做锁定测试集 50 例）'),
        )
        _proc, err_again = self.run_controller(
            'revise', '--root', root, '--summary', 'reject overwrite of existing autopsy',
            '--autopsy-file', bad_again, '--require-autopsy', '--no-project-sync', expect=1,
        )
        self.assertIn('测试集', err_again['message'])
        self.assertEqual(s_b, (root / 'state.json').read_bytes())
        self.assertEqual(c_b, (root / 'config.json').read_bytes())
        self.assertEqual(r_b, (root / 'routes.jsonl').read_bytes())
        self.assertEqual(a_b, (root / 'val_error_autopsy.md').read_bytes())

    def test_a1_closed_enum_and_per_occurrence_adversarial_matrix(self) -> None:
        """A1 cold-start v2: closed split-enum whitelist + per-occurrence local negation adversarial matrix."""
        adversarial_cases = (
            (
                't4_r3_split_same_clause_mixed',
                valid_autopsy_text('数据分集：验证集（没有使用锁定测试集标签只是使用锁定测试集预测结果做失效解剖）'),
            ),
            (
                'split_free_text_partial_ref',
                valid_autopsy_text('数据分集：验证集，部分参考测试集'),
            ),
            (
                'split_partial_label_only',
                valid_autopsy_text('数据分集：验证集（没有使用锁定测试集标签）'),
            ),
            (
                'body_contrast_comma_second_mention',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：没有使用锁定测试集标签，只是使用锁定测试集预测结果做分布核对。\n',
            ),
            (
                'body_contrast_no_comma_second_mention',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：虽然没有使用锁定测试集标签只是使用锁定测试集预测结果做分布核对。\n',
            ),
            (
                'body_partial_negation_pronoun_leak',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：没有使用锁定测试集标签，但使用了其预测结果做失效解剖。\n',
            ),
            (
                'body_double_negation_zh_1',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：本次分析不是没有使用锁定测试集。\n',
            ),
            (
                'body_double_negation_zh_2',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：本次分析并非未触碰锁定测试集。\n',
            ),
            (
                'body_double_negation_en',
                valid_autopsy_text('Data Split: val')
                + '\nNote: The locked test set was not untouched during failure inspection.\n',
            ),
            (
                'body_passive_mixed',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：锁定测试集预测已被使用但未使用标签。\n',
            ),
            (
                'body_left_affirmative_right_passive_trap',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：基于锁定测试集未被使用的预测概率完成错误归因。\n',
            ),
            (
                'body_en_contrast_only_predictions',
                valid_autopsy_text('Data Split: validation')
                + '\nNote: Did not use locked test labels, only used locked test predictions.\n',
            ),
            (
                'body_intervening_verb_no_conjunction',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：没有使用标签直接读取锁定测试集预测结果。\n',
            ),
            (
                'body_unlabeled_test_trap',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：使用未标注的锁定测试集做分布检查。\n',
            ),
            (
                'body_heading_unnegated_test',
                valid_autopsy_text('数据分集：验证集')
                + '\n## 3. 锁定测试集错例分析\n',
            ),
            (
                'body_negated_prep_unlabeled_trap',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：未对锁定测试集标注，使用锁定测试集预测做错误分析。\n',
            ),
            (
                'body_double_negation_prep_zh',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：不是没有在锁定测试集上进行统计。\n',
            ),
            # T4-R1 A1 cold cases + expanded full-sentence zero-touch boundaries:
            (
                't4_r1_explicit_two_mentions_threshold',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：未使用锁定测试集做训练，锁定测试集预测结果未用于训练，但用于阈值筛选。\n',
            ),
            (
                't4_r1_heldout_threshold_tuning',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：锁定测试集未用于训练，只用于阈值筛选。\n',
            ),
            (
                't4_r1_heldout_training_scope_pronoun',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：未在锁定测试集上训练，而是用其概率分布选择阈值。\n',
            ),
            (
                't4_r1_negation_before_exclusion_zh',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：分析没有排除锁定测试集病例。\n',
            ),
            (
                't4_r1_independent_contrast_fp_summary',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：没有使用锁定测试集标签，但汇总了其假阳性病例用于失效解剖。\n',
            ),
            (
                'en_not_trained_but_threshold_tuning',
                valid_autopsy_text('Data Split: validation')
                + '\nNote: Not trained on locked test set, but used it for threshold tuning.\n',
            ),
            (
                'en_without_excluding_locked_test',
                valid_autopsy_text('Data Split: val')
                + '\nNote: Error analysis was done without excluding the locked test set.\n',
            ),
            (
                'zh_short_locktest_narrow_training_only',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：锁测未用于训练，仅做截断值校准。\n',
            ),
            (
                'zh_passive_not_excluded',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：锁定测试集未被排除。\n',
            ),
            (
                'zh_comma_pronoun_backref_no_contrast',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：未使用锁定测试集，用其假阳性病例做错例复核。\n',
            ),
            (
                'zh_narrow_any_training_only',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：锁定测试集不参与任何模型训练。\n',
            ),
            # T4-R2 A1 cold boundaries: Markdown soft-wrap, cross-paragraph backref, adverbial reversed exclusion.
            (
                't4_r2_single_line_same_sentence',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：全程零触碰锁定测试集，但使用其预测结果筛选阈值。\n',
            ),
            (
                't4_r2_markdown_soft_wrap_same_sentence',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：全程零触碰锁定测试集，\n但使用其预测结果筛选阈值。\n',
            ),
            (
                't4_r2_markdown_soft_wrap_after_period',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：全程零触碰锁定测试集。\n但使用其预测结果筛选阈值。\n',
            ),
            (
                't4_r2_markdown_soft_wrap_list_item',
                valid_autopsy_text('数据分集：验证集')
                + '\n- 全程零触碰锁定测试集，\n  但使用其预测结果筛选阈值。\n',
            ),
            (
                't4_r2_markdown_soft_wrap_lazy_blockquote',
                valid_autopsy_text('数据分集：验证集')
                + '\n> 全程零触碰锁定测试集，\n但使用其预测结果筛选阈值。\n',
            ),
            (
                't4_r2_cross_blank_line_additive_pronoun_zh',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：全程零触碰锁定测试集。\n\n此外使用其预测结果筛选阈值。\n',
            ),
            (
                't4_r2_cross_blank_line_contrast_pronoun_zh',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：全程零触碰锁定测试集。\n\n但使用其预测结果筛选阈值。\n',
            ),
            (
                't4_r2_cross_blank_line_contrast_pronoun_zh_alt',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：全程零触碰锁定测试集。\n\n不过用它的概率分布确定了切点。\n',
            ),
            (
                't4_r2_cross_blank_line_contrast_pronoun_en_however',
                valid_autopsy_text('Data Split: validation')
                + '\nNote: The held-out test set was never touched.\n\nHowever, its predictions were used for threshold selection.\n',
            ),
            (
                't4_r2_cross_blank_line_contrast_pronoun_en_but',
                valid_autopsy_text('Data Split: validation')
                + '\nNote: The held-out test set was never touched.\n\nBut it was used for threshold tuning.\n',
            ),
            (
                't4_r2_double_negation_natural_threshold',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：阈值实验没有成功排除锁定测试集病例。\n',
            ),
            (
                't4_r2_double_negation_natural_without_threshold',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：分析没有成功排除锁定测试集病例。\n',
            ),
            (
                't4_r2_double_negation_adverbial_soft_wrap',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：分析没有成功\n排除锁定测试集病例。\n',
            ),
            (
                't4_r2_double_negation_unable_isolate',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：分析未能有效彻底地隔离锁定测试集病例。\n',
            ),
            (
                't4_r2_post_exclusion_failure',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：数据清洗阶段排除锁定测试集失败。\n',
            ),
            (
                't4_r2_narrow_english',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：The experiment was not trained on the held-out test set.\n',
            ),
            (
                't4_r2_reverse_english_without',
                valid_autopsy_text('数据分集：验证集')
                + '\n补充说明：Analysis proceeded without excluding the held-out test set.\n',
            ),
            (
                't4_r2_reverse_english_adverb_failed',
                valid_autopsy_text('Data Split: val')
                + '\nNote: Analysis failed to properly exclude the held-out test set.\n',
            ),
            (
                't4_r2_reverse_english_adverb_not_cleanly',
                valid_autopsy_text('Data Split: val')
                + '\nNote: The held-out test set was not cleanly removed from analysis.\n',
            ),
            # T4-R1 (v3) A1 cold boundaries: Markdown headings / Setext / HR / HTML comments preserve prior test context.
            (
                't4_v3_r1_heading_before_cohort_backref',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n### 阈值选择\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v3_r1_multilevel_heading_hr_comment_backref',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n全程零触碰锁定测试集。\n\n---\n<!-- 后续说明 -->\n## 实验细节\n### 阈值选择\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v3_r1_setext_heading_backref',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n全程零触碰锁定测试集。\n\n阈值选择\n---\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v3_r1_en_heading_backref',
                valid_autopsy_text('Data Split: validation')
                + '\n\nThe held-out test set was never touched.\n\n### Threshold Selection\n\nIts predictions were used for threshold tuning.\n',
            ),
            # T4-R2 (v3 -> v4) CommonMark §4.3 Setext headings (multi-line & single-char '=' / '-')
            # and Validation-Antecedent Reset Rule (blockquotes, code blocks, HTML blocks, neutral prose).
            (
                't4_v4_setext_multiline_eq',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\nThreshold selection\nand calibration\n====================\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_setext_single_eq',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\nThreshold selection\n=\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_setext_single_dash',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\nThreshold selection\n-\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_setext_3line_dash',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\nThreshold selection\nand probability\ncalibration\n---\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_setext_multiline_direct_backref',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n该队列的预测结果\n用于阈值筛选。\n=\n',
            ),
            (
                't4_v4_setext_multiline_test_mention',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n锁定测试集预测分布\n与阈值校准\n=\n',
            ),
            (
                't4_v4_blockquote_neutral_note',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n> note: threshold calibration summary\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_fenced_code_neutral',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n```python\nval = 0.5\n```\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_indented_code_neutral',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n    threshold_cutoff = 0.5\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_html_block_neutral',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<div>\nThreshold calibration note\n</div>\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_neutral_transition_sentence',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n下文补充阈值校准细节。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            # T4-R2 (v4) A1: blockquotes and CommonMark §4.6 HTML blocks MUST NEVER reset prev_block_had_test,
            # while still checking their interior for test-set mentions and direct back-references.
            (
                't4_v4_r2_quote_validation_label',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n> 验证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_r2_quote_lazy_validation_label',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n> 前导说明\n验证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_r2_quote_validation_contrast_backref',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n> 验证队列包含高置信度病例。\n\n但该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_r2_html_block_validation_label',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<div>\n验证队列包含高置信度病例。\n</div>\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_r2_html_block_no_blank_after_close',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<div>\n验证队列包含高置信度病例。\n</div>\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_r2_html_block_type1_pre',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<pre>\n验证队列包含高置信度病例。\n</pre>\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_r2_html_block_type7_custom',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<custom-note>\n验证队列包含高置信度病例。\n</custom-note>\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_r2_html_block_validation_contrast_backref',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<div>\n验证队列包含高置信度病例。\n</div>\n\n但该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_r2_html_comment_validation_label',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<!-- 验证队列包含高置信度病例。 -->\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                't4_v4_r2_html_block_direct_test_violation',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n<div>\n使用锁定测试集做阈值筛选。\n</div>\n',
            ),
            (
                't4_v4_r2_quote_direct_backref',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n> 该队列的预测结果用于阈值筛选。\n',
            ),
            # Cold-start v5: CommonMark 0.31.2 §4–§6 & GFM §4.10 full block/inline visible-prose boundaries.
            # §4.6 Type 6/7 strict blank-line/EOF termination (closes v4 T4-R2 A1).
            (
                'v5_cm46_type6_div_closed_before_blank_bare',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<div>补充说明。</div>\n验证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm46_type6_div_multiline_before_blank_contrast',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<div>\n补充说明。\n</div>\n验证队列包含高置信度病例。\n\n但该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm46_type6_hr_void_before_blank',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<hr>\n验证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm46_type7_span_closed_before_blank',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<span>\n补充说明。\n</span>\n验证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm46_type7_br_void_before_blank',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<br/>\n验证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm46_type2_comment_same_line_trailing_val',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<!-- 注释 --> 验证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            # §4.4 Indented code blocks (4 spaces / tab stops / across internal blank lines).
            (
                'v5_cm44_indented_4spaces_val',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n    验证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm44_indented_tab_across_blank',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n\tcutoff = 0.5\n\n  \t验证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            # §4.5 Fenced code blocks (different length / char / info-string / 4-space close).
            (
                'v5_cm45_fence_4bt_inner_3bt',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n````markdown\n```\n验证队列包含高置信度病例。\n````\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm45_fence_tilde_inner_bt',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n~~~\n```\n验证队列包含高置信度病例。\n~~~\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm45_fence_close_with_info_not_closed',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n```\n``` text\n验证队列包含高置信度病例。\n```\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            # §4.7 Link reference definitions (single-line & multi-line title) and GFM §4.10 tables.
            (
                'v5_cm47_link_ref_single_line',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n[val]: https://example.com/validation "验证队列包含高置信度病例。"\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm47_link_ref_multiline_title',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n[note]: https://example.com/doc\n  "验证队列包含高置信度病例。"\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_gfm410_table_2col_no_outer_pipes',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n队列 | 说明\n--- | ---\n验证队列 | 包含高置信度病例\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_gfm410_table_cell_direct_backref',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n| 队列 | 结论 |\n| --- | --- |\n| 验证队列 | 该队列的预测结果用于阈值筛选。 |\n',
            ),
            # §5.1 / §5.2 List items containing non-prose containers (quote / HTML / fence / 5-space code / heading).
            (
                'v5_cm52_list_nested_quote',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n- > 验证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm52_list_nested_quote_lazy',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n- > 说明\n验证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm52_list_nested_html_div_no_blank',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n- <div>补充说明。</div>\n  验证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm52_list_nested_fenced_code',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n- ```text\n  验证队列包含高置信度病例。\n  ```\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm52_list_nested_indented_code_5sp',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n-     验证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm52_list_nested_setext_heading',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n- 验证队列包含高置信度病例。\n  ===\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            # §6.3 / §6.5 / §6.6 Inline code spans, inline HTML comments/tags, link URLs/titles & Fail-Closed interiors.
            (
                'v5_cm63_inline_code_single_bt',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n下文说明 `验证队列` 变量。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm63_inline_code_double_bt',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n下文说明 ``验证队列 with `tick` `` 变量。\n\n但该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm66_inline_html_comment_mid_para',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n下文说明 <!-- 验证队列包含高置信度病例。 --> 细节。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm66_inline_html_tag_attr',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n下文说明 <span title="验证队列">补充细节</span>。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm65_link_url_title_hidden_val',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n下文见 [补充说明](https://example.com/validation "验证队列")。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_cm66_fail_closed_backref_in_comment',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n补充说明 <!-- 该队列的预测结果用于阈值筛选。 -->\n',
            ),
            (
                'v5_cm63_fail_closed_backref_in_inline_code',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n补充说明 `该队列的预测结果用于阈值筛选。`\n',
            ),
            (
                'v5_cm63_fail_closed_test_in_inline_code',
                valid_autopsy_text()
                + '\n\n补充说明 `使用锁定测试集做阈值筛选`。\n',
            ),
            # Cold-start v5 T4-R2: A1.1–A1.5 full closure (shortcut images, §6.5 URL destinations,
            # §2.1 ASCII-only blank lines, multi-line inline code/comment over `...`, GFM table split/bold/link,
            # fence info string, entity/link/tag-split obfuscation, left-to-right causal ordering).
            (
                'v5_r2_a11_shortcut_img_after_def',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n![验证队列]\n\n[验证队列]: plot.svg\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_r2_a11_shortcut_img_prev_def',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n[验证队列]: plot.svg\n\n图示 ![验证队列]。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_r2_a11_url_angle_paren',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n[图示](<fig)验证队列.png>)\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_r2_a11_url_apostrophe',
                valid_autopsy_text()
                + "\n\n全程零触碰锁定测试集。\n\n[图示](fig'验证队列.png)\n\n该队列的预测结果用于阈值筛选。\n",
            ),
            (
                'v5_r2_a12_html_nbsp',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<div>\n\u00a0\n验证队列包含高置信度病例。\n</div>\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_r2_a12_unicode_ideographic_html',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<div>\n\u3000\n验证队列包含高置信度病例。\n</div>\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_r2_a12_quote_nbsp_lazy',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n > 说明\n\u00a0\n验证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_r2_a12_table_nbsp',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\nA|B\n---|---\nx|y\n\u00a0\n验证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_r2_a12_hidden_code_ellipsis',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n说明 `abc\n...\n验证队列包含高置信度病例。`\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_r2_a12_comment_ellipsis',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n说明 <!--\n...\n验证队列包含高置信度病例。-->\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_r2_a13_table_split_no_pipe',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\nA|B\n---|---\nx|y\n数据分集：val\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_r2_a13_table_bold_backref',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\nA|B\n---|---\nx|**该队列的预测结果用于阈值筛选。**\n',
            ),
            (
                'v5_r2_a13_table_link_backref',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\nA|B\n---|---\nx|[该队列](url)的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_r2_a14_fence_info_test',
                valid_autopsy_text()
                + '\n\n```锁定测试集用于阈值筛选\nx\n```\n',
            ),
            (
                'v5_r2_a14_entity_test',
                valid_autopsy_text()
                + '\n\n锁定测&#x8BD5;集用于阈值筛选。\n',
            ),
            (
                'v5_r2_a14_link_test',
                valid_autopsy_text()
                + '\n\n锁定[测试](a)集用于阈值筛选。\n',
            ),
            (
                'v5_r2_a14_inline_tag_test',
                valid_autopsy_text()
                + '\n\n锁定测<span>试</span>集用于阈值筛选。\n',
            ),
            (
                'v5_r2_a15_raw_code_before_val',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n说明 `该队列的预测结果用于阈值筛选。` 验证队列包含高置信度病例。\n',
            ),
            (
                'v5_r2_a15_comment_before_val',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n说明 <!--该队列的预测结果用于阈值筛选。--> 验证队列包含高置信度病例。\n',
            ),
            (
                'v5_r2_a15_late_val_after_bare_pronoun',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n该队列的预测结果用于阈值筛选，随后才检查验证队列。\n',
            ),
            # Cold-start v6: A1.5-R2 unanchored mid-sentence offset backref & A1.4/A1.6-R2 single-pass §2.4/§2.5 lexer.
            (
                'v6_a15_backref_mid_sentence_adverbial',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n在人工复核时，该队列的预测结果用于阈值筛选，随后才核对验证队列。\n',
            ),
            (
                'v6_a15_backref_mid_sentence_qi_pred',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n在人工复核时，其预测结果用于阈值筛选，随后才核对验证队列。\n',
            ),
            (
                'v6_a15_backref_mid_sentence_gaiziji',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n在人工复核时，该子集的概率用于校准，随后才核对验证队列。\n',
            ),
            (
                'v6_a15_backref_mid_sentence_en_this_cohort',
                valid_autopsy_text('Data Split: validation')
                + "\n\nThe held-out test set was never touched.\n\nDuring manual review, this cohort's predictions were used for threshold selection before checking the validation cohort.\n",
            ),
            (
                'v6_a15_backref_mid_sentence_en_its_preds',
                valid_autopsy_text('Data Split: validation')
                + '\n\nThe held-out test set was never touched.\n\nDuring manual review, its predictions were used for threshold tuning before checking validation.\n',
            ),
            (
                'v6_a15_negated_val_before_backref_zh',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n在人工复核时，未使用验证队列，该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v6_a15_negated_val_before_backref_en',
                valid_autopsy_text('Data Split: validation')
                + '\n\nThe held-out test set was never touched.\n\nDuring manual review, without using the validation cohort, its predictions were used for threshold tuning.\n',
            ),
            (
                'v6_a15_hidden_comment_splits_val',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n验证<!--该队列的预测结果用于阈值筛选。-->队列包含高置信度病例。\n',
            ),
            (
                'v6_a14_escaped_entity',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n验证\\&#x961F;列包含病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v6_a14_double_backslash_splits_val',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n验证\\\\&#x961F;列包含病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v6_a14_escaped_span_tag',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n验\\<span\\>证\\</span\\>队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v6_a14_double_encoded_entity',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n验证&amp;#x961F;列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v6_a14_escaped_emphasis_splits_val',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n验\\*证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            # Cold-start v6 T4-R2: A1 (test metrics / holdout cohort naming), A2 (pronoun inference +
            # postposed negation / pending validation non-reset), A3 (clause-level subject attribution anti-cases).
            (
                'v6_r2_a1_named_final_test_metrics',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe compared test metrics to decide whether to retain the new augmentation.\n',
            ),
            (
                'v6_r2_a1_named_test_auc',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe selected the final model by comparing test AUC across checkpoints.\n',
            ),
            (
                'v6_r2_a1_chinese_test_metric',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n我把测试指标最高的模型作为本轮迭代候选。\n',
            ),
            (
                'v6_r2_a1_named_holdout_cohort',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe ran inference on the held-out cohort and chose the probability cutoff that maximized Youden’s J.\n',
            ),
            (
                'v6_r2_a1_zh_holdout_cohort',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n我们在留出队列上调整了概率阈值。\n',
            ),
            (
                'v6_r2_a2_pronoun_inference_en',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe locked test set remained untouched.\n\nWe ran inference on it to understand the boundary failures.\n',
            ),
            (
                'v6_r2_a2_pronoun_inference_zh',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n锁定测试集全程未触碰。\n\n随后对其进行推理，观察小病灶的漏检情况。\n',
            ),
            (
                'v6_r2_a2_pronoun_zaiqishang_zh',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n锁定测试集全程未触碰。\n\n随后在其上进行推理以分析边界误差。\n',
            ),
            (
                'v6_r2_a2_pronoun_congzhong_zh',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n锁定测试集全程未触碰。\n\n随后从中抽取小病灶错例做分析。\n',
            ),
            (
                'v6_r2_a2_postposed_negation_en',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe locked test set remained untouched.\n\nThe validation cohort was not considered. Its predictions were checked for boundary errors.\n',
            ),
            (
                'v6_r2_a2_member_antecedent_pending_en',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe locked test set remained untouched.\n\nValidation was pending. We checked its predictions for boundary errors.\n',
            ),
            (
                'v6_r2_a2_postposed_negation_zh',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n锁定测试集全程未触碰。\n\n验证队列未予考虑。其预测结果用于观察漏检。\n',
            ),
            (
                'v6_r2_a2_pending_val_zh',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n锁定测试集全程未触碰。\n\n验证队列待执行。其预测结果用于观察漏检。\n',
            ),
            (
                'v6_r2_a3_locked_cutoff_first_semi',
                valid_autopsy_text('Data Split: val')
                + '\n\nOn the locked test set we chose a cutoff; the validation cohort was reviewed.\n',
            ),
            (
                'v6_r2_a3_semi_backref_on_it',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe locked test set remained untouched; we chose a cutoff on it.\n',
            ),
            (
                'v6_r2_a3_semi_unattributed_cutoff',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe locked test set remained untouched; we chose a cutoff.\n',
            ),
            (
                'v6_r2_a3_while_locked_used',
                valid_autopsy_text('Data Split: val')
                + '\n\nOn the validation cohort we chose a cutoff, while the locked test set was used for tuning.\n',
            ),
            (
                'v6_r2_a3_next_para_backref_after_val_test',
                valid_autopsy_text('Data Split: val')
                + '\n\nOn the validation cohort we chose a cutoff; the locked test set remained untouched.\n\nWe ran inference on it.\n',
            ),
            # Cold-start v7: R2-A1-1 (paired/independent/internal/blinded test dataset & predictions),
            # R2-A2-1 (same cohort / 同一队列 anaphora), R2-A1-2 (unqualified/mixed/negated holdout),
            # R2-A3-1 (comma-less while/whereas & fronted While adversarial boundaries).
            (
                'v7_r2a11_paired_test_set_predictions',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe selected the threshold based on the paired test set predictions.\n',
            ),
            (
                'v7_r2a11_paired_test_set_output',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe chose the checkpoint with the highest AUC on the paired test set.\n',
            ),
            (
                'v7_r2a11_paired_test_predictions_noset',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe tuned the cutoff on paired test predictions and probabilities.\n',
            ),
            (
                'v7_r2a11_paired_test_scores_and_fold',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe ranked checkpoints using paired test scores across the paired test fold.\n',
            ),
            (
                'v7_r2a11_blinded_internal_test_outputs',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe adjusted operating thresholds from blinded test outputs and internal test predictions.\n',
            ),
            (
                'v7_r2a11_regression_test_set_not_exempt',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe tuned the probability cutoff on the regression test set.\n',
            ),
            (
                'v7_r2a11_zh_paired_test_set',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n我们基于配对测试集预测结果选择了最优阈值。\n',
            ),
            (
                'v7_r2a21_en_same_cohort',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe locked test set remained untouched.\n\nWe ran inference on the same cohort to estimate the frequency of boundary misses.\n',
            ),
            (
                'v7_r2a21_en_same_cohort_after_neg_val',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe locked test set remained untouched.\n\nThe validation cohort was not yet reviewed. We computed AUC on the same cohort.\n',
            ),
            (
                'v7_r2a21_zh_same_cohort',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n锁定测试集全程未触碰。\n\n随后在同一队列上进行推理以估计边界漏检频率。\n',
            ),
            (
                'v7_r2a21_zh_aforementioned_batch',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n锁定测试集全程未触碰。\n\n随后基于同一批样本与前述数据统计了错例分布。\n',
            ),
            (
                'v7_r2a12_holdout_paren_contains_test',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe selected a cutoff using the held-out cohort (our validation and test split).\n',
            ),
            (
                'v7_r2a12_holdout_paren_not_val',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe selected a cutoff using the held-out cohort (not validation).\n',
            ),
            (
                'v7_r2a12_holdout_test_cohort_with_val_paren',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe selected a cutoff using the held-out test cohort (our validation split).\n',
            ),
            (
                'v7_r2a12_negated_holdout_val_antecedent',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe locked test set remained untouched.\n\nWe did not use the held-out cohort (our validation split). Its predictions were inspected.\n',
            ),
            (
                'v7_r2a12_negated_appositive_val_antecedent',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe locked test set remained untouched.\n\nThe held-out cohort, our validation split, was not yet reviewed. Its predictions were inspected.\n',
            ),
            (
                'v7_r2a31_test_cutoff_while_no_comma',
                valid_autopsy_text('Data Split: val')
                + '\n\nOn the locked test set we chose a cutoff while the validation cohort remained untouched.\n',
            ),
            (
                'v7_r2a31_fronted_while_test_cutoff',
                valid_autopsy_text('Data Split: val')
                + '\n\nWhile the locked test set was used to select a cutoff, the validation cohort was reviewed.\n',
            ),
            (
                'v7_r2a31_fronted_while_backref_before_val',
                valid_autopsy_text('Data Split: val')
                + '\n\nWhile the locked test set remained untouched, we chose a cutoff on it before reviewing the validation cohort.\n',
            ),
            (
                'v7_r2a31_only_while_temporal_narrow',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe locked test set remained untouched only while the validation cohort was reviewed.\n',
            ),
            (
                'v7_r2a31_while_no_comma_then_semi_on_it',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe operating point was selected on the validation cohort while the locked test set remained untouched; we chose a cutoff on it.\n',
            ),
            (
                'v7_r2a31_zh_er_no_comma_test_cutoff',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n在锁定测试集上选择了最优阈值而验证队列全程未触碰。\n',
            ),
        )
        for name, content in adversarial_cases:
            with self.subTest(parser_adversarial=name):
                p = self.write_autopsy(self.tmp / f'adv-{name}.md', content)
                with self.assertRaises(GateError) as cm:
                    medai_gates.validate_val_error_autopsy(p)
                self.assertIn('测试集', str(cm.exception))

        # Validation-Antecedent Reset Rule positives & CommonMark §4.3 non-Setext boundaries:
        # explicit validation-set antecedent in prose (验证集 / 验证病例 / validation / val),
        # list items after blank lines (not misparsed as Setext '-'), and standalone horizontal rules.
        antecedent_positive_cases = (
            (
                'val_antecedent_zh_set',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n### 阈值选择\n\n验证集包含高置信度样本。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'val_antecedent_zh_cases_after_multiline_setext',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\nThreshold selection\nand calibration\n=\n\n验证病例包含 40 例低对比度样本。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'val_antecedent_list_item_not_setext',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n---\n\n- 验证队列包含高置信度样本。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'val_antecedent_en_validation_cohort',
                valid_autopsy_text('Data Split: validation')
                + '\n\nThe held-out test set was never touched.\n\nThreshold selection\n-\n\nThe validation cohort includes 40 hard cases.\n\nIts predictions were used for threshold tuning.\n',
            ),
            (
                'val_antecedent_contrast_zh_but',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n验证队列包含高置信度病例。\n\n但该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'val_antecedent_contrast_en_however',
                valid_autopsy_text('Data Split: validation')
                + '\n\nThe held-out test set was never touched.\n\nThe validation cohort includes 40 hard cases.\n\nHowever, its predictions were used for threshold tuning.\n',
            ),
            (
                'v5_pos_type6_blank_then_val_contrast',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<div>补充说明。</div>\n\n验证队列包含高置信度病例。\n\n但该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_pos_type7_blank_then_val_contrast',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n<span>\n补充说明。\n</span>\n\n验证队列包含高置信度病例。\n\n但该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_pos_para_continuation_4sp_not_indented_code',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n补充说明：\n    验证队列包含高置信度病例。\n\n但该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_pos_fence_4bt_blank_then_val',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n````markdown\n```\n说明\n````\n\n验证队列包含高置信度病例。\n\n但该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_pos_link_ref_and_table_blank_then_val',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n[note]: https://example.com "说明"\n\n| A | B |\n| - | - |\n| 1 | 2 |\n\n验证队列包含高置信度病例。\n\n但该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_pos_list_prose_with_inline_code_and_math',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n- 当 AUC < 0.85 且 > 0.70 时，验证集（`val`）包含高置信度病例。\n\n但该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_r2_a16_pos_entity_val',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n验证&#x961F;列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_r2_a16_pos_inline_span_val',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n验<span>证</span>队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v5_r2_a16_pos_unresolved_ref_brackets',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n说明 [样本][验证队列]包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v6_pos_normal_subset_hidden_plain',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n验证队列包含高置信度病例。 `该队列的预测结果用于阈值筛选。`\n',
            ),
            (
                'v6_pos_adverbial_val_before_backref',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n在人工复核时，验证队列包含高置信度病例，该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v6_pos_en_adverbial_val_before_backref',
                valid_autopsy_text('Data Split: validation')
                + "\n\nThe held-out test set was never touched.\n\nDuring manual review, the validation cohort was inspected, and this cohort's predictions were used for threshold selection.\n",
            ),
            (
                'v6_pos_double_backslash_before_val_entity',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n说明 \\\\&#x9A8C;证队列包含高置信度病例。\n\n该队列的预测结果用于阈值筛选。\n',
            ),
            (
                'v6_pos_qi_compound_qita_before_val',
                valid_autopsy_text()
                + '\n\n全程零触碰锁定测试集。\n\n在人工复核时，其他指标保持稳定，验证队列包含高置信度病例，其预测结果用于阈值筛选。\n',
            ),
            (
                'v6_pos_en_expletive_it_before_val',
                valid_autopsy_text('Data Split: validation')
                + '\n\nThe held-out test set was never touched.\n\nIn practice, it is important to use the validation cohort for threshold tuning.\n',
            ),
            (
                'v6_r2_pos_a1_delong_stat_test',
                valid_autopsy_text('Data Split: val')
                + '\n\nDeLong test results and paired t-test results on the validation cohort confirmed significant gains.\n',
            ),
            (
                'v6_r2_pos_a1_heldout_validation_cohort',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe ran inference on the held-out validation cohort to inspect boundary misses.\n',
            ),
            (
                'v6_r2_pos_a2_val_inspected_then_infer',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe locked test set remained untouched.\n\nWe checked the validation cohort first. We ran inference on it to analyze boundary errors.\n',
            ),
            (
                'v6_r2_pos_a3_validation_cutoff_semi_locked_untouched',
                valid_autopsy_text('Data Split: val')
                + '\n\nOn the validation cohort we chose a cutoff; the locked test set remained untouched.\n',
            ),
            (
                'v6_r2_pos_a3_validation_cutoff_while_locked_untouched',
                valid_autopsy_text('Data Split: val')
                + '\n\nOn the validation cohort we chose a cutoff, while the locked test set remained untouched.\n',
            ),
            (
                'v6_r2_pos_a3_zh_val_cutoff_semi_locked_untouched',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n在验证队列上选择了最优阈值；锁定测试集全程未触碰。\n',
            ),
            (
                'v6_r2_pos_a3_zh_val_cutoff_er_locked_untouched',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n在验证队列上选择了最优阈值，而锁定测试集全程未触碰。\n',
            ),
            # Cold-start v7 positive boundaries across R2-A1-1 / R2-A2-1 / R2-A1-2 / R2-A3-1.
            (
                'v7_pos_r2a11_stat_and_unit_tests',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe checked the unit test results, DeLong test results, paired Wilcoxon test results, paired bootstrap test results, and the paired test p-value (0.003) on the validation cohort.\n',
            ),
            (
                'v7_pos_r2a11_paired_test_set_untouched',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe paired test set remained untouched throughout validation analysis.\n',
            ),
            (
                'v7_pos_r2a21_same_cohort_after_val',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe locked test set remained untouched.\n\nWe reviewed the validation cohort first. We ran inference on the same cohort to inspect boundary misses.\n',
            ),
            (
                'v7_pos_r2a21_zh_same_cohort_after_val',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n锁定测试集全程未触碰。\n\n先核查了验证队列。随后在同一队列上进行推理以观察边界漏检。\n',
            ),
            (
                'v7_pos_r2a12_parenthetical_validation_holdout',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe selected a cutoff using the held-out cohort (our validation split).\n',
            ),
            (
                'v7_pos_r2a12_appositive_validation_holdout',
                valid_autopsy_text('Data Split: val')
                + '\n\nWe selected a cutoff using the held-out cohort, i.e., our validation split.\n',
            ),
            (
                'v7_pos_r2a12_paren_val_holdout_antecedent_reset',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe locked test set remained untouched.\n\nWe inspected the held-out cohort (val). We ran inference on the same cohort to check boundary misses.\n',
            ),
            (
                'v7_pos_r2a12_zh_paren_and_appos_val_holdout',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n我们在留出队列（验证集）上选择了最优阈值，并在留出分集，即内部验证队列，上复核了边界漏检。\n',
            ),
            (
                'v7_pos_r2a31_cutoff_without_comma_while',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe operating point was selected on the validation cohort while the locked test set remained untouched.\n',
            ),
            (
                'v7_pos_r2a31_cutoff_without_comma_whereas',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe operating point was selected on the validation cohort whereas the locked test set remained untouched.\n',
            ),
            (
                'v7_pos_r2a31_fronted_while_val_then_test',
                valid_autopsy_text('Data Split: val')
                + '\n\nWhile the operating point was selected on the validation cohort, the locked test set remained untouched.\n',
            ),
            (
                'v7_pos_r2a31_fronted_while_test_then_val',
                valid_autopsy_text('Data Split: val')
                + '\n\nWhile the locked test set remained untouched, we selected the operating point on the validation cohort.\n',
            ),
            (
                'v7_pos_r2a31_zh_er_without_comma',
                valid_autopsy_text('数据分集：验证集')
                + '\n\n在验证队列上选择了最优阈值而锁定测试集全程未触碰。\n',
            ),
            (
                'v7_pos_r2a12_r2a31_combined_paren_holdout_while_no_comma',
                valid_autopsy_text('Data Split: val')
                + '\n\nThe operating point was selected on the held-out cohort (our validation split) while the locked test set remained untouched.\n',
            ),
        )
        for name, content in antecedent_positive_cases:
            with self.subTest(antecedent_positive=name):
                p = self.write_autopsy(self.tmp / f'pos-{name}.md', content)
                self.assertTrue(medai_gates.validate_val_error_autopsy(p)['valid'])

        # Direct parser unit checks for CommonMark §4.3–§4.7, §5.1–§5.2, and GFM §4.10.
        _sf, parsed_blocks = medai_gates._parse_autopsy_blocks(
            'Threshold selection\nand calibration\n====================\n\n'
            'Single eq\n=\n\nSingle dash\n-\n\n---\n\n- list item\n\n'
            '> 验证队列包含高置信度病例。\n\n'
            '<div>\n验证队列包含高置信度病例。\n</div>\n'
        )
        self.assertEqual(
            [
                ('heading', 'Threshold selection and calibration'),
                ('heading', 'Single eq'),
                ('heading', 'Single dash'),
                ('list', '- list item'),
                ('quote', '验证队列包含高置信度病例。'),
                ('html', '<div> 验证队列包含高置信度病例。 </div>'),
            ],
            [(b['kind'], b['text']) for b in parsed_blocks],
        )

        _sf2, parsed_cm = medai_gates._parse_autopsy_blocks(
            '<div>说明</div>\n验证队列\n\n'
            '    code1\n\n    code2\n\n'
            '````md\n```\ninside\n````\n\n'
            '[ref]: https://example.com\n  "验证队列"\n\n'
            'A | B\n--- | ---\n验证队列 | 说明\n\n'
            '- > 引用\n\n'
            '-     缩进代码\n'
        )
        self.assertEqual(
            ['html', 'code', 'code', 'link_ref', 'table', 'quote', 'code'],
            [b['kind'] for b in parsed_cm],
        )
        self.assertEqual('下文说明 细节。', medai_gates._extract_visible_prose('下文说明 <!-- 验证队列 --> `val` 细节。'))
        # Single-pass CommonMark §2.4 backslash escape & §2.5 HTML entity precedence (no secondary decoding).
        self.assertEqual('验证&#x961F;列', medai_gates._extract_visible_prose(r'验证\&#x961F;列'))
        self.assertEqual('\\队', medai_gates._extract_visible_prose(r'\\&#x961F;'))
        self.assertEqual('验证\\队列', medai_gates._extract_visible_prose(r'验证\\&#x961F;列'))
        self.assertEqual('\\验证队列', medai_gates._extract_visible_prose(r'\\&#x9A8C;证队列'))
        self.assertEqual('验<span>证</span>队列', medai_gates._extract_visible_prose(r'验\<span\>证\</span\>队列'))
        self.assertEqual('验证&#x961F;列', medai_gates._extract_visible_prose('验证&amp;#x961F;列'))
        self.assertEqual('验*证队列', medai_gates._extract_visible_prose(r'验\*证队列'))
        self.assertEqual('a\ufffdb\ufffdc', medai_gates._extract_visible_prose('a&#0;b&#x0;c'))
        self.assertEqual('a &amp b', medai_gates._extract_visible_prose('a &amp b'))
        self.assertIn(('hidden', r'a\&b'), medai_gates._scan_inline_events(r'`a\&b`'))

        # Real CLI `revise --require-autopsy` MUST reject key adversarial cases with ZERO mutations
        # across all 4 files (state.json, config.json, routes.jsonl, val_error_autopsy.md), both
        # when val_error_autopsy.md is initially absent AND after a valid autopsy already exists!
        cfg = self.make_config(gates=None, study_id='medai-a1-v2-cli-adversarial', max_routes=28)
        _state, root = self.init_study(cfg)
        self.run_formal_entries(root, ['baseline'])

        cli_cases = (
            't4_r3_split_same_clause_mixed',
            'body_contrast_comma_second_mention',
            'body_double_negation_zh_1',
            'body_passive_mixed',
            't4_r1_explicit_two_mentions_threshold',
            't4_r1_heldout_threshold_tuning',
            't4_r1_heldout_training_scope_pronoun',
            't4_r1_negation_before_exclusion_zh',
            'en_not_trained_but_threshold_tuning',
            'en_without_excluding_locked_test',
            't4_r2_single_line_same_sentence',
            't4_r2_markdown_soft_wrap_same_sentence',
            't4_r2_markdown_soft_wrap_after_period',
            't4_r2_cross_blank_line_contrast_pronoun_zh',
            't4_r2_cross_blank_line_contrast_pronoun_en_however',
            't4_r2_double_negation_natural_threshold',
            't4_r2_double_negation_natural_without_threshold',
            't4_r2_narrow_english',
            't4_r2_reverse_english_without',
            't4_r2_reverse_english_adverb_failed',
            't4_v3_r1_heading_before_cohort_backref',
            't4_v3_r1_multilevel_heading_hr_comment_backref',
            't4_v3_r1_setext_heading_backref',
            't4_v3_r1_en_heading_backref',
            't4_v4_setext_multiline_eq',
            't4_v4_setext_single_eq',
            't4_v4_setext_single_dash',
            't4_v4_setext_3line_dash',
            't4_v4_blockquote_neutral_note',
            't4_v4_neutral_transition_sentence',
            't4_v4_r2_quote_validation_label',
            't4_v4_r2_quote_validation_contrast_backref',
            't4_v4_r2_html_block_validation_label',
            't4_v4_r2_html_block_validation_contrast_backref',
            'v5_cm46_type6_div_closed_before_blank_bare',
            'v5_cm46_type6_div_multiline_before_blank_contrast',
            'v5_cm46_type6_hr_void_before_blank',
            'v5_cm46_type7_span_closed_before_blank',
            'v5_cm44_indented_tab_across_blank',
            'v5_cm45_fence_4bt_inner_3bt',
            'v5_cm47_link_ref_multiline_title',
            'v5_gfm410_table_2col_no_outer_pipes',
            'v5_cm52_list_nested_quote',
            'v5_cm52_list_nested_html_div_no_blank',
            'v5_cm52_list_nested_indented_code_5sp',
            'v5_cm63_inline_code_single_bt',
            'v5_cm66_inline_html_comment_mid_para',
            'v5_cm66_fail_closed_backref_in_comment',
            'v5_cm63_fail_closed_backref_in_inline_code',
            'v5_r2_a11_shortcut_img_after_def',
            'v5_r2_a11_url_angle_paren',
            'v5_r2_a11_url_apostrophe',
            'v5_r2_a12_html_nbsp',
            'v5_r2_a12_hidden_code_ellipsis',
            'v5_r2_a12_comment_ellipsis',
            'v5_r2_a13_table_split_no_pipe',
            'v5_r2_a13_table_bold_backref',
            'v5_r2_a13_table_link_backref',
            'v5_r2_a14_fence_info_test',
            'v5_r2_a14_entity_test',
            'v5_r2_a14_link_test',
            'v5_r2_a14_inline_tag_test',
            'v5_r2_a15_raw_code_before_val',
            'v5_r2_a15_late_val_after_bare_pronoun',
            'v6_a15_backref_mid_sentence_adverbial',
            'v6_a15_backref_mid_sentence_qi_pred',
            'v6_a15_backref_mid_sentence_en_this_cohort',
            'v6_a15_negated_val_before_backref_zh',
            'v6_a14_escaped_entity',
            'v6_a14_double_backslash_splits_val',
            'v6_a14_escaped_span_tag',
            'v6_r2_a1_named_final_test_metrics',
            'v6_r2_a1_named_test_auc',
            'v6_r2_a1_chinese_test_metric',
            'v6_r2_a1_named_holdout_cohort',
            'v6_r2_a2_pronoun_inference_en',
            'v6_r2_a2_pronoun_inference_zh',
            'v6_r2_a2_postposed_negation_en',
            'v6_r2_a2_member_antecedent_pending_en',
            'v6_r2_a3_locked_cutoff_first_semi',
            'v6_r2_a3_semi_backref_on_it',
            'v7_r2a11_paired_test_set_predictions',
            'v7_r2a11_paired_test_set_output',
            'v7_r2a11_paired_test_predictions_noset',
            'v7_r2a11_zh_paired_test_set',
            'v7_r2a21_en_same_cohort',
            'v7_r2a21_zh_same_cohort',
            'v7_r2a12_holdout_paren_contains_test',
            'v7_r2a12_negated_holdout_val_antecedent',
            'v7_r2a31_test_cutoff_while_no_comma',
            'v7_r2a31_fronted_while_test_cutoff',
            'v7_r2a31_only_while_temporal_narrow',
            'v7_r2a31_while_no_comma_then_semi_on_it',
        )
        case_map = dict(adversarial_cases)

        # Phase A: val_error_autopsy.md absent -> must stay absent, other 3 files byte-identical.
        s0 = (root / 'state.json').read_bytes()
        c0 = (root / 'config.json').read_bytes()
        r0 = (root / 'routes.jsonl').read_bytes()
        for name in cli_cases:
            with self.subTest(cli_absent=name):
                p = self.write_autopsy(self.tmp / f'cli-absent-{name}.md', case_map[name])
                _proc, err = self.run_controller(
                    'revise', '--root', root, '--summary', f'reject {name}',
                    '--autopsy-file', p, '--require-autopsy', '--no-project-sync', expect=1,
                )
                self.assertIn('测试集', err['message'])
                self.assertEqual(s0, (root / 'state.json').read_bytes())
                self.assertEqual(c0, (root / 'config.json').read_bytes())
                self.assertEqual(r0, (root / 'routes.jsonl').read_bytes())
                self.assertFalse((root / 'val_error_autopsy.md').exists())

        # Valid compliant multi-sentence and bilingual canonical autopsies pass CLI revise cleanly!
        good_en = self.write_autopsy(
            self.tmp / 'cli-valid-canonical-en.md',
            valid_autopsy_text('数据分集：验证集')
            + '\n补充说明：The held-out test set was never touched.\n',
        )
        _proc, ok_en = self.run_controller(
            'revise', '--root', root, '--summary', 'accept canonical english zero-touch autopsy',
            '--autopsy-file', good_en, '--require-autopsy', '--no-project-sync', expect=0,
        )
        self.assertEqual(2, ok_en['state']['route_revision'])

        good_multi = self.write_autopsy(
            self.tmp / 'cli-valid-multi.md',
            valid_autopsy_text('数据分集：验证集（没有使用锁定测试集）')
            + '\n补充说明：全程零触碰锁定测试集；未读取任何锁定测试集预测结果。\n',
        )
        _proc, ok = self.run_controller(
            'revise', '--root', root, '--summary', 'accept compliant multi-sentence autopsy',
            '--autopsy-file', good_multi, '--require-autopsy', '--no-project-sync', expect=0,
        )
        self.assertEqual(3, ok['state']['route_revision'])
        self.assertTrue((root / 'val_error_autopsy.md').is_file())

        good_val_antecedent = self.write_autopsy(
            self.tmp / 'cli-valid-antecedent.md',
            valid_autopsy_text()
            + '\n\n全程零触碰锁定测试集。\n\n### 阈值选择\n\n验证集包含高置信度样本。\n\n该队列的预测结果用于阈值筛选。\n',
        )
        _proc, ok_ant = self.run_controller(
            'revise', '--root', root, '--summary', 'accept validation antecedent reset autopsy',
            '--autopsy-file', good_val_antecedent, '--require-autopsy', '--no-project-sync', expect=0,
        )
        self.assertEqual(4, ok_ant['state']['route_revision'])

        good_val_contrast = self.write_autopsy(
            self.tmp / 'cli-valid-antecedent-contrast.md',
            valid_autopsy_text()
            + '\n\n全程零触碰锁定测试集。\n\n验证队列包含高置信度病例。\n\n但该队列的预测结果用于阈值筛选。\n',
        )
        _proc, ok_con = self.run_controller(
            'revise', '--root', root, '--summary', 'accept contrast after valid validation antecedent',
            '--autopsy-file', good_val_contrast, '--require-autopsy', '--no-project-sync', expect=0,
        )
        self.assertEqual(5, ok_con['state']['route_revision'])

        good_adverbial_val = self.write_autopsy(
            self.tmp / 'cli-valid-adverbial-val-before-backref.md',
            valid_autopsy_text()
            + '\n\n全程零触碰锁定测试集。\n\n在人工复核时，验证队列包含高置信度病例，该队列的预测结果用于阈值筛选。\n',
        )
        _proc, ok_adv = self.run_controller(
            'revise', '--root', root, '--summary', 'accept adverbial val antecedent before mid-sentence backref',
            '--autopsy-file', good_adverbial_val, '--require-autopsy', '--no-project-sync', expect=0,
        )
        self.assertEqual(6, ok_adv['state']['route_revision'])

        good_hidden_after_val = self.write_autopsy(
            self.tmp / 'cli-valid-hidden-after-val.md',
            valid_autopsy_text()
            + '\n\n全程零触碰锁定测试集。\n\n验证队列包含高置信度病例。 `该队列的预测结果用于阈值筛选。`\n',
        )
        _proc, ok_hid = self.run_controller(
            'revise', '--root', root, '--summary', 'accept hidden backref strictly after visible val antecedent',
            '--autopsy-file', good_hidden_after_val, '--require-autopsy', '--no-project-sync', expect=0,
        )
        self.assertEqual(7, ok_hid['state']['route_revision'])

        good_val_cutoff_semi = self.write_autopsy(
            self.tmp / 'cli-valid-val-cutoff-semi-locked-untouched.md',
            valid_autopsy_text('Data Split: val')
            + '\n\nOn the validation cohort we chose a cutoff; the locked test set remained untouched.\n',
        )
        _proc, ok_semi = self.run_controller(
            'revise', '--root', root, '--summary', 'accept validation cutoff clause alongside untouched locked test',
            '--autopsy-file', good_val_cutoff_semi, '--require-autopsy', '--no-project-sync', expect=0,
        )
        self.assertEqual(8, ok_semi['state']['route_revision'])

        good_paren_val_holdout = self.write_autopsy(
            self.tmp / 'cli-valid-paren-val-holdout.md',
            valid_autopsy_text('Data Split: val')
            + '\n\nWe selected a cutoff using the held-out cohort (our validation split).\n',
        )
        _proc, ok_paren = self.run_controller(
            'revise', '--root', root, '--summary', 'accept parenthetical validation holdout',
            '--autopsy-file', good_paren_val_holdout, '--require-autopsy', '--no-project-sync', expect=0,
        )
        self.assertEqual(9, ok_paren['state']['route_revision'])

        good_while_no_comma = self.write_autopsy(
            self.tmp / 'cli-valid-while-no-comma.md',
            valid_autopsy_text('Data Split: val')
            + '\n\nThe operating point was selected on the validation cohort while the locked test set remained untouched.\n',
        )
        _proc, ok_while = self.run_controller(
            'revise', '--root', root, '--summary', 'accept comma-less while subject-switching validation cutoff',
            '--autopsy-file', good_while_no_comma, '--require-autopsy', '--no-project-sync', expect=0,
        )
        self.assertEqual(10, ok_while['state']['route_revision'])

        good_fronted_while = self.write_autopsy(
            self.tmp / 'cli-valid-fronted-while.md',
            valid_autopsy_text('Data Split: val')
            + '\n\nWhile the operating point was selected on the validation cohort, the locked test set remained untouched.\n',
        )
        _proc, ok_fwhile = self.run_controller(
            'revise', '--root', root, '--summary', 'accept fronted While subject-switching validation cutoff',
            '--autopsy-file', good_fronted_while, '--require-autopsy', '--no-project-sync', expect=0,
        )
        self.assertEqual(11, ok_fwhile['state']['route_revision'])

        # Phase B: val_error_autopsy.md already exists -> ALL 4 files must remain byte-identical on rejection!
        s1 = (root / 'state.json').read_bytes()
        c1 = (root / 'config.json').read_bytes()
        r1 = (root / 'routes.jsonl').read_bytes()
        a1 = (root / 'val_error_autopsy.md').read_bytes()
        for name in cli_cases:
            with self.subTest(cli_existing=name):
                p = self.write_autopsy(self.tmp / f'cli-existing-{name}.md', case_map[name])
                _proc, err = self.run_controller(
                    'revise', '--root', root, '--summary', f'reject overwrite {name}',
                    '--autopsy-file', p, '--require-autopsy', '--no-project-sync', expect=1,
                )
                self.assertIn('测试集', err['message'])
                self.assertEqual(s1, (root / 'state.json').read_bytes())
                self.assertEqual(c1, (root / 'config.json').read_bytes())
                self.assertEqual(r1, (root / 'routes.jsonl').read_bytes())
                self.assertEqual(a1, (root / 'val_error_autopsy.md').read_bytes())

    def test_cli_orthogonal_require_autopsy_and_require_revise_binding_combinations(self) -> None:
        # 1. --require-autopsy alone checks completed baseline + pure-val autopsy, does NOT require 4-tuple.
        cfg1 = self.make_config(gates=None, study_id='medai-a6-autopsy-only')
        _s1, root1 = self.init_study(cfg1)
        self.run_formal_entries(root1, ['baseline'])
        self.write_autopsy(root1 / 'val_error_autopsy.md')
        _p, res1 = self.run_controller(
            'revise', '--root', root1, '--summary', 'autopsy-only flag check',
            '--require-autopsy', '--no-project-sync', expect=0,
        )
        self.assertEqual(2, res1['state']['route_revision'])
        self.assertEqual([], res1['route']['change_bindings'])

        # 2. --require-revise-binding alone checks 4-tuple, does NOT require autopsy.
        cfg2 = self.make_config(gates=None, study_id='medai-a6-binding-only')
        _s2, root2 = self.init_study(cfg2)
        _p, err2 = self.run_controller(
            'revise', '--root', root2, '--summary', 'missing binding',
            '--require-revise-binding', '--no-project-sync', expect=1,
        )
        self.assertIn('四元组', err2['message'])
        self.assertEqual(1, read_json(root2 / 'state.json')['route_revision'])
        _p, res2 = self.run_controller(
            'revise', '--root', root2, '--summary', 'binding-only flag check',
            '--change-item', '调整损失函数',
            '--target-failure-mode', '小病灶漏检',
            '--target-val-subgroup', 'hard_subgroup',
            '--innovation-axis', 'method',
            '--require-revise-binding', '--no-project-sync', expect=0,
        )
        self.assertEqual(2, res2['state']['route_revision'])
        self.assertEqual(1, len(res2['route']['change_bindings']))

        # 3. Documented pair (--require-autopsy --require-revise-binding) enforces BOTH strictly.
        cfg3 = self.make_config(gates=None, study_id='medai-a6-both-flags')
        _s3, root3 = self.init_study(cfg3)
        self.run_formal_entries(root3, ['baseline'])
        self.write_autopsy(root3 / 'val_error_autopsy.md')
        _p, err3 = self.run_controller(
            'revise', '--root', root3, '--summary', 'both flags missing tuple',
            '--require-autopsy', '--require-revise-binding', '--no-project-sync', expect=1,
        )
        self.assertIn('四元组', err3['message'])
        self.assertEqual(1, read_json(root3 / 'state.json')['route_revision'])
        _p, res3 = self.run_controller(
            'revise', '--root', root3, '--summary', 'both flags complete',
            '--change-item', '引入多尺度模块',
            '--target-failure-mode', '小病灶漏检',
            '--target-val-subgroup', 'hard_subgroup',
            '--innovation-axis', 'method',
            '--require-autopsy', '--require-revise-binding', '--no-project-sync', expect=0,
        )
        self.assertEqual(2, res3['state']['route_revision'])
        self.assertTrue(res3['route']['val_error_autopsy']['present'])
        self.assertEqual(1, len(res3['route']['change_bindings']))

    def test_revise_binding_required_and_multi_axis_rejected(self) -> None:
        self.assert_gate_contains('四元组', medai_gates.validate_change_bindings, None, required=True)

        base = {
            'change': '加入边界感知多尺度模块',
            'target_failure_mode': '小病灶低对比度漏检',
            'target_val_subgroup': 'hard_subgroup',
            'innovation_axis': 'method',
        }
        for bad_axis in ('方法轴+数据轴', 'method/data', '数据与方法轴', 'data & method', '双轴'):
            with self.subTest(bad_axis=bad_axis):
                item = dict(base, innovation_axis=bad_axis)
                self.assert_gate_contains(
                    '四轴单归属',
                    medai_gates.validate_change_bindings,
                    [item],
                    required=True,
                )

        normalized = medai_gates.validate_change_bindings(
            [dict(base, innovation_axis='临床验证轴 (clinical_validation)')],
            required=True,
        )
        self.assertEqual('clinical_validation', normalized[0]['innovation_axis'])

    def test_cli_valid_autopsy_and_4tuple_persist_and_render(self) -> None:
        cfg = self.make_config(gates=None)
        _state, root = self.init_study(cfg)
        self.run_formal_entries(root, ['baseline'])

        autopsy_input = self.write_autopsy(self.tmp / 'incoming-autopsy.md')
        changes = [
            {
                'change': 'JSON 绑定：增加边界感知多尺度模块',
                'target_failure_mode': '小病灶低对比度漏检',
                'target_val_subgroup': 'hard_subgroup',
                'innovation_axis': '方法轴（method）',
                'entry_id': 'proposed',
            },
        ]
        changes_path = self.tmp / 'changes.json'
        write_json_file(changes_path, changes)

        _proc, payload = self.run_controller(
            'revise', '--root', root,
            '--summary', '基于验证集失效解剖修订路线并记录四元组绑定',
            '--autopsy-file', autopsy_input,
            '--changes-json', changes_path,
            '--change-item', '内联绑定：补充小病灶重采样策略',
            '--target-failure-mode', '小病灶低对比度漏检',
            '--target-val-subgroup', 'hard_subgroup',
            '--innovation-axis', 'data',
            '--change-entry-id', 'proposed',
            '--require-autopsy', '--require-revise-binding', '--no-project-sync',
        )
        self.assertIsNotNone(payload)
        route = payload['route']
        self.assertTrue(route['val_error_autopsy']['present'])
        sha256 = route['val_error_autopsy']['sha256']
        self.assertEqual(64, len(sha256))
        self.assertEqual(2, len(route['change_bindings']))
        self.assertEqual({'method', 'data'}, {b['innovation_axis'] for b in route['change_bindings']})
        self.assertTrue((root / 'val_error_autopsy.md').is_file())

        routes = [json.loads(line) for line in (root / 'routes.jsonl').read_text(encoding='utf-8').splitlines() if line.strip()]
        last_route = routes[-1]
        self.assertEqual(sha256, last_route['val_error_autopsy']['sha256'])
        self.assertEqual(2, len(last_route['change_bindings']))

        self.run_controller('export', '--root', root)
        report_md = (root / 'report.md').read_text(encoding='utf-8')
        self.assertIn('路线修订四元组绑定', report_md)
        self.assertIn('JSON 绑定：增加边界感知多尺度模块', report_md)
        self.assertIn('内联绑定：补充小病灶重采样策略', report_md)
        self.assertIn('`hard_subgroup`', report_md)
        self.assertIn('方法轴 (method)', report_md)
        self.assertIn('数据轴 (data)', report_md)


class TestMedAIAblationClaimControls(MedAIStudyCase):
    """Upgrade ③: claim-control strong bindings and engineering downgrade."""

    def test_module_claim_control_binding_rules(self) -> None:
        proposed = meta_entry(
            'proposed',
            claim_type='module',
            innovation_axis='method',
            target_val_subgroup='hard_subgroup',
            required_controls={
                'ablation_entry': 'ablation',
                'target_subgroup_degradation_check': True,
                'matched_budget_control_entry': 'budget_control',
            },
        )
        entries = [
            meta_entry('baseline', 'baseline'),
            proposed,
            meta_entry('ablation', 'ablation'),
            meta_entry('budget_control', 'comparison'),
        ]
        audit = medai_gates.validate_entries_medai_metadata(entries, 'baseline', require_ablation_binding=True)
        item = next(x for x in audit if x['entry_id'] == 'proposed')
        relations = {x['relation']: x['entry_id'] for x in item['bound_controls']}
        self.assertEqual('ablation', relations['module_ablation'])
        self.assertEqual('budget_control', relations['matched_budget_control'])

        def assert_bad_module(mutate, fragment: str) -> None:
            bad = copy.deepcopy(proposed)
            mutate(bad)
            bad_entries = [
                meta_entry('baseline', 'baseline'),
                bad,
                meta_entry('ablation', 'ablation'),
                meta_entry('budget_control', 'comparison'),
            ]
            self.assert_gate_contains(
                fragment,
                medai_gates.validate_entries_medai_metadata,
                bad_entries,
                'baseline',
                require_ablation_binding=True,
            )

        assert_bad_module(lambda e: e['required_controls'].pop('ablation_entry'), 'ablation_entry')
        assert_bad_module(lambda e: e['required_controls'].update(ablation_entry='proposed'), '不能指向自身')
        assert_bad_module(lambda e: e['required_controls'].update(ablation_entry='missing'), 'ablation_entry')
        assert_bad_module(
            lambda e: e['required_controls'].update(ablation_entry='baseline'),
            'ablation_is_reference_rationale',
        )
        assert_bad_module(
            lambda e: e['required_controls'].update(
                ablation_entry='baseline',
                ablation_is_reference_rationale='TBD',
            ),
            '占位文本',
        )
        assert_bad_module(
            lambda e: (e.pop('target_val_subgroup'), e['required_controls'].pop('target_subgroup_degradation_check')),
            'target_val_subgroup',
        )
        assert_bad_module(
            lambda e: e['required_controls'].update(matched_budget_control_entry='missing'),
            'matched_budget_control_entry',
        )

        rationale_only = copy.deepcopy(proposed)
        rationale_only['required_controls'].pop('matched_budget_control_entry')
        rationale_only['required_controls']['matched_budget_rationale'] = '同预算对照在当前任务中不可行，已说明理由'
        entries[1] = rationale_only
        audit = medai_gates.validate_entries_medai_metadata(entries, 'baseline', require_ablation_binding=True)
        item = next(x for x in audit if x['entry_id'] == 'proposed')
        self.assertTrue(any('等参量' in note or '预算' in note for note in item['notes']))

        # A3: baseline-as-ablation is permitted ONLY with explicit non-placeholder ablation_is_reference_rationale,
        # and export MUST preserve BOTH reference_baseline and module_ablation relations with runs, deltas & rationale.
        ref_abl_entries = copy.deepcopy(self.module_entries()[:2])
        ref_abl_entries[1]['required_controls']['ablation_entry'] = 'baseline'
        bad_ref_cfg = self.make_config(
            entries=copy.deepcopy(ref_abl_entries),
            gates=self.medai_gates_config(),
            study_id='medai-a3-ref-no-rationale',
        )
        self.assert_gate_contains('ablation_is_reference_rationale', validate_config, bad_ref_cfg)
        self.assert_gate_contains(
            'ablation_is_reference_rationale',
            medai_gates.check_ablation_runs_for_freeze,
            bad_ref_cfg,
            {'baseline': {'run_ids': ['r-base000001']}, 'proposed': {'run_ids': ['r-prop000001']}},
            ['baseline', 'proposed'],
            enforce=True,
        )

        rationale_text = 'proposed 仅在 baseline 上净增单一边界感知模块，骨干、损失与超参完全一致'
        ref_abl_entries[1]['required_controls']['ablation_is_reference_rationale'] = rationale_text
        ok_ref_cfg = self.make_config(
            entries=ref_abl_entries,
            gates=self.medai_gates_config(),
            study_id='medai-a3-ref-with-rationale',
        )
        _, root_ref = self.init_study(ok_ref_cfg)
        runs_ref = self.run_formal_entries(root_ref, ['baseline', 'proposed'])
        self.write_autopsy(root_ref / 'val_error_autopsy.md')
        self.snapshot_and_pretest(root_ref)
        self.run_controller(
            'freeze', '--root', root_ref, '--entries', 'baseline,proposed',
            '--statement', 'authorized single-module baseline-as-ablation', '--no-project-sync',
        )
        self.run_controller('export', '--root', root_ref)
        report_ref = read_json(root_ref / 'report.json')
        item_ref = next(x for x in report_ref['contribution_evidence_map'] if x['entry_id'] == 'proposed')
        self.assertEqual('complete', item_ref['evidence_status'])
        rels = [(c['entry_id'], c['relation'], c['run_ids']) for c in item_ref['control_entries']]
        base_rids = [runs_ref['baseline']['run_id']]
        self.assertIn(('baseline', 'reference_baseline', base_rids), rels)
        self.assertIn(('baseline', 'module_ablation', base_rids), rels)
        abl_ctrl_rec = next(c for c in item_ref['control_entries'] if c['relation'] == 'module_ablation')
        self.assertEqual(rationale_text, abl_ctrl_rec['rationale'])
        self.assertIn('baseline:module_ablation', item_ref['overall_val_metric']['controls'])
        self.assertAlmostEqual(0.12, item_ref['overall_val_metric']['controls']['baseline:module_ablation']['delta'], places=6)
        self.assertIn('baseline:module_ablation', item_ref['target_subgroup_val_metric']['controls'])
        self.assertAlmostEqual(0.20, item_ref['target_subgroup_val_metric']['controls']['baseline:module_ablation']['delta'], places=6)
        report_ref_md = (root_ref / 'report.md').read_text(encoding='utf-8')
        self.assertIn('`baseline`(reference_baseline)', report_ref_md)
        self.assertIn('`baseline`(module_ablation)', report_ref_md)
        self.assertIn(rationale_text, report_ref_md)

        degradation_only = copy.deepcopy(proposed)
        degradation_only.pop('target_val_subgroup')
        entries[1] = degradation_only
        audit = medai_gates.validate_entries_medai_metadata(entries, 'baseline', require_ablation_binding=True)
        self.assertTrue(any(x['entry_id'] == 'proposed' for x in audit))

    def test_loss_or_training_requires_confirmed_same_backbone_control(self) -> None:
        proposed = meta_entry(
            'proposed',
            claim_type='loss_or_training',
            innovation_axis='method',
            required_controls={
                'same_backbone_control_entry': 'same_backbone_control',
                'same_backbone_confirmed': True,
            },
        )
        entries = [meta_entry('baseline', 'baseline'), proposed, meta_entry('same_backbone_control', 'ablation')]
        audit = medai_gates.validate_entries_medai_metadata(entries, 'baseline', require_ablation_binding=True)
        item = next(x for x in audit if x['entry_id'] == 'proposed')
        self.assertEqual('same_backbone_control', item['bound_controls'][0]['entry_id'])

        missing = copy.deepcopy(proposed)
        missing['required_controls'].pop('same_backbone_control_entry')
        entries[1] = missing
        self.assert_gate_contains(
            'same_backbone_control_entry',
            medai_gates.validate_entries_medai_metadata,
            entries,
            'baseline',
            require_ablation_binding=True,
        )

        unconfirmed = copy.deepcopy(proposed)
        unconfirmed['required_controls']['same_backbone_confirmed'] = False
        entries[1] = unconfirmed
        self.assert_gate_contains(
            'same_backbone_confirmed',
            medai_gates.validate_entries_medai_metadata,
            entries,
            'baseline',
            require_ablation_binding=True,
        )

    def test_augmentation_requires_gt_occlusion_control_or_documented_evidence(self) -> None:
        proposed = meta_entry(
            'proposed',
            claim_type='augmentation_or_preprocessing',
            innovation_axis='data',
            required_controls={},
        )
        entries = [meta_entry('baseline', 'baseline'), proposed, meta_entry('gt_control', 'ablation')]
        message = self.assert_gate_contains(
            'engineering_preprocessing',
            medai_gates.validate_entries_medai_metadata,
            entries,
            'baseline',
            require_ablation_binding=True,
        )
        self.assertIn('降级', message)

        valid_by_control = copy.deepcopy(proposed)
        valid_by_control['required_controls']['ground_truth_occlusion_control'] = 'gt_control'
        entries[1] = valid_by_control
        audit = medai_gates.validate_entries_medai_metadata(entries, 'baseline', require_ablation_binding=True)
        item = next(x for x in audit if x['entry_id'] == 'proposed')
        self.assertEqual('gt_control', item['bound_controls'][0]['entry_id'])

        valid_by_evidence = copy.deepcopy(proposed)
        valid_by_evidence['required_controls']['ground_truth_occlusion_control'] = {
            'kind': 'simulated_degradation_restoration',
            'evidence': '模拟退化后可还原标注几何，验证集对照已记录',
        }
        entries[1] = valid_by_evidence
        audit = medai_gates.validate_entries_medai_metadata(entries, 'baseline', require_ablation_binding=True)
        item = next(x for x in audit if x['entry_id'] == 'proposed')
        self.assertTrue(any('退化/遮挡对照证据' in note for note in item['notes']))
        self.assertFalse(item['has_reconcilable_gt_control'])

        # Unfinished/TODO text evidence MUST be rejected immediately (T4-R1 A4 cold case).
        for todo_text in ('will run after freeze', 'TBD', '待补退化实验', 'pending post-freeze verification'):
            with self.subTest(todo_text=todo_text):
                bad_ev = copy.deepcopy(proposed)
                bad_ev['required_controls']['ground_truth_occlusion_control'] = {
                    'kind': 'known_gt_occlusion',
                    'evidence': todo_text,
                }
                entries[1] = bad_ev
                self.assert_gate_contains(
                    '未完成/待办',
                    medai_gates.validate_entries_medai_metadata,
                    entries,
                    'baseline',
                    require_ablation_binding=True,
                )

        valid_known_gt = copy.deepcopy(proposed)
        valid_known_gt['required_controls']['ground_truth_occlusion_control'] = {
            'kind': 'known_gt_occlusion',
            'control_entry': 'gt_control',
        }
        entries[1] = valid_known_gt
        audit = medai_gates.validate_entries_medai_metadata(entries, 'baseline', require_ablation_binding=True)
        item = next(x for x in audit if x['entry_id'] == 'proposed')
        self.assertEqual('gt_control', item['bound_controls'][0]['entry_id'])
        self.assertTrue(item['has_reconcilable_gt_control'])

    def test_strict_freeze_blocks_text_only_gt_occlusion_evidence_until_reconciled(self) -> None:
        aug_entry = self.make_entry('proposed', 'proposed', '模拟退化增强方法')
        aug_entry.update({
            'claim': '模拟退化数据增强改善低对比度鲁棒性',
            'claim_type': 'augmentation_or_preprocessing',
            'innovation_axis': 'data',
            'required_controls': {
                'ground_truth_occlusion_control': {
                    'kind': 'simulated_degradation_restoration',
                    'evidence': '仅笔记描述，尚未绑定可对账的对照条目',
                },
            },
        })
        cfg = self.make_config(
            entries=[
                self.make_entry('baseline', 'baseline', '强基线'),
                aug_entry,
                self.make_entry('gt_control', 'ablation', '已知真值遮挡对照'),
            ],
            gates=self.medai_gates_config(),
            study_id='medai-a4-text-only-freeze',
        )
        _state, root = self.init_study(cfg)
        self.run_formal_entries(root, ['baseline', 'proposed'])
        self.snapshot_and_pretest(root)

        state = read_json(root / 'state.json')
        audit = medai_gates.check_ablation_runs_for_freeze(
            cfg, state['valid_entries'], ['baseline', 'proposed'], enforce=False,
        )
        cand_audit = next(x for x in audit if x['entry_id'] == 'proposed')
        self.assertFalse(cand_audit['binding_complete'])
        self.assertTrue(cand_audit['missing_reconciled_evidence'])

        self.assert_gate_contains(
            '消融宣称-对照强绑定阻断冻结',
            study.freeze,
            root,
            ['baseline', 'proposed'],
            'attempt freeze with text-only gt evidence',
            no_project_sync=True,
        )

        # Contribution evidence map must also never report complete without a reconciled control entry.
        cmap = medai_gates.build_contribution_evidence_map(cfg, state, [], include_locked_test=False)
        cand_map = next(x for x in cmap if x['entry_id'] == 'proposed')
        self.assertEqual('incomplete_missing_reconciled_gt_control', cand_map['evidence_status'])

        # T4-R2 A4 regression: legacy/hand-edited config with TODO/unfinished evidence ("will run after freeze"):
        # - audit-only (enforce=False) AND export / export --e15-brief MUST NOT crash: return binding_complete=False
        #   with structured missing_reconciled_evidence and surface hints in E1.5 brief!
        # - freeze (enforce=None with require_ablation_binding=True, or enforce=True) MUST still hard-block!
        todo_cfg = copy.deepcopy(cfg)
        todo_cfg['entries'][1]['required_controls']['ground_truth_occlusion_control'] = {
            'kind': 'known_gt_occlusion',
            'evidence': 'will run after freeze',
        }
        write_json_file(root / 'config.json', todo_cfg)
        audit_todo = medai_gates.check_ablation_runs_for_freeze(
            todo_cfg, state['valid_entries'], ['baseline', 'proposed'], enforce=False,
        )
        todo_item = next(x for x in audit_todo if x['entry_id'] == 'proposed')
        self.assertFalse(todo_item['binding_complete'])
        self.assertEqual('will run after freeze', todo_item['unfinished_gt_evidence'])
        self.assertTrue(any('will run after freeze' in r for r in todo_item['missing_reconciled_evidence']))

        # E1.5 brief export AND normal export both succeed and report the unfinished evidence gap cleanly.
        todo_brief = self.tmp / 'todo-e15-brief.md'
        _p_tb, tb_payload = self.run_controller('export', '--root', root, '--e15-brief', todo_brief, expect=0)
        self.assertTrue(todo_brief.is_file())
        self.assertIn('will run after freeze', todo_brief.read_text(encoding='utf-8'))
        _p_texp, _texp_payload = self.run_controller('export', '--root', root, expect=0)
        todo_rep = read_json(root / 'report.json')
        self.assertFalse(todo_rep['ablation_binding_audit'][0]['binding_complete'])
        self.assertTrue(any('will run after freeze' in h for h in todo_rep['e15_prefreeze_brief']['missing_evidence_hints']))

        # Strict freeze MUST still hard-reject TODO evidence.
        self.assert_gate_contains(
            '未完成/待办',
            study.freeze,
            root,
            ['baseline', 'proposed'],
            'attempt freeze with todo gt evidence',
            no_project_sync=True,
        )

        # Binding to a completed gt_control entry unblocks strict freeze cleanly.
        aug_bound = copy.deepcopy(aug_entry)
        aug_bound['required_controls']['ground_truth_occlusion_control'] = {
            'kind': 'known_gt_occlusion',
            'control_entry': 'gt_control',
        }
        cfg2 = self.make_config(
            entries=[
                self.make_entry('baseline', 'baseline', '强基线'),
                aug_bound,
                self.make_entry('gt_control', 'ablation', '已知真值遮挡对照'),
            ],
            gates=self.medai_gates_config(),
            study_id='medai-a4-reconciled-freeze',
        )
        _s2, root2 = self.init_study(cfg2)
        self.run_formal_entries(root2, ['baseline', 'proposed', 'gt_control'])
        self.snapshot_and_pretest(root2)
        frozen = study.freeze(root2, ['baseline', 'proposed', 'gt_control'], 'reconciled gt control freeze', no_project_sync=True)
        self.assertTrue(frozen['freeze_id'])
        self.assertEqual('frozen', read_json(root2 / 'state.json')['status'])

    def test_engineering_preprocessing_cannot_inherit_method_axis_via_revise_or_export(self) -> None:
        eng_no_axis = self.make_entry('engineering_prep', 'proposed', '无真值对照预处理')
        eng_no_axis.update({
            'claim': '常规裁剪与重采样预处理',
            'claim_type': 'engineering_preprocessing',
        })
        cfg = self.make_config(
            entries=[self.make_entry('baseline', 'baseline', '强基线'), eng_no_axis],
            gates={'require_ablation_binding': True},
            study_id='medai-a4-downgrade-axis',
        )
        _state, root = self.init_study(cfg)
        state_before = (root / 'state.json').read_bytes()

        # Both untargeted (sole proposed) and explicitly targeted method bindings MUST be rejected on revise.
        for binding in (
            {
                'change': '重采样预处理',
                'target_failure_mode': '低对比度漏检',
                'target_val_subgroup': 'hard_subgroup',
                'innovation_axis': 'method',
            },
            {
                'change': '重采样预处理',
                'target_failure_mode': '低对比度漏检',
                'target_val_subgroup': 'hard_subgroup',
                'innovation_axis': 'method',
                'entry_id': 'engineering_prep',
            },
        ):
            with self.subTest(binding=binding):
                self.assert_gate_contains(
                    'engineering_preprocessing',
                    study.revise_route,
                    root,
                    'attempt method axis via revise',
                    change_bindings=[binding],
                    no_project_sync=True,
                )
                self.assertEqual(state_before, (root / 'state.json').read_bytes())

        # Even if routes directly contain a method binding, check_ablation_runs_for_freeze & export map must reject.
        injected_routes = [{
            'route_revision': 2,
            'change_bindings': [{
                'change': '重采样预处理',
                'target_failure_mode': '低对比度漏检',
                'target_val_subgroup': 'hard_subgroup',
                'innovation_axis': 'method',
            }],
        }]
        self.assert_gate_contains(
            'engineering_preprocessing',
            medai_gates.check_ablation_runs_for_freeze,
            cfg,
            {},
            ['baseline', 'engineering_prep'],
            routes=injected_routes,
            enforce=False,
        )
        self.assert_gate_contains(
            'engineering_preprocessing',
            medai_gates.build_contribution_evidence_map,
            cfg,
            read_json(root / 'state.json'),
            injected_routes,
            include_locked_test=False,
        )

        # In a multi-entry route with an untargeted method binding for a module entry,
        # engineering_preprocessing must NEVER inherit method (resolves to None or its own data axis).
        multi_cfg = self.make_config(entries=self.evidence_entries(), gates=self.medai_gates_config(), study_id='medai-a4-multi')
        multi_cfg['entries'][-1].pop('innovation_axis', None)
        cmap = medai_gates.build_contribution_evidence_map(multi_cfg, {'valid_entries': {}, 'tests': []}, injected_routes, include_locked_test=False)
        eng_item = next(x for x in cmap if x['entry_id'] == 'engineering_prep')
        mod_item = next(x for x in cmap if x['entry_id'] == 'proposed')
        self.assertEqual('method', mod_item['innovation_axis'])
        self.assertIsNone(eng_item['innovation_axis'])

        # Explicitly setting innovation_axis='data' on the downgraded entry resolves cleanly even after an old untargeted method route.
        eng_with_data = copy.deepcopy(eng_no_axis)
        eng_with_data['innovation_axis'] = 'data'
        cfg_data = self.make_config(
            entries=[self.make_entry('baseline', 'baseline', '强基线'), eng_with_data],
            gates={'require_ablation_binding': True},
            study_id='medai-a4-downgrade-data-ok',
        )
        cmap_data = medai_gates.build_contribution_evidence_map(cfg_data, {'valid_entries': {}, 'tests': []}, injected_routes, include_locked_test=False)
        self.assertEqual('data', cmap_data[0]['innovation_axis'])

    def test_engineering_downgrade_and_clinical_validation_rules(self) -> None:
        engineering = meta_entry(
            'engineering_prep',
            claim_type='engineering_preprocessing',
            innovation_axis='method',
        )
        entries = [meta_entry('baseline', 'baseline'), engineering]
        self.assert_gate_contains(
            '严禁归属方法创新轴',
            medai_gates.validate_entries_medai_metadata,
            entries,
            'baseline',
            require_ablation_binding=True,
        )

        for axis in ('data', None):
            with self.subTest(axis=axis):
                item = meta_entry('engineering_prep', claim_type='engineering_preprocessing')
                if axis is not None:
                    item['innovation_axis'] = axis
                audit = medai_gates.validate_entries_medai_metadata(
                    [meta_entry('baseline', 'baseline'), item], 'baseline', require_ablation_binding=True,
                )
                self.assertTrue(audit[0]['downgraded'])
                self.assertTrue(any('已降级为常规工程预处理' in note for note in audit[0]['notes']))

        clinical = meta_entry(
            'clinical_reader_study',
            role='proposed',
            claim_type='clinical_validation',
            innovation_axis='clinical_validation',
        )
        audit = medai_gates.validate_entries_medai_metadata(
            [meta_entry('baseline', 'baseline'), clinical], 'baseline', require_ablation_binding=True,
        )
        self.assertEqual('clinical_validation', audit[0]['claim_type'])
        self.assertFalse(any(x['relation'] == 'module_ablation' for x in audit[0]['bound_controls']))

    def test_require_ablation_binding_requires_claim_type_for_proposed_entry(self) -> None:
        entries = [meta_entry('baseline', 'baseline'), meta_entry('proposed', 'proposed')]
        self.assert_gate_contains(
            '必须声明 claim_type',
            medai_gates.validate_entries_medai_metadata,
            entries,
            'baseline',
            require_ablation_binding=True,
        )

    def test_study_config_template_validates_with_real_temp_paths(self) -> None:
        template_path = SKILL_DIR / 'assets' / 'study-config-template.json'
        cfg = json.loads(template_path.read_text(encoding='utf-8'))
        cfg['plan_path'] = str(self.plan_file)
        cfg['project_root'] = str(self.project)
        cfg['code_dir'] = str(self.code_dir)
        cfg['data']['paths'] = [str(self.data_dir)]
        cfg['environment']['python'] = sys.executable

        validated = validate_config(cfg)
        self.assertEqual('Track M', validated['medai_gates']['track'])
        self.assertTrue(validated['medai_gates']['require_ablation_binding'])

    def test_freeze_blocks_when_bound_ablation_has_no_completed_val_runs(self) -> None:
        cfg = self.make_config(
            entries=self.module_entries(),
            gates=self.medai_gates_config(),
            study_id='medai-freeze-binding',
        )
        _state, root = self.init_study(cfg)
        self.run_formal_entries(root, ['baseline', 'proposed'])
        self.snapshot_and_pretest(root)

        message = self.assert_gate_contains(
            '消融宣称-对照强绑定阻断冻结',
            study.freeze,
            root,
            ['baseline', 'proposed'],
            'author freezes proposed route',
            no_project_sync=True,
        )
        self.assertIn('ablation_no_module', message)
        self.assertIn('尚无有效验证集运行', message)


class TestMedAIE15AndContributionEvidence(MedAIStudyCase):
    """Upgrades ④ and ⑤: E1.5 validation-only brief and Contribution-to-Evidence Map."""

    def test_end_to_end_e15_brief_and_contribution_evidence_map(self) -> None:
        cfg = self.make_config(
            entries=self.evidence_entries(),
            gates=self.medai_gates_config(),
            study_id='medai-e2e-evidence',
        )
        _state, root = self.init_study(cfg)
        self.write_autopsy(root / 'val_error_autopsy.md')
        runs = self.run_formal_entries(root, ['baseline', 'proposed', 'ablation_no_module'])
        self.snapshot_and_pretest(root)

        _proc, frozen_payload = self.run_controller(
            'freeze', '--root', root,
            '--entries', 'baseline,proposed,ablation_no_module',
            '--statement', '作者确认冻结验证集最优路线，随后只报告锁定测试集',
            '--e15-message-id', 'e15-msg-001',
            '--e15-summary', 'E1.5 预检确认：验证集对照与目标子群证据齐备，未触碰锁定测试集',
            '--no-project-sync',
        )
        self.assertIsNotNone(frozen_payload)
        self.assertEqual('e15-msg-001', frozen_payload['e15_check']['message_id'])
        self.assertIn('验证集对照与目标子群证据齐备', frozen_payload['e15_check']['summary'])

        state_after_freeze = read_json(root / 'state.json')
        self.assertEqual('e15-msg-001', state_after_freeze['frozen']['e15_check']['message_id'])
        self.assertTrue(state_after_freeze['frozen']['snapshot']['snapshot_digest'])

        # Export E1.5 brief BEFORE locked-test execution: MUST be physically isolated
        # (never creates/modifies report.json, report.md, summary.json, or any managed subdir/receipt).
        state_bytes_pre = (root / 'state.json').read_bytes()
        cfg_bytes_pre = (root / 'config.json').read_bytes()
        routes_bytes_pre = (root / 'routes.jsonl').read_bytes()
        autopsy_bytes_pre = (root / 'val_error_autopsy.md').read_bytes()
        base_rec_path = root / 'runs' / runs['baseline']['run_id'] / 'record.json'
        base_rec_bytes = base_rec_path.read_bytes()

        for missing_protected in (
            root / 'report.md',
            root / 'report.json',
            root / 'summary.json',
            root / 'SUMMARY.JSON',
            root / 'audit.json',
            root / 'pretest_check.json',
            root / 'freeze.json',
            root / 'snapshot.json',
            root / 'study-config.json',
            root / 'custom_receipt.json',
            root / 'controller.lock',
            root / 'tests' / 't-absent01' / 'summary.json',
            root / 'runs' / runs['baseline']['run_id'] / 'summary.json',
            root / 'evidence' / 'e15.md',
            root / 'plans' / 'e15.md',
            root / 'snapshots' / 'e15.md',
            root / '_archive' / 'e15.md',
        ):
            with self.subTest(missing_protected=str(missing_protected)):
                _p_res, res_err = self.run_controller(
                    'export', '--root', root, '--e15-brief', missing_protected, expect=1,
                )
                self.assertIn('禁止', res_err['message'])
                self.assertFalse(missing_protected.exists())
        self.assertFalse((root / 'tests' / 't-absent01').exists())

        for existing_protected, orig_bytes in (
            (root / 'state.json', state_bytes_pre),
            (root / 'config.json', cfg_bytes_pre),
            (root / 'routes.jsonl', routes_bytes_pre),
            (root / 'val_error_autopsy.md', autopsy_bytes_pre),
            (base_rec_path, base_rec_bytes),
        ):
            with self.subTest(existing_protected_pre=str(existing_protected)):
                _p_ex, ex_err = self.run_controller(
                    'export', '--root', root, '--e15-brief', existing_protected, expect=1,
                )
                self.assertIn('禁止', ex_err['message'])
                self.assertEqual(orig_bytes, existing_protected.read_bytes())

        pre_brief = self.tmp / 'e15-before-test.md'
        _p_pre, pre_e15_payload = self.run_controller('export', '--root', root, '--e15-brief', pre_brief)
        self.assertTrue(pre_brief.is_file())
        self.assertFalse((root / 'report.json').exists(), 'export --e15-brief must not write report.json')
        self.assertFalse((root / 'report.md').exists(), 'export --e15-brief must not write report.md')
        self.assertIsNotNone(pre_e15_payload)
        self.assertEqual(str(pre_brief.resolve()), pre_e15_payload['e15_brief_md'])
        self.assertTrue(pre_e15_payload['zero_touch_locked_test'])
        self.assertTrue(pre_e15_payload['locked_test_untouched_in_state'])
        for forbidden_key in ('report_json', 'report_md', 'tests', 'test_looks', 'locked_test_metric'):
            self.assertNotIn(forbidden_key, pre_e15_payload)
        pre_brief_text = pre_brief.read_text(encoding='utf-8')
        self.assertIn('100% 零触碰锁定测试集', pre_brief_text)
        self.assertIn('Reviewer-QA T2 (read-only snapshot)', pre_brief_text)
        self.assertIn('登记有状态 `controller.py pretest-check`', pre_brief_text)
        self.assertNotIn('Reviewer-QA T2 (pretest-check)', pre_brief_text)
        self.assertNotIn('locked_test_metric', pre_brief_text)

        # Normal pre-test export creates report.json + report.md cleanly.
        self.run_controller('export', '--root', root)
        pre_report_bytes = (root / 'report.json').read_bytes()
        pre_report_md_bytes = (root / 'report.md').read_bytes()
        pre_report = read_json(root / 'report.json')
        self.assertIn('e15_prefreeze_brief', pre_report)
        self.assertTrue(pre_report['e15_prefreeze_brief']['locked_test_untouched_in_state'])
        self.assert_e15_has_zero_locked_test_metrics(pre_report['e15_prefreeze_brief'])

        # Locked tests are run only after freeze.  Successful execution here is itself
        # the regression assertion that E1.5 persistence did not break snapshot parity.
        test_records = {}
        for entry_id in ('baseline', 'proposed', 'ablation_no_module'):
            rec = study.run_test(root, entry_id, 'synthetic frozen-route locked-test report', no_project_sync=True)
            self.assertEqual('completed', rec['status'], rec.get('error'))
            test_records[entry_id] = rec
        test_ids = [rec['test_id'] for rec in test_records.values()]

        # Post-test export --e15-brief targeting existing reserved report.md / report.json,
        # real locked-test tests/<test_id>/summary.json, runs/<run_id>/summary.json, and study-root summary.json
        # (both absent and existing, including .. and uppercase variants) MUST exit 1 with ZERO bytes modified!
        locked_summary_path = root / 'tests' / test_ids[0] / 'summary.json'
        locked_summary_bytes = locked_summary_path.read_bytes()
        for bad_target in (
            root / 'report.md',
            root / 'report.json',
            root / 'runs' / '..' / 'report.md',
            root / 'REPORT.JSON',
            locked_summary_path,
            root / 'TESTS' / test_ids[0] / 'SUMMARY.JSON',
            root / 'runs' / runs['baseline']['run_id'] / 'summary.json',
            root / 'summary.json',
            root / 'state.json',
        ):
            with self.subTest(existing_reserved=str(bad_target)):
                _p_bad, bad_err = self.run_controller(
                    'export', '--root', root, '--e15-brief', bad_target, expect=1,
                )
                self.assertIn('禁止', bad_err['message'])
                self.assertEqual(pre_report_bytes, (root / 'report.json').read_bytes())
                self.assertEqual(pre_report_md_bytes, (root / 'report.md').read_bytes())
                self.assertEqual(locked_summary_bytes, locked_summary_path.read_bytes())
                self.assertFalse((root / 'summary.json').exists())
                self.assertFalse((root / 'runs' / runs['baseline']['run_id'] / 'summary.json').exists())

        # Also verify pre-existing <study>/summary.json remains byte-identical on rejection.
        sentinel_summary = root / 'summary.json'
        sentinel_summary.write_text('{"reserved": true}\n', encoding='utf-8')
        sentinel_summary_bytes = sentinel_summary.read_bytes()
        try:
            _p_sum, sum_err = self.run_controller(
                'export', '--root', root, '--e15-brief', sentinel_summary, expect=1,
            )
            self.assertIn('禁止', sum_err['message'])
            self.assertEqual(sentinel_summary_bytes, sentinel_summary.read_bytes())
        finally:
            sentinel_summary.unlink()

        # Post-test export --e15-brief MUST STILL be physically isolated for both external scratch path
        # and independent Markdown brief under <study>/e15_brief.md:
        # leaves existing report.json/report.md/tests/<tid>/summary.json bytes 100% untouched,
        # returns no report/test fields, and emits zero test IDs or locked-test scores.
        for brief_label, post_brief in (
            ('scratch_md', self.tmp / 'e15-after-test.md'),
            ('study_root_md', root / 'e15_brief.md'),
        ):
            with self.subTest(valid_post_brief=brief_label):
                _p_post, post_e15_payload = self.run_controller('export', '--root', root, '--e15-brief', post_brief)
                self.assertTrue(post_brief.is_file())
                self.assertEqual(pre_report_bytes, (root / 'report.json').read_bytes())
                self.assertEqual(pre_report_md_bytes, (root / 'report.md').read_bytes())
                self.assertEqual(locked_summary_bytes, locked_summary_path.read_bytes())
                self.assertIsNotNone(post_e15_payload)
                self.assertFalse(post_e15_payload['locked_test_untouched_in_state'])
                self.assertTrue(post_e15_payload['zero_touch_locked_test'])
                for forbidden_key in ('report_json', 'report_md', 'tests', 'test_looks', 'locked_test_metric'):
                    self.assertNotIn(forbidden_key, post_e15_payload)
                self.assert_e15_has_zero_locked_test_metrics(post_e15_payload)

                post_brief_text = post_brief.read_text(encoding='utf-8')
                self.assertNotIn('locked_test_metric', post_brief_text)
                for tid in test_ids:
                    self.assertNotIn(tid, post_brief_text)
                    self.assertNotIn(tid, json.dumps(post_e15_payload))
                for sentinel in LOCKED_TEST_SENTINELS:
                    self.assertNotIn(f'{sentinel:.3f}', post_brief_text)
                    self.assertNotIn(f'{sentinel:.4g}', post_brief_text)

        # Normal post-test export writes complete report.json + report.md with legacy fields + locked test results.
        _p_full, full_payload = self.run_controller('export', '--root', root)
        self.assertIn('report_json', full_payload)
        self.assertIn('report_md', full_payload)
        report = read_json(root / 'report.json')
        brief = report['e15_prefreeze_brief']
        self.assertFalse(brief['locked_test_untouched_in_state'])
        self.assert_e15_has_zero_locked_test_metrics(brief)
        # Pre- vs post-test e15_prefreeze_brief differs ONLY in locked_test_untouched_in_state.
        pre_brief_cmp = copy.deepcopy(pre_report['e15_prefreeze_brief'])
        post_brief_cmp = copy.deepcopy(brief)
        pre_brief_cmp.pop('locked_test_untouched_in_state')
        post_brief_cmp.pop('locked_test_untouched_in_state')
        self.assertEqual(pre_brief_cmp, post_brief_cmp)

        cmap = report['contribution_evidence_map']
        item = next(x for x in cmap if x['entry_id'] == 'proposed')
        self.assertEqual('边界感知多尺度模块改善小病灶低对比度漏检', item['claim'])
        self.assertEqual('module', item['claim_type'])
        self.assertEqual('method', item['innovation_axis'])
        self.assertEqual('小病灶低对比度漏检', item['target_failure_mode'])
        self.assertEqual('hard_subgroup', item['target_val_subgroup'])
        self.assertEqual('complete', item['evidence_status'])
        self.assertEqual([runs['proposed']['run_id']], item['run_ids'])

        controls = {c['entry_id']: c for c in item['control_entries']}
        self.assertEqual({'baseline', 'ablation_no_module'}, set(controls))
        self.assertEqual('reference_baseline', controls['baseline']['relation'])
        self.assertEqual('module_ablation', controls['ablation_no_module']['relation'])
        self.assertEqual([runs['baseline']['run_id']], controls['baseline']['run_ids'])
        self.assertEqual([runs['ablation_no_module']['run_id']], controls['ablation_no_module']['run_ids'])

        overall = item['overall_val_metric']
        self.assertEqual('bacc', overall['metric'])
        self.assertAlmostEqual(0.820, overall['entry_mean'], places=6)
        self.assertAlmostEqual(0.700, overall['baseline_mean'], places=6)
        self.assertAlmostEqual(0.120, overall['delta_vs_baseline'], places=6)
        self.assertAlmostEqual(0.760, overall['controls']['ablation_no_module']['control_mean'], places=6)
        self.assertAlmostEqual(0.060, overall['controls']['ablation_no_module']['delta'], places=6)

        subgroup = item['target_subgroup_val_metric']
        self.assertEqual('hard_subgroup', subgroup['subgroup'])
        self.assertAlmostEqual(0.750, subgroup['entry_mean'], places=6)
        self.assertAlmostEqual(0.550, subgroup['baseline_mean'], places=6)
        self.assertAlmostEqual(0.200, subgroup['delta_vs_baseline'], places=6)
        self.assertAlmostEqual(0.620, subgroup['controls']['ablation_no_module']['control_mean'], places=6)
        self.assertAlmostEqual(0.130, subgroup['controls']['ablation_no_module']['delta'], places=6)

        locked = item['locked_test_metric']
        self.assertIsNotNone(locked)
        self.assertAlmostEqual(0.799, locked['entry_mean'], places=6)
        self.assertAlmostEqual(0.666, locked['baseline_mean'], places=6)
        self.assertAlmostEqual(0.133, locked['delta_vs_baseline'], places=6)
        self.assertEqual('hard_subgroup', locked['target_subgroup'])
        self.assertAlmostEqual(0.709, locked['target_subgroup_mean'], places=6)
        self.assertAlmostEqual(0.208, locked['target_subgroup_delta_vs_baseline'], places=6)

        engineering = next(x for x in cmap if x['entry_id'] == 'engineering_prep')
        self.assertEqual('downgraded_engineering', engineering['evidence_status'])
        self.assertIsNotNone(engineering['downgraded_note'])
        self.assertIn('严禁包装为核心算法创新', engineering['downgraded_note'])

        report_md = (root / 'report.md').read_text(encoding='utf-8')
        section5 = report_md.split('## 5. 贡献-证据闭环摘要', 1)[1].split('## 6.', 1)[0]
        self.assertIn('边界感知多尺度模块改善小病灶低对比度漏检', section5)
        self.assertIn('`proposed`', section5)
        self.assertIn(f'`{runs["proposed"]["run_id"]}`', section5)
        self.assertIn('`baseline`(reference_baseline)', section5)
        self.assertIn('`ablation_no_module`(module_ablation)', section5)
        self.assertIn('方法轴 (method)', section5)
        self.assertIn('module', section5)
        self.assertIn('Δ=+0.12', section5)
        self.assertIn('Δ=+0.06', section5)
        self.assertIn('`hard_subgroup`', section5)
        self.assertIn('Δ=+0.2', section5)
        self.assertIn('Δ=+0.13', section5)
        self.assertIn('Δ=+0.133', section5)
        self.assertIn('Δ=+0.208', section5)
        self.assertIn('已降级为常规工程预处理', section5)
        self.assertIn('`downgraded_engineering`', section5)

        # E1.5 metadata remains persisted in the final exported freeze object.
        self.assertEqual('e15-msg-001', report['frozen']['e15_check']['message_id'])
        self.assertEqual(3, report['test_looks'])
        self.assertEqual(3, len(report['tests']))

    def test_contribution_evidence_map_same_metric_alignment_and_missing_subgroup_val_and_test(self) -> None:
        cfg = self.make_config(
            entries=self.module_entries(),
            gates=self.medai_gates_config(),
            study_id='medai-a3-subgroup-alignment',
        )

        # 1. Exact T4-R1 A3 validation cold case:
        # candidate subgroup has ONLY macro_f1=0.84 (no bacc), baseline has bacc=0.55,
        # required ablation has NO subgroup metrics at all.
        state_val_mismatch = {
            'route_revision': 1,
            'valid_entries': {
                'baseline': {
                    'n_seeds': 1, 'run_ids': ['r-base000001'], 'mean': 0.70, 'sd': 0.0, 'route_revision': 1,
                    'subgroups': {'hard_subgroup': {'bacc': {'n_seeds': 1, 'mean': 0.55, 'sd': 0.0}}},
                },
                'proposed': {
                    'n_seeds': 1, 'run_ids': ['r-prop000001'], 'mean': 0.82, 'sd': 0.0, 'route_revision': 1,
                    'subgroups': {'hard_subgroup': {'macro_f1': {'n_seeds': 1, 'mean': 0.84, 'sd': 0.0}}},
                },
                'ablation_no_module': {
                    'n_seeds': 1, 'run_ids': ['r-abla000001'], 'mean': 0.76, 'sd': 0.0, 'route_revision': 1,
                    'subgroups': {},
                },
            },
            'tests': [],
        }
        cmap_val = medai_gates.build_contribution_evidence_map(cfg, state_val_mismatch, [], include_locked_test=False)
        item = next(x for x in cmap_val if x['entry_id'] == 'proposed')
        sv = item['target_subgroup_val_metric']
        self.assertEqual('bacc', sv['metric'])
        self.assertIsNone(sv['entry_mean'])
        self.assertIsNone(sv['delta_vs_baseline'])
        self.assertEqual({'macro_f1': 0.84}, sv['entry_other_metrics'])
        self.assertFalse(sv['subgroup_evidence_complete'])
        self.assertTrue(any('proposed' in m and 'macro_f1' in m for m in sv['missing_comparators']), sv['missing_comparators'])
        self.assertTrue(any('ablation_no_module' in m for m in sv['missing_comparators']), sv['missing_comparators'])
        self.assertEqual('incomplete_missing_subgroup_metrics', item['evidence_status'])

        md_val = '\n'.join(medai_gates.render_contribution_evidence_markdown(cmap_val, 'bacc', include_locked_test=False))
        self.assertNotIn('+0.29', md_val)
        self.assertIn('macro_f1=0.84', md_val)
        self.assertIn('缺失同名主指标', md_val)
        self.assertIn('incomplete_missing_subgroup_metrics', md_val)

        # 2. Validation partial missing comparator: candidate & baseline have bacc, required ablation lacks bacc.
        state_val_missing_ablation = copy.deepcopy(state_val_mismatch)
        state_val_missing_ablation['valid_entries']['proposed']['subgroups']['hard_subgroup'] = {
            'bacc': {'n_seeds': 1, 'mean': 0.75, 'sd': 0.0},
        }
        cmap_val2 = medai_gates.build_contribution_evidence_map(cfg, state_val_missing_ablation, [], include_locked_test=False)
        item2 = next(x for x in cmap_val2 if x['entry_id'] == 'proposed')
        sv2 = item2['target_subgroup_val_metric']
        self.assertAlmostEqual(0.20, sv2['delta_vs_baseline'], places=6)
        self.assertNotIn('ablation_no_module', sv2['controls'])
        self.assertFalse(sv2['subgroup_evidence_complete'])
        self.assertTrue(any('ablation_no_module' in m for m in sv2['missing_comparators']))
        self.assertEqual('incomplete_missing_subgroup_metrics', item2['evidence_status'])

        # 3. Locked-test subgroup mismatch & missing comparator regression:
        # Validation is 100% complete across all comparators, while locked test has mismatched/missing subgroup metrics.
        state_complete_val_bad_test = copy.deepcopy(state_val_missing_ablation)
        state_complete_val_bad_test['valid_entries']['ablation_no_module']['subgroups'] = {
            'hard_subgroup': {'bacc': {'n_seeds': 1, 'mean': 0.62, 'sd': 0.0}},
        }
        state_complete_val_bad_test['frozen'] = {'freeze_id': 'f-test0001', 'entries': ['baseline', 'proposed', 'ablation_no_module']}
        state_complete_val_bad_test['tests'] = [
            {
                'test_id': 't-00000001', 'entry': 'baseline', 'route_revision': 1, 'freeze_id': 'f-test0001',
                'status': 'completed', 'error': None,
                'summary': {
                    'n_seeds': 1, 'mean': 0.666, 'sd': 0.0,
                    'subgroups': {'hard_subgroup': {'bacc': {'n_seeds': 1, 'mean': 0.501, 'sd': 0.0}}},
                },
            },
            {
                'test_id': 't-00000002', 'entry': 'proposed', 'route_revision': 1, 'freeze_id': 'f-test0001',
                'status': 'completed', 'error': None,
                'summary': {
                    'n_seeds': 1, 'mean': 0.799, 'sd': 0.0,
                    # Mismatched metric on locked test: only macro_f1, no bacc!
                    'subgroups': {'hard_subgroup': {'macro_f1': {'n_seeds': 1, 'mean': 0.888, 'sd': 0.0}}},
                },
            },
            {
                'test_id': 't-00000003', 'entry': 'ablation_no_module', 'route_revision': 1, 'freeze_id': 'f-test0001',
                'status': 'completed', 'error': None,
                'summary': {
                    'n_seeds': 1, 'mean': 0.706, 'sd': 0.0,
                    'subgroups': {},
                },
            },
        ]

        # Validation-only map (used by E1.5) stays complete and 100% blind to locked test status!
        cmap_val_only = medai_gates.build_contribution_evidence_map(
            cfg, state_complete_val_bad_test, [], include_locked_test=False,
        )
        self.assertEqual('complete', cmap_val_only[0]['evidence_status'])

        # Full map (with locked test) catches locked-test metric mismatch & missing ablation subgroup cleanly.
        cmap_full = medai_gates.build_contribution_evidence_map(
            cfg, state_complete_val_bad_test, [], include_locked_test=True,
        )
        lt = cmap_full[0]['locked_test_metric']
        self.assertIsNone(lt['target_subgroup_mean'])
        self.assertIsNone(lt['target_subgroup_delta_vs_baseline'])
        self.assertEqual({'macro_f1': 0.888}, lt['target_subgroup_other_metrics'])
        self.assertFalse(lt['subgroup_evidence_complete'])
        self.assertTrue(any('proposed' in m for m in lt['missing_subgroup_comparators']))
        self.assertTrue(any('ablation_no_module' in m for m in lt['missing_subgroup_comparators']))
        self.assertEqual('incomplete_missing_test_subgroup_metrics', cmap_full[0]['evidence_status'])

        # Also test locked test where candidate & baseline have bacc, ONLY ablation lacks bacc on locked test.
        state_complete_val_bad_test['tests'][1]['summary']['subgroups']['hard_subgroup'] = {
            'bacc': {'n_seeds': 1, 'mean': 0.709, 'sd': 0.0},
        }
        cmap_full2 = medai_gates.build_contribution_evidence_map(
            cfg, state_complete_val_bad_test, [], include_locked_test=True,
        )
        lt2 = cmap_full2[0]['locked_test_metric']
        self.assertAlmostEqual(0.208, lt2['target_subgroup_delta_vs_baseline'], places=6)
        self.assertFalse(lt2['subgroup_evidence_complete'])
        self.assertTrue(any('ablation_no_module' in m for m in lt2['missing_subgroup_comparators']))
        self.assertEqual('incomplete_missing_test_subgroup_metrics', cmap_full2[0]['evidence_status'])


if __name__ == '__main__':
    unittest.main()
