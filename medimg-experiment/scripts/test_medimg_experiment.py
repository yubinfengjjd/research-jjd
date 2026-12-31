"""Comprehensive regression tests for lightweight medimg-experiment (v3)."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import pytest

pytestmark = pytest.mark.slow

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_ROOT / 'scripts'
SYNTH_DIR = SKILL_ROOT / 'assets' / 'synthetic'
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_package
import colab_bridge
from medexp import study
from medexp.common import GateError, load_state, read_json, write_json
from medexp.process import get_process_create_token


def _make_config(project_root: Path, code_dir: Path, data_dir: Path, plan_path: Path,
                 inject_leak: bool = False, max_routes: int = 3, max_seconds: int = 600) -> dict:
    audit_cmd = ['{python}', 'audit_split.py', '--output', '{output}']
    if inject_leak:
        audit_cmd.append('--inject-leak')
    return {
        'schema_version': 3,
        'study_id': 'oct-bacc-demo',
        'task': 'multiclass_classification',
        'hypothesis': 'v1: baseline vs proposed_v1 on 3-class BACC',
        'plan_path': str(plan_path),
        'project_root': str(project_root),
        'code_dir': str(code_dir),
        'primary_metric': {'name': 'bacc', 'direction': 'higher', 'target': 0.85},
        'secondary_metrics': [{'name': 'macro_f1', 'direction': 'higher'}],
        'data': {
            'paths': [str(data_dir)],
            'group_unit': 'patient_id',
            'labels_source': 'synthetic clinical reference',
            'split_reference': 'patient-level fixed split 60/20/20',
        },
        'split_audit': {'command': audit_cmd, 'timeout_seconds': 30},
        'test': {
            'policy': 'locked',
            'reference': 'held-out 20 synthetic patients',
            'command': ['{python}', 'evaluate_test.py', '--run-dir', '{run_dir}', '--output', '{output}'],
            'timeout_seconds': 60,
        },
        'reference': 'baseline',
        'entries': [
            {
                'id': 'baseline',
                'role': 'baseline',
                'description': 'Strong reference baseline',
                'command': ['{python}', 'train.py', '--model', 'baseline', '--seed', '{seed}', '--output-dir', '{output_dir}'],
            },
            {
                'id': 'proposed_v1',
                'role': 'proposed',
                'description': 'Initial proposed architecture v1',
                'screening_command': ['{python}', 'train.py', '--model', 'proposed_v1', '--epochs', '3', '--seed', '{seed}', '--output-dir', '{output_dir}'],
                'command': ['{python}', 'train.py', '--model', 'proposed_v1', '--epochs', '10', '--seed', '{seed}', '--output-dir', '{output_dir}'],
            },
        ],
        'seeds': [0, 1, 2],
        'budgets': {
            'max_training_seconds': max_seconds,
            'run_timeout_seconds': 60,
            'max_routes': max_routes,
            'deadline_utc': None,
        },
        'environment': {
            'python': sys.executable,
            'device': 'cpu',
            'inherit_cache': True,
        },
        'ci': None,
    }


class TestMedimgExperimentV3(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='medexp-v3-test-'))
        self.project = self.tmp / 'project'
        self.data = self.tmp / 'readonly_data'
        self.code = self.project / '01_analysis' / 'src'
        self.study_root = self.project / '01_analysis' / 'oct-bacc-demo'
        self.data.mkdir(parents=True)
        (self.data / 'meta.txt').write_text('readonly\n', encoding='utf-8')
        shutil.copytree(SYNTH_DIR, self.code)

        (self.project / '00_plan').mkdir(parents=True)
        self.plan = self.project / '00_plan' / 'project-plan.md'
        self.plan.write_text('# 研究计划 v1\n\n## 3. 方法路线\n\n初始采用 proposed_v1 方案。\n', encoding='utf-8')
        (self.project / 'PROJECT.md').write_text(
            '# Demo Project\n\n'
            '| # | 阶段 | 技能 | 状态 |\n'
            '|---|---|---|---|\n'
            '| 0 | 入口检查 | medpaper-pipeline | 已确认 |\n'
            '| 1 | 图表规划 | medfig-plan | 已确认 |\n\n'
            '## 变更记录\n',
            encoding='utf-8',
        )

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_package_check_passes(self):
        res = check_package.check(SKILL_ROOT)
        self.assertTrue(res['valid'])
        self.assertEqual(res['schema_version'], 3)

    def test_split_leakage_blocks_audit_and_run(self):
        cfg_path = self.tmp / 'cfg_leak.json'
        write_json(cfg_path, _make_config(self.project, self.code, self.data, self.plan, inject_leak=True))
        study.init(self.study_root, cfg_path, authorization='test auth')

        # Cannot train before audit passes
        with self.assertRaises(GateError):
            study.run_entry(self.study_root, 'baseline', 0)

        # Leak must be caught by audit
        with self.assertRaises(GateError) as ctx:
            study.audit(self.study_root)
        self.assertIn('泄漏', str(ctx.exception))

    def test_full_coevolution_workflow_and_clean_plan_convergence(self):
        cfg_path = self.tmp / 'cfg.json'
        write_json(cfg_path, _make_config(self.project, self.code, self.data, self.plan))

        st = study.init(self.study_root, cfg_path, authorization='通宵 3 轮探索，不碰测试集')
        self.assertEqual(st['status'], 'initialized')

        aud = study.audit(self.study_root)
        self.assertTrue(aud['passed'])
        self.assertEqual(aud['summary']['val']['n_groups'], 20)

        # Run baseline across 3 seeds (multi-class BACC, no mean_per_case/binary_auroc block!)
        for seed in (0, 1, 2):
            rec = study.run_entry(self.study_root, 'baseline', seed, phase='formal')
            self.assertEqual(rec['status'], 'completed')
            self.assertIn('bacc', rec['metrics'])
            self.assertIn('macro_f1', rec['metrics'])

        # Run screening on proposed_v1 + simulate one failed run (must NOT deadlock the study)
        scr = study.run_entry(self.study_root, 'proposed_v1', 0, phase='screening')
        self.assertEqual(scr['status'], 'completed')

        fail_cmd = self.tmp / 'fail_cmd.json'
        write_json(fail_cmd, ['{python}', 'train.py', '--model', 'proposed_v1', '--seed', '{seed}', '--fail'])
        failed = study.run_entry(self.study_root, 'proposed_v1', 0, phase='screening', command_json=fail_cmd)
        self.assertEqual(failed['status'], 'failed')
        self.assertIn('非零退出', failed['error'])

        # Simulate external author edit directly on 00_plan/project-plan.md (NO hash lockout!)
        self.plan.write_text('# 研究计划 v1（作者手改补充）\n\n## 3. 方法路线\n\n作者补充备注。\n', encoding='utf-8')

        # Revise route v1 -> v2: replace proposed_v1 with proposed_v2 + add ablation_no_aux
        entries_v2 = self.tmp / 'entries_v2.json'
        write_json(entries_v2, [
            {
                'id': 'baseline',
                'role': 'baseline',
                'description': 'Strong reference baseline',
                'command': ['{python}', 'train.py', '--model', 'baseline', '--seed', '{seed}', '--output-dir', '{output_dir}'],
            },
            {
                'id': 'proposed_v2',
                'role': 'proposed',
                'description': 'Multi-scale fusion route v2',
                'command': ['{python}', 'train.py', '--model', 'proposed_v2', '--seed', '{seed}', '--output-dir', '{output_dir}'],
            },
            {
                'id': 'ablation_no_aux',
                'role': 'ablation',
                'description': 'Ablation removing auxiliary branch',
                'command': ['{python}', 'train.py', '--model', 'ablation_no_aux', '--seed', '{seed}', '--output-dir', '{output_dir}'],
            },
        ])
        plan_v2 = self.tmp / 'plan_v2.md'
        plan_v2.write_text('# 研究计划 v2\n\n## 3. 方法路线\n\n采用 proposed_v2 与 ablation_no_aux。\n', encoding='utf-8')

        rev = study.revise_route(
            self.study_root,
            summary='v1 低于基线，切换为 proposed_v2 并新增消融',
            entries_json=entries_v2,
            hypothesis='v2: multi-scale fusion outperforms baseline on 3-class BACC',
            plan_file=plan_v2,
        )
        self.assertEqual(rev['state']['route_revision'], 2)
        # Baseline automatically reused!
        self.assertIn('baseline', rev['route']['reused_entries'])
        self.assertIn('baseline', rev['state']['valid_entries'])
        self.assertNotIn('proposed_v1', rev['state']['valid_entries'])

        # 00_plan/ must stay completely clean: only project-plan.md, no drafts, no JSON/details junk!
        plan_files = [p.name for p in (self.project / '00_plan').iterdir()]
        self.assertEqual(plan_files, ['project-plan.md'])
        active_plan_text = self.plan.read_text(encoding='utf-8')
        self.assertIn('proposed_v2', active_plan_text)
        self.assertNotIn('<details>', active_plan_text)
        self.assertNotIn('```json', active_plan_text)
        # Previous human-edited v1 plan archived safely!
        archived_prev = Path(rev['route']['plan_sync']['archived_previous'])
        self.assertTrue(archived_prev.is_file())
        self.assertIn('作者手改补充', archived_prev.read_text(encoding='utf-8'))

        # Run proposed_v2 and ablation_no_aux across 3 seeds
        for eid in ('proposed_v2', 'ablation_no_aux'):
            for seed in (0, 1, 2):
                rec = study.run_entry(self.study_root, eid, seed, phase='formal')
                self.assertEqual(rec['status'], 'completed')

        # Locked test MUST be blocked before pretest-check & freeze
        with self.assertRaises(GateError):
            study.run_test(self.study_root, 'proposed_v2')

        # Freeze MUST be blocked before pretest-check pass
        with self.assertRaises(GateError):
            study.freeze(self.study_root, ['baseline', 'proposed_v2'], 'author approves')

        # Block verdict still blocks freeze
        study.pretest_check(self.study_root, 'independent-reviewer', 'block', 'found minor issue')
        with self.assertRaises(GateError):
            study.freeze(self.study_root, ['baseline', 'proposed_v2'], 'author approves')

        # Pass verdict (bound to live snapshot) allows freeze
        snap_v2 = study.snapshot(self.study_root)
        study.pretest_check(self.study_root, 'independent-reviewer', 'pass',
                            'verified no test leak, split_hash matches, code aligns with v2',
                            ['train.py', 'audit_split.py', 'evaluate_test.py'],
                            expect_snapshot_digest=snap_v2['snapshot_digest'],
                            qa_message_id='qa-v2-001')
        frz = study.freeze(self.study_root, ['baseline', 'proposed_v2', 'ablation_no_aux'],
                           '作者审阅报告后选定 v2 为最终路线')
        self.assertEqual(frz['route_revision'], 2)

        # Further exploration/revision MUST be blocked after freeze
        with self.assertRaises(GateError):
            study.run_entry(self.study_root, 'proposed_v2', 99)
        with self.assertRaises(GateError):
            study.revise_route(self.study_root, summary='should fail after freeze')

        # Run locked test for ALL frozen entries before finalization
        t_base = study.run_test(self.study_root, 'baseline')
        t_prop = study.run_test(self.study_root, 'proposed_v2')
        t_abla = study.run_test(self.study_root, 'ablation_no_aux')
        self.assertIsNone(t_base['error'])
        self.assertIsNone(t_prop['error'])
        self.assertIsNone(t_abla['error'])
        self.assertGreater(t_prop['summary']['mean'], t_base['summary']['mean'])

        # Duplicate test on same entry blocked
        with self.assertRaises(GateError):
            study.run_test(self.study_root, 'proposed_v2')

        # Finalize with clean single-route final plan
        final_plan = self.tmp / 'final_plan.md'
        final_plan.write_text('# 最终定稿研究计划（v2 唯一路线）\n\n仅保留最终选定的 proposed_v2 方案与冻结实证结果。\n', encoding='utf-8')
        fin = study.finalize_study(self.study_root, plan_file=final_plan)
        self.assertEqual(fin['status'], 'finalized')
        self.assertEqual([p.name for p in (self.project / '00_plan').iterdir()], ['project-plan.md'])
        self.assertIn('v2 唯一路线', self.plan.read_text(encoding='utf-8'))

        # Downstream previously completed stage marked 需返工, stage 0 untouched
        proj_md = (self.project / 'PROJECT.md').read_text(encoding='utf-8')
        self.assertIn('| 0 | 入口检查 | medpaper-pipeline | 已确认 |', proj_md)
        self.assertIn('| 1 | 图表规划 | medfig-plan | 需返工 |', proj_md)

        # Report generated cleanly
        rep_md = Path(fin['report']['report_md']).read_text(encoding='utf-8')
        self.assertIn('proposed_v2', rep_md)
        self.assertIn('锁定测试集结果', rep_md)
        rep_json = read_json(Path(fin['report']['report_json']))
        self.assertEqual(rep_json['test_looks'], 3)

    def test_max_routes_ceiling_and_cli_smoke(self):
        cfg_path = self.tmp / 'cfg_limit.json'
        write_json(cfg_path, _make_config(self.project, self.code, self.data, self.plan, max_routes=2))
        ctrl = SCRIPTS_DIR / 'controller.py'
        r = subprocess.run(
            [sys.executable, '-X', 'utf8', str(ctrl), 'init', '--root', str(self.study_root), '--config', str(cfg_path)],
            capture_output=True, text=True, encoding='utf-8',
        )
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        study.audit(self.study_root)
        study.revise_route(self.study_root, summary='route 2')
        with self.assertRaises(GateError) as ctx:
            study.revise_route(self.study_root, summary='route 3 exceeds ceiling')
        self.assertIn('上限', str(ctx.exception))


def _dead_pid() -> int:
    """Spawn a short-lived Python process and wait for exit to obtain a confirmed-dead PID."""
    p = subprocess.Popen(
        [sys.executable, '-X', 'utf8', '-c', 'pass'],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    p.wait(timeout=15)
    return p.pid


def _git(cwd: Path, *args: str) -> None:
    r = subprocess.run(
        ['git', '-C', str(cwd), *args],
        capture_output=True, text=True, encoding='utf-8',
        check=False,
    )
    if r.returncode != 0:
        raise AssertionError(f'git {args} failed: {r.stderr}\n{r.stdout}')


class TestLockedTestGuardrailsAndSnapshotParity(unittest.TestCase):
    """Regression suite for [T-BLOCKER 3]: locked-test concurrency, crash reconciliation,
    and cryptographic snapshot parity across pretest-check -> freeze -> test."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='medexp-lock-test-'))
        self.project = self.tmp / 'project'
        self.data = self.tmp / 'readonly_data'
        self.code = self.project / '01_analysis' / 'src'
        self.study_root = self.project / '01_analysis' / 'lock-study'
        self.counter_file = self.tmp / 'test_exec_counter.log'
        self.data.mkdir(parents=True)
        shutil.copytree(SYNTH_DIR, self.code)

        # Create an external split file on disk and point audit_split.py to read it so
        # tests can tamper with the split file without editing code_dir.
        self.split_file = self.data / 'splits.json'
        sys.path.insert(0, str(SYNTH_DIR))
        try:
            import synth_data
            splits_payload = {
                'group_unit': 'patient_id',
                'splits': {
                    name: {'group_ids': list(ids), 'class_counts': synth_data.class_counts(name)}
                    for name, ids in synth_data.SPLITS.items()
                },
            }
        finally:
            if str(SYNTH_DIR) in sys.path:
                sys.path.remove(str(SYNTH_DIR))
        write_json(self.split_file, splits_payload)

        # Replace audit_split.py with one that reads the external split file on disk.
        (self.code / 'audit_split.py').write_text(
            'import argparse, json\n'
            'from pathlib import Path\n'
            'p = argparse.ArgumentParser()\n'
            'p.add_argument("--output", required=True)\n'
            'p.add_argument("--split-file", required=True)\n'
            'args = p.parse_args()\n'
            'data = json.loads(Path(args.split_file).read_text(encoding="utf-8"))\n'
            'out = Path(args.output)\n'
            'out.parent.mkdir(parents=True, exist_ok=True)\n'
            'out.write_text(json.dumps(data, indent=2) + "\\n", encoding="utf-8")\n',
            encoding='utf-8',
        )

        # Instrument evaluate_test.py to count every spawned execution and optionally sleep.
        (self.code / 'evaluate_test.py').write_text(
            'import argparse, json, os, time\n'
            'from pathlib import Path\n'
            'from synth_data import simulate_eval\n'
            'p = argparse.ArgumentParser()\n'
            'p.add_argument("--run-dir", required=True)\n'
            'p.add_argument("--output", required=True)\n'
            'p.add_argument("--counter-file", required=True)\n'
            'p.add_argument("--sleep-seconds", type=float, default=0.0)\n'
            'args = p.parse_args()\n'
            'with Path(args.counter_file).open("a", encoding="utf-8") as cf:\n'
            '    cf.write(f"{os.getpid()}\\n")\n'
            '    cf.flush()\n'
            'if args.sleep_seconds > 0:\n'
            '    time.sleep(args.sleep_seconds)\n'
            'ckpt = json.loads((Path(args.run_dir) / "model.json").read_text(encoding="utf-8"))\n'
            'res = simulate_eval(ckpt["model"], "test", int(ckpt["seed"]))\n'
            'out_dir = Path(args.output)\n'
            'out_dir.mkdir(parents=True, exist_ok=True)\n'
            'with (out_dir / "cases.jsonl").open("w", encoding="utf-8", newline="\\n") as fh:\n'
            '    for row in res["cases"]:\n'
            '        fh.write(json.dumps(row) + "\\n")\n'
            'payload = {"metrics": {"bacc": res["bacc"], "macro_f1": res["macro_f1"]}}\n'
            '(out_dir / "result.json").write_text(json.dumps(payload, indent=2) + "\\n", encoding="utf-8")\n',
            encoding='utf-8',
        )

        (self.project / '00_plan').mkdir(parents=True)
        self.plan = self.project / '00_plan' / 'project-plan.md'
        self.plan.write_text('# 研究计划 v1\n\n## 3. 方法路线\n\nbaseline vs proposed_v1\n', encoding='utf-8')
        (self.project / 'PROJECT.md').write_text('# Lock Test Project\n\n## 变更记录\n', encoding='utf-8')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _exec_count(self) -> int:
        if not self.counter_file.is_file():
            return 0
        return len([ln for ln in self.counter_file.read_text(encoding='utf-8').splitlines() if ln.strip()])

    def _init_git_project(self) -> None:
        _git(self.project, 'init')
        _git(self.project, 'config', 'user.email', 'test@example.com')
        _git(self.project, 'config', 'user.name', 'Test User')
        _git(self.project, 'add', '.')
        _git(self.project, 'commit', '-m', 'initial commit')

    def _bootstrap_study(self, *, use_git: bool = False, sleep_seconds: float = 0.0,
                         do_pretest: bool = True, do_freeze: bool = True) -> dict:
        if use_git:
            self._init_git_project()
        cfg = _make_config(self.project, self.code, self.data, self.plan)
        cfg['study_id'] = 'lock-study'
        cfg['seeds'] = [0]
        cfg['data']['split_reference'] = str(self.split_file)
        cfg['split_audit']['command'] = [
            '{python}', 'audit_split.py', '--output', '{output}', '--split-file', str(self.split_file),
        ]
        cfg['test']['command'] = [
            '{python}', 'evaluate_test.py',
            '--run-dir', '{run_dir}',
            '--output', '{output}',
            '--counter-file', str(self.counter_file),
            '--sleep-seconds', str(sleep_seconds),
        ]
        cfg_path = self.tmp / 'study-config.json'
        write_json(cfg_path, cfg)

        study.init(self.study_root, cfg_path, authorization='automated test')
        study.audit(self.study_root)
        study.run_entry(self.study_root, 'baseline', 0, phase='formal')
        study.run_entry(self.study_root, 'proposed_v1', 0, phase='formal')

        if do_pretest:
            snap = study.snapshot(self.study_root)
            study.pretest_check(
                self.study_root, 'independent-reviewer', 'pass',
                'verified splits, code, and configs',
                ['train.py', 'audit_split.py', 'evaluate_test.py'],
                expect_snapshot_digest=snap['snapshot_digest'],
                qa_message_id='qa-bootstrap-001',
            )
        if do_freeze:
            study.freeze(self.study_root, ['baseline', 'proposed_v1'], 'author freezes v1')
        return load_state(self.study_root)

    # ------------------------------------------------------------------
    # (a) Concurrent locked-test race: threads AND subprocesses
    # ------------------------------------------------------------------

    def test_concurrent_locked_test_race_threads_executes_once(self):
        self._bootstrap_study(sleep_seconds=0.6)
        barrier = threading.Barrier(2)
        results: list[tuple[str, object]] = []
        res_lock = threading.Lock()

        def worker():
            barrier.wait()
            try:
                rec = study.run_test(self.study_root, 'baseline')
                with res_lock:
                    results.append(('ok', rec))
            except GateError as exc:
                with res_lock:
                    results.append(('err', str(exc)))

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        self.assertEqual(len(results), 2)
        ok_res = [r for kind, r in results if kind == 'ok']
        err_res = [r for kind, r in results if kind == 'err']
        self.assertEqual(len(ok_res), 1, f'Expected 1 winner, got: {results}')
        self.assertEqual(len(err_res), 1, f'Expected 1 loser, got: {results}')
        self.assertTrue(
            ('in_flight' in err_res[0]) or ('已完成锁定测试' in err_res[0]),
            f'Unexpected loser message: {err_res[0]}',
        )
        self.assertEqual(self._exec_count(), 1, 'Locked test command must execute strictly once')
        st = load_state(self.study_root)
        self.assertEqual(st['test_looks'], 1)
        self.assertEqual(len(st['tests']), 1)
        self.assertEqual(st['tests'][0]['status'], 'completed')

    def test_concurrent_locked_test_race_subprocesses_executes_once(self):
        self._bootstrap_study(sleep_seconds=0.8)
        ctrl = SCRIPTS_DIR / 'controller.py'
        cmd = [sys.executable, '-X', 'utf8', str(ctrl), 'test', '--root', str(self.study_root), '--entry', 'baseline']
        p1 = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')
        p2 = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8')
        out1, err1 = p1.communicate(timeout=30)
        out2, err2 = p2.communicate(timeout=30)

        codes = sorted([p1.returncode, p2.returncode])
        self.assertEqual(codes, [0, 1], f'Expected one 0 and one 1; p1=({p1.returncode},{out1},{err1}) p2=({p2.returncode},{out2},{err2})')
        loser_out = out1 if p1.returncode != 0 else out2
        self.assertTrue(
            ('in_flight' in loser_out) or ('已完成锁定测试' in loser_out),
            f'Unexpected loser output: {loser_out}',
        )
        self.assertEqual(self._exec_count(), 1, 'Locked test command must execute strictly once across processes')
        st = load_state(self.study_root)
        self.assertEqual(st['test_looks'], 1)
        self.assertEqual(len(st['tests']), 1)
        self.assertEqual(st['tests'][0]['status'], 'completed')

    # ------------------------------------------------------------------
    # (b) Crash / interrupted in-flight test state & reconciliation
    # ------------------------------------------------------------------

    def _inject_in_flight_record(self, entry_id: str, pid: int, *, host: str | None = None,
                                 create_dir: bool = True, create_run_subdirs: bool = True,
                                 landed_file: str | None = None, spawned: bool | None = True,
                                 proc_create_token: str | None = 'synthetic-old-create-token',
                                 phase: str = 'spawned') -> tuple[str, Path]:
        st = load_state(self.study_root)
        frozen = st['frozen']
        run_ids = frozen['run_ids_by_entry'][entry_id]
        test_id = f't-orphan-{entry_id}'
        test_dir = self.study_root / 'tests' / test_id
        if create_dir:
            test_dir.mkdir(parents=True, exist_ok=True)
            if create_run_subdirs:
                for rid in run_ids:
                    (test_dir / rid).mkdir(parents=True, exist_ok=True)
            if landed_file:
                (test_dir / run_ids[0]).mkdir(parents=True, exist_ok=True)
                target = test_dir / run_ids[0] / landed_file
                target.write_text('{"metrics": {"bacc": 0.91}}\n', encoding='utf-8')
        rec = {
            'test_id': test_id,
            'attempt_id': f'att-{test_id}',
            'freeze_id': frozen['freeze_id'],
            'entry': entry_id,
            'route_revision': frozen['route_revision'],
            'look_number': st.get('test_looks', 0) + 1,
            'status': 'in_flight',
            'phase': phase,
            'spawned': spawned,
            'quota_consumed': bool(spawned),
            'pid': pid,
            'proc_create_token': proc_create_token,
            'child_pid': None,
            'child_proc_create_token': None,
            'host': host,
            'remote_run_id': None,
            'started_at': '2026-01-01T00:00:00+00:00',
            'spawned_at': '2026-01-01T00:00:01+00:00' if spawned else None,
            'finished_at': None,
            'time': '2026-01-01T00:00:00+00:00',
            'rationale': 'simulated crash',
            'test_dir': str(test_dir),
            'expected_run_ids': list(run_ids),
            'expected_output_paths': [str(test_dir / rid / 'result.json') for rid in run_ids],
            'expected_cases_paths': [str(test_dir / rid / 'cases.jsonl') for rid in run_ids],
            'snapshot_digest': frozen['snapshot']['snapshot_digest'],
            'exit_codes': {},
            'landed_outputs': [],
            'summary': None,
            'error': None,
            'reconciliation': None,
        }
        st['test_looks'] = rec['look_number']
        st['tests'].append(rec)
        if create_dir:
            write_json(test_dir / 'summary.json', rec)
        write_json(self.study_root / 'state.json', st)
        return test_id, test_dir

    def test_in_flight_live_pid_blocks_test_and_reconcile_fail_closed(self):
        self._bootstrap_study()
        sleeper = subprocess.Popen(
            [sys.executable, '-X', 'utf8', '-c', 'import time; time.sleep(30)'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            tok = get_process_create_token(sleeper.pid)
            self.assertIsNotNone(tok)
            test_id, _ = self._inject_in_flight_record('baseline', sleeper.pid, proc_create_token=tok)

            st_info = study.status(self.study_root)
            self.assertEqual(len(st_info['in_flight_tests']), 1)
            self.assertEqual(st_info['in_flight_tests'][0]['pid_liveness'], 'alive')
            self.assertFalse(st_info['needs_reconciliation'])

            with self.assertRaises(GateError) as ctx:
                study.run_test(self.study_root, 'baseline')
            self.assertIn('in_flight', str(ctx.exception))
            self.assertEqual(self._exec_count(), 0)

            with self.assertRaises(GateError) as ctx:
                study.reconcile_test(self.study_root, entry_id='baseline')
            self.assertIn('仍在运行', str(ctx.exception))

            with self.assertRaises(GateError) as ctx:
                study.finalize_study(self.study_root)
            self.assertIn('in_flight', str(ctx.exception))

            # Record remains untouched in_flight
            rec = load_state(self.study_root)['tests'][0]
            self.assertEqual(rec['test_id'], test_id)
            self.assertEqual(rec['status'], 'in_flight')
        finally:
            sleeper.terminate()
            sleeper.wait(timeout=10)

    def test_in_flight_unverifiable_host_fails_closed(self):
        self._bootstrap_study()
        self._inject_in_flight_record('baseline', _dead_pid(), host='remote-unverifiable-host.invalid')

        with self.assertRaises(GateError) as ctx:
            study.run_test(self.study_root, 'baseline')
        self.assertIn('fail-closed', str(ctx.exception))

        with self.assertRaises(GateError) as ctx:
            study.reconcile_test(self.study_root, entry_id='baseline')
        self.assertIn('fail-closed', str(ctx.exception))
        self.assertEqual(self._exec_count(), 0)

    def test_in_flight_dead_with_landed_outputs_consumes_attempt_no_rerun(self):
        self._bootstrap_study()
        dead = _dead_pid()
        self._inject_in_flight_record('baseline', dead, create_dir=True, landed_file='result.json')

        st_info = study.status(self.study_root)
        self.assertTrue(st_info['needs_reconciliation'])
        self.assertEqual(st_info['in_flight_tests'][0]['pid_liveness'], 'dead')

        # Subsequent test is blocked before reconciliation
        with self.assertRaises(GateError) as ctx:
            study.run_test(self.study_root, 'baseline')
        self.assertIn('reconcile-test', str(ctx.exception))
        self.assertEqual(self._exec_count(), 0)

        # Reconcile detects landed output -> reconciled_consumed (allows_rerun=False)
        res = study.reconcile_test(self.study_root, entry_id='baseline', reason='process crashed mid-eval')
        self.assertFalse(res['allows_rerun'])
        self.assertEqual(res['test_record']['status'], 'reconciled_consumed')
        self.assertTrue(Path(res['audit_path']).is_file())
        self.assertTrue(res['test_record']['landed_outputs'])

        # Subsequent test remains permanently blocked!
        with self.assertRaises(GateError) as ctx:
            study.run_test(self.study_root, 'baseline')
        self.assertIn('reconciled_consumed', str(ctx.exception))
        self.assertEqual(self._exec_count(), 0)

    def test_in_flight_dead_missing_test_dir_fails_closed_as_consumed(self):
        self._bootstrap_study()
        self._inject_in_flight_record('baseline', _dead_pid(), create_dir=False)

        res = study.reconcile_test(self.study_root, entry_id='baseline')
        self.assertFalse(res['allows_rerun'])
        self.assertEqual(res['test_record']['status'], 'reconciled_consumed')
        self.assertEqual(res['test_record']['reconciliation']['outcome'], 'consumed_missing_test_dir')

        with self.assertRaises(GateError):
            study.run_test(self.study_root, 'baseline')
        self.assertEqual(self._exec_count(), 0)

    def test_in_flight_dead_pre_spawn_zero_outputs_reconciles_and_allows_explicit_rerun(self):
        self._bootstrap_study()
        dead = _dead_pid()
        # Provable pre-spawn abort: spawned=False, phase='pre_spawn', zero subdirs/logs/outputs/remote handles.
        test_id, _ = self._inject_in_flight_record(
            'baseline', dead, create_dir=True, create_run_subdirs=False,
            landed_file=None, spawned=False, phase='pre_spawn',
        )

        # Blocked before explicit reconciliation
        with self.assertRaises(GateError):
            study.run_test(self.study_root, 'baseline')
        self.assertEqual(self._exec_count(), 0)

        # Reconcile via CLI to also verify controller.py reconcile-test subcommand
        ctrl = SCRIPTS_DIR / 'controller.py'
        r = subprocess.run(
            [sys.executable, '-X', 'utf8', str(ctrl), 'reconcile-test',
             '--root', str(self.study_root), '--test-id', test_id, '--reason', 'crash before spawn'],
            capture_output=True, text=True, encoding='utf-8',
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        payload = json.loads(r.stdout)
        self.assertTrue(payload['allows_rerun'])
        self.assertFalse(payload['quota_consumed'])
        self.assertEqual(payload['test_record']['status'], 'reconciled_aborted')
        self.assertTrue(Path(payload['audit_path']).is_file())

        # Now explicit rerun succeeds cleanly and preserves append-only audit history
        rec = study.run_test(self.study_root, 'baseline')
        self.assertEqual(rec['status'], 'completed')
        self.assertIsNone(rec['error'])
        self.assertEqual(self._exec_count(), 1)
        tests = load_state(self.study_root)['tests']
        self.assertEqual([t['status'] for t in tests], ['reconciled_aborted', 'completed'])

    # ------------------------------------------------------------------
    # (c) Post-pretest-check tamper rejection at freeze
    # ------------------------------------------------------------------

    def test_freeze_rejects_code_tamper_non_git_and_git(self):
        # 1. Non-git code tamper
        self._bootstrap_study(use_git=False, do_pretest=True, do_freeze=False)
        with (self.code / 'evaluate_test.py').open('a', encoding='utf-8') as fh:
            fh.write('\n# tampered after pretest-check\n')
        with self.assertRaises(GateError) as ctx:
            study.freeze(self.study_root, ['baseline'], 'freeze attempt')
        self.assertIn('code_identity', str(ctx.exception))
        st = load_state(self.study_root)
        self.assertIsNone(st['frozen'])
        self.assertNotEqual(st['status'], 'frozen')

    def test_freeze_rejects_git_tracked_and_untracked_code_tamper(self):
        self._bootstrap_study(use_git=True, do_pretest=True, do_freeze=False)
        # Untracked new code file added inside code_dir
        extra_py = self.code / 'untracked_override.py'
        extra_py.write_text('X = 1\n', encoding='utf-8')
        with self.assertRaises(GateError) as ctx:
            study.freeze(self.study_root, ['baseline'], 'freeze attempt')
        self.assertIn('code_identity', str(ctx.exception))
        self.assertIsNone(load_state(self.study_root)['frozen'])

        # Remove untracked file, then modify tracked file
        extra_py.unlink()
        with (self.code / 'train.py').open('a', encoding='utf-8') as fh:
            fh.write('\n# tracked edit\n')
        with self.assertRaises(GateError) as ctx:
            study.freeze(self.study_root, ['baseline'], 'freeze attempt')
        self.assertIn('code_identity', str(ctx.exception))
        self.assertIsNone(load_state(self.study_root)['frozen'])

    def test_freeze_rejects_config_split_and_entries_tamper(self):
        self._bootstrap_study(use_git=False, do_pretest=True, do_freeze=False)
        cfg_path = self.study_root / 'config.json'
        orig_cfg = read_json(cfg_path)

        # 1. Config tamper
        tampered_cfg = dict(orig_cfg)
        tampered_cfg['hypothesis'] = 'silently modified hypothesis'
        write_json(cfg_path, tampered_cfg)
        with self.assertRaises(GateError) as ctx:
            study.freeze(self.study_root, ['baseline'], 'freeze attempt')
        self.assertIn('config.json', str(ctx.exception))
        self.assertIsNone(load_state(self.study_root)['frozen'])
        write_json(cfg_path, orig_cfg)

        # 2. Split file tamper on disk (without touching code_dir or config.json)
        orig_splits = read_json(self.split_file)
        tampered_splits = json.loads(json.dumps(orig_splits))
        p_val = tampered_splits['splits']['val']['group_ids'].pop()
        p_test = tampered_splits['splits']['test']['group_ids'].pop()
        tampered_splits['splits']['val']['group_ids'].append(p_test)
        tampered_splits['splits']['test']['group_ids'].append(p_val)
        write_json(self.split_file, tampered_splits)
        with self.assertRaises(GateError) as ctx:
            study.freeze(self.study_root, ['baseline'], 'freeze attempt')
        self.assertIn('split_hash', str(ctx.exception))
        self.assertIsNone(load_state(self.study_root)['frozen'])
        write_json(self.split_file, orig_splits)

        # 3. Entry command spec tamper
        tampered_entries_cfg = json.loads(json.dumps(orig_cfg))
        tampered_entries_cfg['entries'][0]['command'].append('--extra-flag')
        write_json(cfg_path, tampered_entries_cfg)
        with self.assertRaises(GateError) as ctx:
            study.freeze(self.study_root, ['baseline'], 'freeze attempt')
        self.assertIn('entries_spec', str(ctx.exception))
        self.assertIsNone(load_state(self.study_root)['frozen'])
        write_json(cfg_path, orig_cfg)

        # 4. Trained checkpoint tamper on disk
        run_id = load_state(self.study_root)['valid_entries']['baseline']['run_ids'][0]
        ckpt_path = self.study_root / 'runs' / run_id / 'model.json'
        orig_ckpt = ckpt_path.read_text(encoding='utf-8')
        ckpt_path.write_text('{"model": "proposed_v2", "seed": 0, "epochs": 10}\n', encoding='utf-8')
        with self.assertRaises(GateError) as ctx:
            study.freeze(self.study_root, ['baseline'], 'freeze attempt')
        self.assertIn('valid_entries/checkpoints', str(ctx.exception))
        self.assertIsNone(load_state(self.study_root)['frozen'])
        ckpt_path.write_text(orig_ckpt, encoding='utf-8')

        # 5. Restored state freezes cleanly
        frz = study.freeze(self.study_root, ['baseline'], 'clean freeze after restore')
        self.assertIn('freeze_id', frz)

    # ------------------------------------------------------------------
    # (d) Post-freeze tamper rejection at test (MUST spawn 0 test commands!)
    # ------------------------------------------------------------------

    def test_test_rejects_post_freeze_tamper_spawns_zero_commands(self):
        self._bootstrap_study(use_git=True, do_pretest=True, do_freeze=True)
        cfg_path = self.study_root / 'config.json'
        orig_cfg = read_json(cfg_path)
        eval_path = self.code / 'evaluate_test.py'
        orig_eval = eval_path.read_text(encoding='utf-8')
        orig_splits = read_json(self.split_file)
        audit_path = Path(load_state(self.study_root)['audit']['path'])
        orig_audit = audit_path.read_text(encoding='utf-8')
        run_id = load_state(self.study_root)['frozen']['run_ids_by_entry']['baseline'][0]
        ckpt_path = self.study_root / 'runs' / run_id / 'model.json'
        orig_ckpt = ckpt_path.read_text(encoding='utf-8')

        # 1. Code file tamper (tracked)
        eval_path.write_text(orig_eval + '\n# post-freeze tamper\n', encoding='utf-8')
        with self.assertRaises(GateError) as ctx:
            study.run_test(self.study_root, 'baseline')
        self.assertIn('code_identity', str(ctx.exception))
        self.assertEqual(self._exec_count(), 0)
        eval_path.write_text(orig_eval, encoding='utf-8')

        # 2. Untracked file added to code_dir
        sneaky = self.code / 'sneaky.py'
        sneaky.write_text('SNEAKY = True\n', encoding='utf-8')
        with self.assertRaises(GateError) as ctx:
            study.run_test(self.study_root, 'baseline')
        self.assertIn('code_identity', str(ctx.exception))
        self.assertEqual(self._exec_count(), 0)
        sneaky.unlink()

        # 3. config.json tamper (e.g. changing test.command or timeout)
        bad_cfg = json.loads(json.dumps(orig_cfg))
        bad_cfg['test']['timeout_seconds'] = 999
        write_json(cfg_path, bad_cfg)
        with self.assertRaises(GateError) as ctx:
            study.run_test(self.study_root, 'baseline')
        self.assertIn('config.json', str(ctx.exception))
        self.assertEqual(self._exec_count(), 0)
        write_json(cfg_path, orig_cfg)

        # 4. Live split file tamper on disk
        bad_splits = json.loads(json.dumps(orig_splits))
        a = bad_splits['splits']['train']['group_ids'].pop()
        b = bad_splits['splits']['test']['group_ids'].pop()
        bad_splits['splits']['train']['group_ids'].append(b)
        bad_splits['splits']['test']['group_ids'].append(a)
        write_json(self.split_file, bad_splits)
        with self.assertRaises(GateError) as ctx:
            study.run_test(self.study_root, 'baseline')
        self.assertIn('split_hash', str(ctx.exception))
        self.assertEqual(self._exec_count(), 0)
        write_json(self.split_file, orig_splits)

        # 5. Audited evidence split-audit file tamper on disk
        bad_audit = json.loads(orig_audit)
        bad_audit['splits']['test']['group_ids'][0] = 'TAMPERED_PATIENT'
        write_json(audit_path, bad_audit)
        with self.assertRaises(GateError) as ctx:
            study.run_test(self.study_root, 'baseline')
        self.assertIn('split_hash', str(ctx.exception))
        self.assertEqual(self._exec_count(), 0)
        audit_path.write_text(orig_audit, encoding='utf-8')

        # 6. Frozen entry checkpoint tamper on disk
        ckpt_path.write_text('{"model": "proposed_v2", "seed": 0, "epochs": 10}\n', encoding='utf-8')
        with self.assertRaises(GateError) as ctx:
            study.run_test(self.study_root, 'baseline')
        self.assertIn('frozen_entries_spec/checkpoints', str(ctx.exception))
        self.assertEqual(self._exec_count(), 0)
        ckpt_path.write_text(orig_ckpt, encoding='utf-8')

        # State must remain clean: 0 test_looks, 0 test records, 0 executions!
        st = load_state(self.study_root)
        self.assertEqual(st['test_looks'], 0)
        self.assertEqual(st['tests'], [])
        self.assertEqual(self._exec_count(), 0)

    # ------------------------------------------------------------------
    # (e) Clean happy path in a git-backed project (multi-entry test)
    # ------------------------------------------------------------------

    def test_git_repo_clean_happy_path_pretest_freeze_and_multi_entry_test(self):
        self._bootstrap_study(use_git=True, do_pretest=True, do_freeze=True)
        # Running test on first frozen entry mutates study_root/tests, state.json, PROJECT.md inside
        # the same git repo — must NOT cause false-positive code_identity drift on the second entry!
        t1 = study.run_test(self.study_root, 'baseline')
        t2 = study.run_test(self.study_root, 'proposed_v1')
        self.assertEqual(t1['status'], 'completed')
        self.assertEqual(t2['status'], 'completed')
        self.assertIsNone(t1['error'])
        self.assertIsNone(t2['error'])
        self.assertEqual(self._exec_count(), 2)
        fin = study.finalize_study(self.study_root)
        self.assertEqual(fin['status'], 'finalized')

    # ------------------------------------------------------------------
    # Round 2 Mandatory Synthetic Tests (3 BLOCKERs + 4 MAJORs)
    # ------------------------------------------------------------------

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess:
        ctrl = SCRIPTS_DIR / 'controller.py'
        return subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', str(ctrl), *args],
            capture_output=True, text=True, encoding='utf-8',
        )

    def test_blocker1_post_spawn_log_leak_exit9_consumes_quota_and_exits_nonzero(self):
        """[BLOCKER 1 + BLOCKER 3] Evaluator prints test metrics to test.log and exits 9 without
        result.json -> CLI exits non-zero (1), quota_consumed=True, 2nd call rejected (launches==1)."""
        (self.code / 'evaluate_test.py').write_text(
            'import argparse, os, sys\n'
            'from pathlib import Path\n'
            'p = argparse.ArgumentParser()\n'
            'p.add_argument("--run-dir", required=True)\n'
            'p.add_argument("--output", required=True)\n'
            'p.add_argument("--counter-file", required=True)\n'
            'p.add_argument("--sleep-seconds", type=float, default=0.0)\n'
            'args = p.parse_args()\n'
            'with Path(args.counter_file).open("a", encoding="utf-8") as cf:\n'
            '    cf.write(f"{os.getpid()}\\n")\n'
            '    cf.flush()\n'
            'print("LEAKED_TEST_METRIC bacc=0.9421 macro_f1=0.9310", flush=True)\n'
            'sys.exit(9)\n',
            encoding='utf-8',
        )
        self._bootstrap_study(do_pretest=True, do_freeze=True)

        # First CLI test call: child prints metrics to test.log and exits 9 without result.json
        r1 = self._run_cli('test', '--root', str(self.study_root), '--entry', 'baseline')
        self.assertEqual(r1.returncode, 1, f'Expected non-zero exit 1 on failed test: {r1.stdout}\n{r1.stderr}')
        rec1 = json.loads(r1.stdout)
        self.assertEqual(rec1['status'], 'failed')
        self.assertTrue(rec1['spawned'])
        self.assertTrue(rec1['quota_consumed'])
        self.assertEqual(self._exec_count(), 1)

        # Second CLI test call MUST be rejected inside locked(root) with 0 additional child launches!
        r2 = self._run_cli('test', '--root', str(self.study_root), '--entry', 'baseline')
        self.assertEqual(r2.returncode, 1, f'Expected rejection exit 1: {r2.stdout}')
        err2 = json.loads(r2.stdout)
        self.assertFalse(err2['ok'])
        self.assertEqual(self._exec_count(), 1, 'Total child launches must remain strictly 1')
        st = load_state(self.study_root)
        self.assertEqual(st['test_looks'], 1)

    def test_blocker1_post_spawn_interrupted_in_flight_reconciles_consumed_no_retry(self):
        """[BLOCKER 1] Post-spawn interrupted in_flight (spawned=True or non-empty test.log or
        missing spawned flag) reconciles to reconciled_consumed and permanently blocks retries."""
        self._bootstrap_study()
        dead = _dead_pid()
        test_id, test_dir = self._inject_in_flight_record(
            'baseline', dead, create_dir=True, create_run_subdirs=True,
            landed_file=None, spawned=True, phase='spawned',
        )
        run_id = load_state(self.study_root)['frozen']['run_ids_by_entry']['baseline'][0]
        (test_dir / run_id / 'test.log').write_text('LEAKED bacc=0.91\n', encoding='utf-8')

        r = self._run_cli('reconcile-test', '--root', str(self.study_root), '--test-id', test_id)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        payload = json.loads(r.stdout)
        self.assertEqual(payload['test_record']['status'], 'reconciled_consumed')
        self.assertTrue(payload['quota_consumed'])
        self.assertFalse(payload['allows_rerun'])

        # Retry MUST be rejected with 0 child launches
        r2 = self._run_cli('test', '--root', str(self.study_root), '--entry', 'baseline')
        self.assertEqual(r2.returncode, 1)
        self.assertEqual(self._exec_count(), 0)

        # Missing/indeterminate spawned flag on proposed_v1 also reconciles to reconciled_consumed
        test_id2, _ = self._inject_in_flight_record(
            'proposed_v1', dead, create_dir=True, create_run_subdirs=False,
            landed_file=None, spawned=None, phase='unknown',
        )
        res2 = study.reconcile_test(self.study_root, test_id=test_id2)
        self.assertEqual(res2['test_record']['status'], 'reconciled_consumed')
        self.assertTrue(res2['quota_consumed'])
        self.assertFalse(res2['allows_rerun'])

    def test_blocker2_nested_run_file_and_symlink_target_bytes_tamper_rejected(self):
        """[BLOCKER 2] Mutating nested runs/<val_run>/nested/model.json OR symlinked file/dir
        target bytes after freeze MUST reject test with 0 child launches; broken symlinks & cycles fail closed."""
        self._bootstrap_study(do_pretest=False, do_freeze=False)
        run_id = load_state(self.study_root)['valid_entries']['baseline']['run_ids'][0]
        nested_dir = self.study_root / 'runs' / run_id / 'nested'
        nested_dir.mkdir(parents=True, exist_ok=True)
        nested_model = nested_dir / 'model.json'
        nested_model.write_text('{"weights": "v1_clean"}\n', encoding='utf-8')

        snap = study.snapshot(self.study_root)
        study.pretest_check(
            self.study_root, 'independent-reviewer', 'pass', 'checked nested artifacts',
            expect_snapshot_digest=snap['snapshot_digest'],
            qa_message_id='qa-nested-001',
        )
        study.freeze(self.study_root, ['baseline', 'proposed_v1'], 'freeze with nested model')

        # Mutate nested/model.json after freeze -> controller.py test MUST fail with 0 child launches!
        nested_model.write_text('{"weights": "v1_TAMPERED"}\n', encoding='utf-8')
        r = self._run_cli('test', '--root', str(self.study_root), '--entry', 'baseline')
        self.assertEqual(r.returncode, 1)
        self.assertIn('checkpoints', r.stdout)
        self.assertEqual(self._exec_count(), 0)

        # Restore nested model, verify real or mocked symlink target bytes, broken symlink, and cycle fail-closed
        nested_model.write_text('{"weights": "v1_clean"}\n', encoding='utf-8')

        # Test symlink target bytes hashing + broken symlink + cycle detection
        ext_dir = self.tmp / 'external_targets'
        ext_dir.mkdir()
        ext_file = ext_dir / 'ext_weights.bin'
        ext_file.write_bytes(b'ORIGINAL_BYTES_V1')
        ext_sub = ext_dir / 'ext_pkg'
        ext_sub.mkdir()
        (ext_sub / 'helper.py').write_text('VAL = 1\n', encoding='utf-8')

        # Attempt real os.symlink first; if Windows lacks privilege, exercise _hash_tree_entries with real
        # target files + deterministic link hooks so BOTH file & dir symlinks, broken links, and cycles are proven!
        sym_dir = self.tmp / 'sym_root'
        sym_dir.mkdir()
        real_symlink_ok = False
        try:
            os.symlink(ext_file, sym_dir / 'link_file.bin')
            os.symlink(ext_sub, sym_dir / 'link_dir')
            real_symlink_ok = True
        except OSError:
            real_symlink_ok = False

        if real_symlink_ok:
            h1 = study._hash_tree_entries(sym_dir, label='sym_test')
            ext_file.write_bytes(b'MUTATED_BYTES_V2')
            h2 = study._hash_tree_entries(sym_dir, label='sym_test')
            self.assertNotEqual(h1, h2, 'File symlink target bytes mutation must change hash')
            (ext_sub / 'helper.py').write_text('VAL = 2\n', encoding='utf-8')
            h3 = study._hash_tree_entries(sym_dir, label='sym_test')
            self.assertNotEqual(h2, h3, 'Dir symlink target bytes mutation must change hash')
            # Broken symlink must fail closed
            os.symlink(ext_dir / 'does_not_exist.bin', sym_dir / 'broken_link')
            with self.assertRaises(GateError):
                study._hash_tree_entries(sym_dir, label='sym_test')
            (sym_dir / 'broken_link').unlink()
            # Cycle symlink must fail closed
            os.symlink(sym_dir, sym_dir / 'cycle_link')
            with self.assertRaises(GateError):
                study._hash_tree_entries(sym_dir, label='sym_test')
        else:
            # Unprivileged Windows: verify symlink target-byte hashing, dir recursion, broken link, & cycle
            link_f = sym_dir / 'link_file.bin'
            link_f.write_text('placeholder', encoding='utf-8')
            link_d = sym_dir / 'link_dir'
            link_d.mkdir()
            link_map = {
                link_f.resolve(): (str(ext_file), ext_file, True),
                link_d.resolve(): (str(ext_sub), ext_sub, True),
            }
            orig_safe = study.safe_path

            def fake_is_link(p: Path) -> bool:
                return p.resolve() in link_map

            def fake_readlink(p) -> str:
                return link_map[Path(p).resolve()][0]

            def fake_safe_path(p) -> Path:
                pr = Path(p).resolve()
                if pr in link_map:
                    return orig_safe(link_map[pr][1])
                return orig_safe(p)

            with mock.patch.object(study, '_is_link', side_effect=fake_is_link), \
                 mock.patch('os.readlink', side_effect=fake_readlink), \
                 mock.patch.object(study, 'safe_path', side_effect=fake_safe_path):
                h1 = study._hash_tree_entries(sym_dir, label='sym_test')
                ext_file.write_bytes(b'MUTATED_BYTES_V2')
                h2 = study._hash_tree_entries(sym_dir, label='sym_test')
                self.assertNotEqual(h1, h2, 'File symlink target bytes mutation must change hash')
                (ext_sub / 'helper.py').write_text('VAL = 999\n', encoding='utf-8')
                h3 = study._hash_tree_entries(sym_dir, label='sym_test')
                self.assertNotEqual(h2, h3, 'Dir symlink target bytes mutation must change hash')

                # Symlink cycle must fail closed
                link_map[link_d.resolve()] = (str(sym_dir), sym_dir, True)
                with self.assertRaises(GateError) as ctx_cyc:
                    study._hash_tree_entries(sym_dir, label='sym_test')
                self.assertIn('循环', str(ctx_cyc.exception))

            # Broken symlink must fail closed
            broken_p = sym_dir / 'broken.bin'
            broken_p.write_text('x', encoding='utf-8')
            orig_exists = Path.exists

            def fake_exists(self_p: Path) -> bool:
                if self_p.name == 'broken.bin':
                    return False
                return orig_exists(self_p)

            with mock.patch.object(study, '_is_link', side_effect=lambda p: p.name == 'broken.bin'), \
                 mock.patch('os.readlink', return_value='/nonexistent/target'), \
                 mock.patch.object(Path, 'exists', fake_exists):
                with self.assertRaises(GateError) as ctx_brk:
                    study._hash_tree_entries(sym_dir, label='sym_test')
                self.assertIn('损坏', str(ctx_brk.exception))

        # Relative '..' escape in record.json artifacts must fail closed
        rec_p = self.study_root / 'runs' / run_id / 'record.json'
        orig_rec = read_json(rec_p)
        bad_rec = dict(orig_rec)
        bad_rec['artifacts'] = ['../../outside.json']
        write_json(rec_p, bad_rec)
        with self.assertRaises(GateError) as ctx_esc:
            study.run_test(self.study_root, 'baseline')
        self.assertIn('越界', str(ctx_esc.exception))
        self.assertEqual(self._exec_count(), 0)
        write_json(rec_p, orig_rec)

    def test_blocker3_finalize_requires_completed_tests_and_finalized_blocks_all_actions(self):
        """[BLOCKER 3] finalize rejects 0 tests / partial entries / incomplete exception flags;
        accepts both --allow-incomplete-test-reason & --approved-by; finalized blocks test/run/freeze/pretest/revise."""
        self._bootstrap_study(do_pretest=True, do_freeze=True)

        # 1. Finalize with 0 locked tests -> rejected (exit 1)
        r0 = self._run_cli('finalize', '--root', str(self.study_root))
        self.assertEqual(r0.returncode, 1)
        self.assertIn('未完成', r0.stdout)

        # 2. Run test on only 1 of 2 frozen entries -> partial finalize rejected
        t1 = study.run_test(self.study_root, 'baseline')
        self.assertEqual(t1['status'], 'completed')
        self.assertEqual(self._exec_count(), 1)
        r_part = self._run_cli('finalize', '--root', str(self.study_root))
        self.assertEqual(r_part.returncode, 1)
        self.assertIn('proposed_v1', r_part.stdout)

        # 3. Missing --approved-by still rejected
        r_missing_appr = self._run_cli(
            'finalize', '--root', str(self.study_root),
            '--allow-incomplete-test-reason', 'ablation deferred',
        )
        self.assertEqual(r_missing_appr.returncode, 1)

        # 4. Both --allow-incomplete-test-reason AND --approved-by succeed and record verbatim
        r_exc = self._run_cli(
            'finalize', '--root', str(self.study_root),
            '--allow-incomplete-test-reason', 'proposed_v1 waived by PI due to budget cap',
            '--approved-by', 'Dr. Alice PI',
        )
        self.assertEqual(r_exc.returncode, 0, r_exc.stdout + r_exc.stderr)
        fin_doc = json.loads(r_exc.stdout)
        self.assertEqual(fin_doc['status'], 'finalized')
        self.assertEqual(fin_doc['finalization_exception']['approved_by'], 'Dr. Alice PI')
        self.assertIn('budget cap', fin_doc['finalization_exception']['allow_incomplete_test_reason'])
        rep_md = Path(fin_doc['report']['report_md']).read_text(encoding='utf-8')
        self.assertIn('Dr. Alice PI', rep_md)

        # 5. After finalized, ALL mutating/eval commands rejected with 0 additional child launches!
        for cli_args in (
            ('test', '--root', str(self.study_root), '--entry', 'proposed_v1'),
            ('run', '--root', str(self.study_root), '--entry', 'baseline', '--seed', '0'),
            ('freeze', '--root', str(self.study_root), '--entries', 'baseline', '--statement', 'again'),
            ('pretest-check', '--root', str(self.study_root), '--reviewer', 'r', '--verdict', 'pass',
             '--summary', 'again', '--legacy-unverified'),
            ('revise', '--root', str(self.study_root), '--summary', 'revise after finalized'),
            ('finalize', '--root', str(self.study_root)),
        ):
            rr = self._run_cli(*cli_args)
            self.assertEqual(rr.returncode, 1, f'Expected exit 1 after finalized for {cli_args}: {rr.stdout}')
            self.assertIn('finalized', rr.stdout)
        self.assertEqual(self._exec_count(), 1, 'No new test subprocesses may launch after finalized')

    def test_major1_readonly_snapshot_zero_writes_and_bound_pretest_check(self):
        """[MAJOR 1] controller.py snapshot writes ZERO files (no lock/temp/state mutation), and
        pretest-check enforces atomic expected-identity binding rejecting mid-flight mutations."""
        self._bootstrap_study(do_pretest=False, do_freeze=False)
        run_id = load_state(self.study_root)['valid_entries']['baseline']['run_ids'][0]
        nested_model = self.study_root / 'runs' / run_id / 'nested' / 'model.json'
        nested_model.parent.mkdir(parents=True, exist_ok=True)
        nested_model.write_text('{"k": 1}\n', encoding='utf-8')

        # Remove .control.lock to prove snapshot does NOT recreate it!
        lock_file = self.study_root / '.control.lock'
        if lock_file.exists():
            lock_file.unlink()

        def _dir_fingerprint(base: Path) -> dict[str, tuple[int, str]]:
            out = {}
            for p in sorted(base.rglob('*')):
                if p.is_file():
                    rel = p.relative_to(base).as_posix()
                    out[rel] = (p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest())
            return out

        before = _dir_fingerprint(self.project)
        r_snap = self._run_cli('snapshot', '--project-root', str(self.project))
        self.assertEqual(r_snap.returncode, 0, r_snap.stdout + r_snap.stderr)
        after = _dir_fingerprint(self.project)
        self.assertEqual(before, after, 'snapshot MUST perform ZERO file writes/mutations')
        self.assertFalse(lock_file.exists(), 'snapshot MUST NOT create .control.lock')

        snap = json.loads(r_snap.stdout)
        for key in ('study_id', 'route_id', 'route_revision', 'snapshot_digest',
                    'code_sha256', 'config_sha256', 'split_hash', 'train_val_split_sha256', 'val_run_ids'):
            self.assertIn(key, snap)

        # Unbound pretest-check --verdict pass without --legacy-unverified MUST be rejected
        r_unbound = self._run_cli(
            'pretest-check', '--root', str(self.study_root),
            '--reviewer', 'qa-codex', '--verdict', 'pass', '--summary', 'missing expect flags',
        )
        self.assertEqual(r_unbound.returncode, 1)

        # Mutate code / nested model / config / split between snapshot & pretest-check -> each rejected!
        orig_eval = (self.code / 'evaluate_test.py').read_text(encoding='utf-8')
        (self.code / 'evaluate_test.py').write_text(orig_eval + '\n# drift\n', encoding='utf-8')
        r_d1 = self._run_cli(
            'pretest-check', '--root', str(self.study_root),
            '--reviewer', 'qa-codex', '--verdict', 'pass', '--summary', 'check',
            '--expect-snapshot-digest', snap['snapshot_digest'],
        )
        self.assertEqual(r_d1.returncode, 1)
        (self.code / 'evaluate_test.py').write_text(orig_eval, encoding='utf-8')

        nested_model.write_text('{"k": 999}\n', encoding='utf-8')
        r_d2 = self._run_cli(
            'pretest-check', '--root', str(self.study_root),
            '--reviewer', 'qa-codex', '--verdict', 'pass', '--summary', 'check',
            '--expect-snapshot-digest', snap['snapshot_digest'],
        )
        self.assertEqual(r_d2.returncode, 1)
        nested_model.write_text('{"k": 1}\n', encoding='utf-8')

        orig_cfg = read_json(self.study_root / 'config.json')
        bad_cfg = dict(orig_cfg, hypothesis='mutated hypothesis')
        write_json(self.study_root / 'config.json', bad_cfg)
        r_d3 = self._run_cli(
            'pretest-check', '--root', str(self.study_root),
            '--reviewer', 'qa-codex', '--verdict', 'pass', '--summary', 'check',
            '--expect-snapshot-digest', snap['snapshot_digest'],
        )
        self.assertEqual(r_d3.returncode, 1)
        write_json(self.study_root / 'config.json', orig_cfg)

        orig_splits = read_json(self.split_file)
        bad_splits = json.loads(json.dumps(orig_splits))
        p1 = bad_splits['splits']['val']['group_ids'].pop()
        p2 = bad_splits['splits']['test']['group_ids'].pop()
        bad_splits['splits']['val']['group_ids'].append(p2)
        bad_splits['splits']['test']['group_ids'].append(p1)
        write_json(self.split_file, bad_splits)
        r_d4 = self._run_cli(
            'pretest-check', '--root', str(self.study_root),
            '--reviewer', 'qa-codex', '--verdict', 'pass', '--summary', 'check',
            '--expect-snapshot-digest', snap['snapshot_digest'],
        )
        self.assertEqual(r_d4.returncode, 1)
        write_json(self.split_file, orig_splits)

        # Token file conflict with CLI flag MUST fail
        tok_path = self.tmp / 'verdict_token.json'
        write_json(tok_path, {
            'decision': 'pass',
            'snapshot_digest': snap['snapshot_digest'],
            'route_id': snap['route_id'],
            'route_revision': snap['route_revision'],
            'code_sha256': snap['code_sha256'],
            'config_sha256': snap['config_sha256'],
            'split_hash': snap['split_hash'],
            'val_run_ids': snap['val_run_ids'],
            'qa_message_id': 'msg-qa-999',
        })
        r_conflict = self._run_cli(
            'pretest-check', '--root', str(self.study_root),
            '--reviewer', 'qa-codex', '--verdict', 'pass', '--summary', 'conflict',
            '--verdict-token-file', str(tok_path),
            '--expect-route-id', 'v99',
        )
        self.assertEqual(r_conflict.returncode, 1)

        # Matching bound pretest-check succeeds and persists qa_message_id + verified_expected
        r_ok = self._run_cli(
            'pretest-check', '--root', str(self.study_root),
            '--reviewer', 'qa-codex', '--verdict', 'pass', '--summary', 'all clean',
            '--verdict-token-file', str(tok_path),
            '--expect-code-sha256', snap['code_sha256'],
            '--expect-config-sha256', snap['config_sha256'],
            '--expect-split-hash', snap['split_hash'],
            '--expect-val-run-ids', ','.join(snap['val_run_ids']),
        )
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
        rec = json.loads(r_ok.stdout)
        self.assertEqual(rec['qa_message_id'], 'msg-qa-999')
        self.assertEqual(rec['verified_expected']['snapshot_digest'], snap['snapshot_digest'])
        st = load_state(self.study_root)
        self.assertEqual(len(st['pretest_checks']), 1)

    def test_major2_legacy_frozen_state_diagnostics_and_rebind_legacy(self):
        """[MAJOR 2] Legacy frozen state without freeze_id/snapshot surfaces diagnostic, blocks test
        with 0 launches, refuses --rebind-legacy when test_looks>0 or tests non-empty, and safely
        migrates ONLY when test_looks==0 & tests==[] with fresh bound pretest-check."""
        self._bootstrap_study(do_pretest=True, do_freeze=True)
        st = load_state(self.study_root)
        # Strip freeze_id and snapshot to simulate a legacy v3 frozen state
        legacy_frozen = {
            'route_revision': st['frozen']['route_revision'],
            'entries': st['frozen']['entries'],
            'run_ids_by_entry': st['frozen']['run_ids_by_entry'],
            'statement': 'legacy freeze statement',
            'time': '2026-01-01T00:00:00+00:00',
        }
        st['frozen'] = legacy_frozen
        st['test_looks'] = 1
        st['tests'] = [{'test_id': 't-old', 'entry': 'baseline', 'route_revision': 1, 'status': 'completed'}]
        write_json(self.study_root / 'state.json', st)

        st_info = study.status(self.study_root)
        self.assertTrue(st_info['legacy_frozen_missing_snapshot'])
        self.assertIsNotNone(st_info['legacy_frozen_guidance'])

        # test MUST fail closed with 0 launches
        r_test = self._run_cli('test', '--root', str(self.study_root), '--entry', 'baseline')
        self.assertEqual(r_test.returncode, 1)
        self.assertIn('legacy_frozen_missing_snapshot', r_test.stdout)
        self.assertEqual(self._exec_count(), 0)

        # freeze --rebind-legacy MUST refuse when test_looks > 0 or tests non-empty!
        r_rebind_blocked = self._run_cli('freeze', '--root', str(self.study_root), '--rebind-legacy')
        self.assertEqual(r_rebind_blocked.returncode, 1)
        self.assertEqual(load_state(self.study_root)['test_looks'], 1)

        # Now test clean legacy state with test_looks == 0 and tests == []
        st['test_looks'] = 0
        st['tests'] = []
        write_json(self.study_root / 'state.json', st)

        snap = study.snapshot(self.study_root)
        r_chk = self._run_cli(
            'pretest-check', '--root', str(self.study_root),
            '--reviewer', 'qa-rebind', '--verdict', 'pass', '--summary', 'rebind verification',
            '--expect-snapshot-digest', snap['snapshot_digest'],
            '--qa-message-id', 'msg-rebind-1',
        )
        self.assertEqual(r_chk.returncode, 0, r_chk.stdout + r_chk.stderr)

        r_rebind = self._run_cli('freeze', '--root', str(self.study_root), '--rebind-legacy')
        self.assertEqual(r_rebind.returncode, 0, r_rebind.stdout + r_rebind.stderr)
        new_frz = json.loads(r_rebind.stdout)
        self.assertTrue(new_frz['freeze_id'].startswith('frz-'))
        self.assertIsNotNone(new_frz['snapshot']['snapshot_digest'])
        self.assertIsNotNone(new_frz['rebound_from_legacy'])
        self.assertFalse(study.status(self.study_root)['legacy_frozen_missing_snapshot'])

        # Locked test now runs cleanly!
        r_ok = self._run_cli('test', '--root', str(self.study_root), '--entry', 'baseline')
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
        self.assertEqual(self._exec_count(), 1)

    def test_major3_pid_reuse_create_token_and_remote_handle_reconciliation(self):
        """[MAJOR 3] Alive PID with matching proc_create_token stays blocked; same alive PID with
        DIFFERENT proc_create_token (PID reuse) reconciles cleanly; remote_execution.json with
        state=running requires --confirm-remote-terminated + matching --remote-terminal-receipt
        and ALWAYS marks reconciled_consumed."""
        self._bootstrap_study()
        sleeper = subprocess.Popen(
            [sys.executable, '-X', 'utf8', '-c', 'import time; time.sleep(30)'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            real_tok = get_process_create_token(sleeper.pid)
            self.assertIsNotNone(real_tok)

            # 1. Matching create token -> genuinely alive, blocked
            tid_live, _ = self._inject_in_flight_record(
                'baseline', sleeper.pid, proc_create_token=real_tok, spawned=True, phase='spawned',
            )
            with self.assertRaises(GateError) as ctx_alive:
                study.reconcile_test(self.study_root, test_id=tid_live)
            self.assertIn('in_flight_still_running', str(ctx_alive.exception))

            # 2. Same alive PID with DIFFERENT proc_create_token (simulated PID reuse!) -> dead -> reconciles!
            st = load_state(self.study_root)
            st['tests'][0]['proc_create_token'] = 'synthetic-old-create-token-0001'
            write_json(self.study_root / 'state.json', st)

            res_reuse = study.reconcile_test(self.study_root, test_id=tid_live, reason='PID reused')
            self.assertEqual(res_reuse['test_record']['status'], 'reconciled_consumed')
            self.assertEqual(
                res_reuse['test_record']['reconciliation']['liveness_reason'],
                'pid_reused_create_token_mismatch',
            )
            self.assertTrue(res_reuse['quota_consumed'])
            self.assertFalse(res_reuse['allows_rerun'])

            # 3. Remote execution handle in state="running" blocks until receipt supplied, then reconciled_consumed
            dead = _dead_pid()
            tid_rem, tdir_rem = self._inject_in_flight_record(
                'proposed_v1', dead, create_dir=True, create_run_subdirs=True,
                spawned=False, phase='pre_spawn',
            )
            run_id = load_state(self.study_root)['frozen']['run_ids_by_entry']['proposed_v1'][0]
            write_json(tdir_rem / run_id / 'remote_execution.json', {
                'provider': 'colab',
                'remote_run_id': 'colab-remote-777',
                'state': 'running',
            })

            # Without receipt -> blocked!
            r_no_rcpt = self._run_cli('reconcile-test', '--root', str(self.study_root), '--test-id', tid_rem)
            self.assertEqual(r_no_rcpt.returncode, 1)
            self.assertIn('remote-terminal-receipt', r_no_rcpt.stdout)

            # Wrong remote_run_id in receipt -> blocked!
            bad_rcpt = self.tmp / 'bad_receipt.json'
            write_json(bad_rcpt, {'remote_run_id': 'wrong-id', 'state': 'terminated'})
            r_bad = self._run_cli(
                'reconcile-test', '--root', str(self.study_root), '--test-id', tid_rem,
                '--confirm-remote-terminated', '--remote-terminal-receipt', str(bad_rcpt),
            )
            self.assertEqual(r_bad.returncode, 1)

            # Valid matching receipt -> succeeds and ALWAYS marks reconciled_consumed!
            good_rcpt = self.tmp / 'good_receipt.json'
            write_json(good_rcpt, {'remote_run_id': 'colab-remote-777', 'state': 'terminated'})
            r_ok = self._run_cli(
                'reconcile-test', '--root', str(self.study_root), '--test-id', tid_rem,
                '--confirm-remote-terminated', '--remote-terminal-receipt', str(good_rcpt),
            )
            self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
            rec_doc = json.loads(r_ok.stdout)
            self.assertEqual(rec_doc['test_record']['status'], 'reconciled_consumed')
            self.assertEqual(rec_doc['test_record']['remote_run_id'], 'colab-remote-777')
            self.assertTrue(rec_doc['quota_consumed'])
            self.assertFalse(rec_doc['allows_rerun'])
        finally:
            sleeper.terminate()
            sleeper.wait(timeout=10)

    def test_major5_colab_bridge_end_to_end_run_test_chunks_phi_and_failure_quota(self):
        """[MAJOR 5] End-to-end synthetic colab_bridge.py via controller.py run (train_val_split_sha256
        stripping test IDs) and controller.py test (chunked <2MB reassembly, PHI rejection, oversized
        chunk/file rejection, and remote failure consuming locked quota with 0 retries)."""
        bridge = SCRIPTS_DIR / 'colab_bridge.py'
        splits_raw = read_json(self.split_file)
        expected_tv_sha = colab_bridge.compute_train_val_split_sha256(splits_raw)

        # Prepare Drive-style ingest dir for validation run
        val_ingest = self.tmp / 'drive_val_ingest'
        val_ingest.mkdir()
        val_preds = b'case_id,pred,prob\nP061,1,0.91\n'
        (val_ingest / 'predictions.csv').write_bytes(val_preds)
        write_json(val_ingest / 'manifest.json', {
            'remote_run_id': 'colab-val-001',
            'state': 'completed',
            'metrics': {'bacc': 0.87, 'macro_f1': 0.85},
            'files': [{'name': 'predictions.csv', 'sha256': hashlib.sha256(val_preds).hexdigest()}],
        })

        # Prepare Drive-style ingest dir for locked test run with chunked cases.jsonl (.part00, .part01)
        test_ingest = self.tmp / 'drive_test_ingest'
        test_ingest.mkdir()
        test_ids = splits_raw['splits']['test']['group_ids']
        cases_bytes = ''.join(json.dumps({'case_id': cid, 'value': 0.9}) + '\n' for cid in test_ids).encode('utf-8')
        mid = len(cases_bytes) // 2
        (test_ingest / 'cases.jsonl.part00').write_bytes(cases_bytes[:mid])
        (test_ingest / 'cases.jsonl.part01').write_bytes(cases_bytes[mid:])
        write_json(test_ingest / 'manifest.json', {
            'remote_run_id': 'colab-test-001',
            'state': 'completed',
            'metrics': {'bacc': 0.88, 'macro_f1': 0.86},
            'files': [{
                'name': 'cases.jsonl',
                'sha256': hashlib.sha256(cases_bytes).hexdigest(),
                'chunks': ['cases.jsonl.part00', 'cases.jsonl.part01'],
            }],
        })

        # Prepare failing remote ingest dir for second frozen entry
        fail_ingest = self.tmp / 'drive_fail_ingest'
        fail_ingest.mkdir()
        write_json(fail_ingest / 'manifest.json', {
            'remote_run_id': 'colab-test-fail-002',
            'state': 'failed',
            'error': 'Colab GPU runtime disconnected',
            'files': [],
        })

        # Wrapper script simulating a real Colab launcher: stamps live identity into manifest.json
        # and invokes colab_bridge.py with explicit --remote-run-id.
        val_wrapper = self.code / 'run_colab_val.py'
        val_wrapper.write_text(
            'import argparse, json, os, subprocess, sys\n'
            'from pathlib import Path\n'
            'p = argparse.ArgumentParser()\n'
            'p.add_argument("--bridge", required=True)\n'
            'p.add_argument("--split-file", required=True)\n'
            'p.add_argument("--ingest-dir", required=True)\n'
            'p.add_argument("--expect-tv", required=True)\n'
            'args = p.parse_args()\n'
            'mpath = Path(args.ingest_dir) / "manifest.json"\n'
            'doc = json.loads(mpath.read_text(encoding="utf-8"))\n'
            'rem_id = "colab-val-001"\n'
            'doc.update({"remote_run_id": rem_id, "run_id": os.environ["ME_RUN_ID"],\n'
            '            "entry_id": os.environ["ME_ENTRY_ID"], "seed": int(os.environ["ME_SEED"]), "split": "val"})\n'
            'mpath.write_text(json.dumps(doc, indent=2) + "\\n", encoding="utf-8")\n'
            'r = subprocess.run([sys.executable, "-B", "-X", "utf8", args.bridge,\n'
            '    "--split", "val", "--split-file", args.split_file, "--ingest-dir", args.ingest_dir,\n'
            '    "--remote-run-id", rem_id, "--expect-train-val-sha256", args.expect_tv])\n'
            'sys.exit(r.returncode)\n',
            encoding='utf-8',
        )

        cfg = _make_config(self.project, self.code, self.data, self.plan)
        cfg['study_id'] = 'colab-e2e-study'
        cfg['seeds'] = [0]
        cfg['data']['split_reference'] = str(self.split_file)
        cfg['split_audit']['command'] = [
            '{python}', 'audit_split.py', '--output', '{output}', '--split-file', str(self.split_file),
        ]
        cfg['entries'] = [
            {
                'id': 'baseline',
                'role': 'baseline',
                'description': 'Colab-bridged baseline',
                'command': [
                    '{python}', 'run_colab_val.py', '--bridge', str(bridge),
                    '--split-file', str(self.split_file), '--ingest-dir', str(val_ingest),
                    '--expect-tv', expected_tv_sha,
                ],
            },
            {
                'id': 'proposed_v1',
                'role': 'proposed',
                'description': 'Colab-bridged proposed',
                'command': [
                    '{python}', 'run_colab_val.py', '--bridge', str(bridge),
                    '--split-file', str(self.split_file), '--ingest-dir', str(val_ingest),
                    '--expect-tv', expected_tv_sha,
                ],
            },
        ]
        # Dynamic wrapper script selects test_ingest for baseline and fail_ingest for proposed_v1,
        # stamps live identity into manifest.json, and counts invocations.
        wrapper = self.code / 'run_colab_test.py'
        wrapper.write_text(
            'import argparse, json, os, subprocess, sys\n'
            'from pathlib import Path\n'
            'p = argparse.ArgumentParser()\n'
            'p.add_argument("--entry", required=True)\n'
            'p.add_argument("--output", required=True)\n'
            'p.add_argument("--run-dir", required=True)\n'
            'p.add_argument("--counter-file", required=True)\n'
            'p.add_argument("--bridge", required=True)\n'
            'p.add_argument("--split-file", required=True)\n'
            'p.add_argument("--ok-ingest", required=True)\n'
            'p.add_argument("--fail-ingest", required=True)\n'
            'args = p.parse_args()\n'
            'with Path(args.counter_file).open("a", encoding="utf-8") as cf:\n'
            '    cf.write(f"{args.entry}:{os.getpid()}\\n")\n'
            'ingest = args.ok_ingest if args.entry == "baseline" else args.fail_ingest\n'
            'rem_id = "colab-test-001" if args.entry == "baseline" else "colab-test-fail-002"\n'
            'mpath = Path(ingest) / "manifest.json"\n'
            'doc = json.loads(mpath.read_text(encoding="utf-8"))\n'
            'doc.update({"remote_run_id": rem_id, "run_id": os.environ["ME_RUN_ID"],\n'
            '            "entry_id": os.environ["ME_ENTRY_ID"], "seed": int(os.environ["ME_SEED"]), "split": "test"})\n'
            'mpath.write_text(json.dumps(doc, indent=2) + "\\n", encoding="utf-8")\n'
            'r = subprocess.run([sys.executable, "-B", "-X", "utf8", args.bridge,\n'
            '    "--split", "test", "--split-file", args.split_file,\n'
            '    "--remote-run-id", rem_id, "--output-dir", args.output, "--ingest-dir", ingest])\n'
            'sys.exit(r.returncode)\n',
            encoding='utf-8',
        )
        cfg['test']['command'] = [
            '{python}', 'run_colab_test.py',
            '--entry', '{entry}', '--run-dir', '{run_dir}', '--output', '{output}',
            '--counter-file', str(self.counter_file),
            '--bridge', str(bridge),
            '--split-file', str(self.split_file),
            '--ok-ingest', str(test_ingest),
            '--fail-ingest', str(fail_ingest),
        ]
        cfg_path = self.tmp / 'colab-config.json'
        write_json(cfg_path, cfg)

        self.assertEqual(self._run_cli('init', '--root', str(self.study_root), '--config', str(cfg_path)).returncode, 0)
        aud = study.audit(self.study_root)
        self.assertEqual(aud['train_val_split_sha256'], expected_tv_sha)

        # 1. controller.py run via colab_bridge (--split val strips test records!)
        r_run1 = self._run_cli('run', '--root', str(self.study_root), '--entry', 'baseline', '--seed', '0')
        self.assertEqual(r_run1.returncode, 0, r_run1.stdout + r_run1.stderr)
        run1 = json.loads(r_run1.stdout)
        self.assertEqual(run1['status'], 'completed')
        self.assertEqual(run1['remote_run_id'], 'colab-val-001')
        run1_dir = self.study_root / 'runs' / run1['run_id']
        staged_val = read_json(run1_dir / 'staged_train_val_split.json')
        self.assertNotIn('test', staged_val['splits'], 'Exploration staging MUST strip test split')
        self.assertEqual(read_json(run1_dir / 'remote_execution_0.json')['state'], 'completed')

        r_run2 = self._run_cli('run', '--root', str(self.study_root), '--entry', 'proposed_v1', '--seed', '0')
        self.assertEqual(r_run2.returncode, 0, r_run2.stdout + r_run2.stderr)

        # Snapshot -> bound pretest-check -> freeze
        snap = study.snapshot(self.study_root)
        self.assertEqual(snap['train_val_split_sha256'], expected_tv_sha)
        study.pretest_check(
            self.study_root, 'qa-colab', 'pass', 'verified colab bridge',
            expect_snapshot_digest=snap['snapshot_digest'],
            qa_message_id='qa-colab-001',
        )
        study.freeze(self.study_root, ['baseline', 'proposed_v1'], 'freeze colab entries')

        # 2. controller.py test on baseline reassembles chunked cases.jsonl and succeeds!
        r_t1 = self._run_cli('test', '--root', str(self.study_root), '--entry', 'baseline')
        self.assertEqual(r_t1.returncode, 0, r_t1.stdout + r_t1.stderr)
        t1 = json.loads(r_t1.stdout)
        self.assertEqual(t1['status'], 'completed')
        self.assertEqual(t1['remote_run_id'], 'colab-test-001')

        # 3. controller.py test on proposed_v1 fails remotely -> exits 1, consumes quota, 0 retry launches!
        r_t2 = self._run_cli('test', '--root', str(self.study_root), '--entry', 'proposed_v1')
        self.assertEqual(r_t2.returncode, 1)
        t2 = json.loads(r_t2.stdout)
        self.assertEqual(t2['status'], 'failed')
        self.assertTrue(t2['quota_consumed'])
        self.assertEqual(self._exec_count(), 2)

        r_t2_retry = self._run_cli('test', '--root', str(self.study_root), '--entry', 'proposed_v1')
        self.assertEqual(r_t2_retry.returncode, 1)
        self.assertEqual(self._exec_count(), 2, 'Remote failure must permanently consume quota (0 retry launches)')

        # 4. Direct colab_bridge guardrails: PHI column rejection, SHA mismatch, oversized chunk & oversized file
        direct_id = {'remote_run_id': 'rem-direct-1', 'run_id': 'r-direct-1', 'entry_id': 'baseline', 'seed': 0, 'split': 'val'}
        direct_flags = ['--remote-run-id', 'rem-direct-1', '--run-id', 'r-direct-1', '--entry', 'baseline', '--seed', '0']

        phi_dir = self.tmp / 'phi_ingest'
        phi_dir.mkdir()
        phi_csv = b'case_id,patient_name,prob\nP001,John Doe,0.9\n'
        (phi_dir / 'preds.csv').write_bytes(phi_csv)
        write_json(phi_dir / 'manifest.json', {
            **direct_id, 'state': 'completed', 'metrics': {'bacc': 0.9},
            'files': [{'name': 'preds.csv', 'sha256': hashlib.sha256(phi_csv).hexdigest()}],
        })
        phi_out = self.tmp / 'phi_out'
        rc_phi = colab_bridge.main([
            '--split', 'val', '--split-file', str(self.split_file),
            '--expect-train-val-sha256', expected_tv_sha, *direct_flags,
            '--output-dir', str(phi_out), '--ingest-dir', str(phi_dir),
        ])
        self.assertNotEqual(rc_phi, 0, 'PHI column must be rejected with non-zero exit')
        self.assertEqual(read_json(phi_out / 'remote_execution_0.json')['state'], 'failed')
        self.assertFalse((phi_out / 'result.json').exists())

        # SHA-256 mismatch rejected
        bad_sha_dir = self.tmp / 'bad_sha_ingest'
        bad_sha_dir.mkdir()
        (bad_sha_dir / 'preds.csv').write_bytes(b'case_id,prob\nP001,0.5\n')
        write_json(bad_sha_dir / 'manifest.json', {
            **direct_id, 'state': 'completed', 'metrics': {'bacc': 0.9},
            'files': [{'name': 'preds.csv', 'sha256': '0' * 64}],
        })
        rc_sha = colab_bridge.main([
            '--split', 'val', '--split-file', str(self.split_file),
            '--expect-train-val-sha256', expected_tv_sha, *direct_flags,
            '--output-dir', str(self.tmp / 'sha_out'), '--ingest-dir', str(bad_sha_dir),
        ])
        self.assertNotEqual(rc_sha, 0)

        # Oversized chunk (>= 2.0 MB) rejected
        big_chunk_dir = self.tmp / 'big_chunk_ingest'
        big_chunk_dir.mkdir()
        big_chunk = b'a' * colab_bridge.MAX_CHUNK_BYTES
        (big_chunk_dir / 'preds.bin.part00').write_bytes(big_chunk)
        write_json(big_chunk_dir / 'manifest.json', {
            **direct_id, 'state': 'completed', 'metrics': {'bacc': 0.9},
            'files': [{
                'name': 'preds.bin',
                'sha256': hashlib.sha256(big_chunk).hexdigest(),
                'chunks': ['preds.bin.part00'],
            }],
        })
        rc_chunk = colab_bridge.main([
            '--split', 'val', '--split-file', str(self.split_file),
            '--expect-train-val-sha256', expected_tv_sha, *direct_flags,
            '--output-dir', str(self.tmp / 'chunk_out'), '--ingest-dir', str(big_chunk_dir),
        ])
        self.assertNotEqual(rc_chunk, 0)

        # Oversized single file (> 2.9 MB) rejected
        big_file_dir = self.tmp / 'big_file_ingest'
        big_file_dir.mkdir()
        big_data = b'b' * (colab_bridge.MAX_FILE_BYTES + 1)
        (big_file_dir / 'preds.bin').write_bytes(big_data)
        write_json(big_file_dir / 'manifest.json', {
            **direct_id, 'state': 'completed', 'metrics': {'bacc': 0.9},
            'files': [{'name': 'preds.bin', 'sha256': hashlib.sha256(big_data).hexdigest()}],
        })
        rc_big = colab_bridge.main([
            '--split', 'val', '--split-file', str(self.split_file),
            '--expect-train-val-sha256', expected_tv_sha, *direct_flags,
            '--output-dir', str(self.tmp / 'big_out'), '--ingest-dir', str(big_file_dir),
        ])
        self.assertNotEqual(rc_big, 0)

    # ------------------------------------------------------------------
    # Round 3 Mandatory Targeted Unit Tests (Closing All 6 Scenarios)
    # ------------------------------------------------------------------

    def test_r3_partial_pretest_and_legacy_unverified_rejected_at_pretest_and_freeze(self):
        """[R3-BLOCKER 1 & R3-MAJOR 4] Partial pretest-check (without snapshot_digest or qa_message_id)
        rejected on pass; --legacy-unverified rejected by BOTH freeze and freeze --rebind-legacy."""
        self._bootstrap_study(do_pretest=False, do_freeze=False)
        snap = study.snapshot(self.study_root)

        # 1. Partial triple without snapshot_digest -> rejected even if code untouched or modified!
        r_partial = self._run_cli(
            'pretest-check', '--root', str(self.study_root),
            '--reviewer', 'qa-r3', '--verdict', 'pass', '--summary', 'partial only',
            '--expect-route-id', snap['route_id'],
            '--expect-split-hash', snap['split_hash'],
            '--expect-val-run-ids', ','.join(snap['val_run_ids']),
            '--qa-message-id', 'msg-r3-1',
        )
        self.assertEqual(r_partial.returncode, 1)

        # 2. Full snapshot_digest but missing qa_message_id -> rejected!
        r_no_qa = self._run_cli(
            'pretest-check', '--root', str(self.study_root),
            '--reviewer', 'qa-r3', '--verdict', 'pass', '--summary', 'missing qa id',
            '--expect-snapshot-digest', snap['snapshot_digest'],
        )
        self.assertEqual(r_no_qa.returncode, 1)

        # 3. --legacy-unverified stores record for diagnostics only, rejected by BOTH freeze & freeze --rebind-legacy!
        r_leg = self._run_cli(
            'pretest-check', '--root', str(self.study_root),
            '--reviewer', 'qa-r3', '--verdict', 'pass', '--summary', 'legacy diag',
            '--legacy-unverified',
        )
        self.assertEqual(r_leg.returncode, 0, r_leg.stdout + r_leg.stderr)
        self.assertFalse(json.loads(r_leg.stdout)['verified_full_snapshot'])

        r_frz_leg = self._run_cli(
            'freeze', '--root', str(self.study_root),
            '--entries', 'baseline', '--statement', 'should reject legacy-unverified',
        )
        self.assertEqual(r_frz_leg.returncode, 1)
        self.assertIsNone(load_state(self.study_root)['frozen'])

        # Simulate legacy frozen state (test_looks=0, tests=[]) -> freeze --rebind-legacy ALSO rejects legacy-unverified!
        st = load_state(self.study_root)
        st['frozen'] = {
            'route_revision': 1, 'entries': ['baseline'],
            'run_ids_by_entry': {'baseline': st['valid_entries']['baseline']['run_ids']},
            'statement': 'legacy', 'time': '2026-01-01T00:00:00+00:00',
        }
        write_json(self.study_root / 'state.json', st)
        r_rebind_leg = self._run_cli('freeze', '--root', str(self.study_root), '--rebind-legacy')
        self.assertEqual(r_rebind_leg.returncode, 1)

    def test_r3_multiseed_test_rechecks_snapshot_before_seed2_stops_on_input_mutation(self):
        """[R3-BLOCKER 2] 2-seed test mutates declared input_paths at end of seed 1 ->
        seed 2 blocked before spawn (launches==1, status=failed, quota_consumed=True, exit=1)."""
        shared_input = self.tmp / 'shared_input.json'
        shared_input.write_text('{"version": 1}\n', encoding='utf-8')

        # Evaluator mutates shared_input on seed 0 as it finishes!
        (self.code / 'evaluate_test.py').write_text(
            'import argparse, json, os\n'
            'from pathlib import Path\n'
            'from synth_data import simulate_eval\n'
            'p = argparse.ArgumentParser()\n'
            'p.add_argument("--run-dir", required=True)\n'
            'p.add_argument("--output", required=True)\n'
            'p.add_argument("--counter-file", required=True)\n'
            'p.add_argument("--mutate-file", required=True)\n'
            'args = p.parse_args()\n'
            'with Path(args.counter_file).open("a", encoding="utf-8") as cf:\n'
            '    cf.write(f"{os.getpid()}\\n")\n'
            'ckpt = json.loads((Path(args.run_dir) / "model.json").read_text(encoding="utf-8"))\n'
            'res = simulate_eval(ckpt["model"], "test", int(ckpt["seed"]))\n'
            'out_dir = Path(args.output)\n'
            'out_dir.mkdir(parents=True, exist_ok=True)\n'
            'with (out_dir / "cases.jsonl").open("w", encoding="utf-8", newline="\\n") as fh:\n'
            '    for row in res["cases"]:\n'
            '        fh.write(json.dumps(row) + "\\n")\n'
            'payload = {"metrics": {"bacc": res["bacc"], "macro_f1": res["macro_f1"]}}\n'
            '(out_dir / "result.json").write_text(json.dumps(payload, indent=2) + "\\n", encoding="utf-8")\n'
            'if int(ckpt["seed"]) == 0:\n'
            '    Path(args.mutate_file).write_text("{\\"version\\": 2}\\n", encoding="utf-8")\n',
            encoding='utf-8',
        )

        cfg = _make_config(self.project, self.code, self.data, self.plan)
        cfg['study_id'] = 'lock-study'
        cfg['seeds'] = [0, 1]
        cfg['input_paths'] = [str(shared_input)]
        cfg['data']['split_reference'] = str(self.split_file)
        cfg['split_audit']['command'] = [
            '{python}', 'audit_split.py', '--output', '{output}', '--split-file', str(self.split_file),
        ]
        cfg['test']['command'] = [
            '{python}', 'evaluate_test.py',
            '--run-dir', '{run_dir}', '--output', '{output}',
            '--counter-file', str(self.counter_file),
            '--mutate-file', str(shared_input),
        ]
        cfg_path = self.tmp / 'multi-seed-cfg.json'
        write_json(cfg_path, cfg)

        study.init(self.study_root, cfg_path, authorization='r3 multiseed')
        study.audit(self.study_root)
        study.run_entry(self.study_root, 'baseline', 0, phase='formal')
        study.run_entry(self.study_root, 'baseline', 1, phase='formal')
        snap = study.snapshot(self.study_root)
        study.pretest_check(
            self.study_root, 'qa-r3', 'pass', 'checked 2 seeds',
            expect_snapshot_digest=snap['snapshot_digest'], qa_message_id='msg-ms-1',
        )
        study.freeze(self.study_root, ['baseline'], 'freeze 2-seed baseline')

        r = self._run_cli('test', '--root', str(self.study_root), '--entry', 'baseline')
        self.assertEqual(r.returncode, 1, f'Expected exit 1 on mid-seed drift: {r.stdout}')
        rec = json.loads(r.stdout)
        self.assertEqual(rec['status'], 'failed')
        self.assertTrue(rec['quota_consumed'])
        self.assertIn('drift_detected_before_seed', rec['error'])
        self.assertEqual(self._exec_count(), 1, 'Seed 2 MUST NOT spawn after seed 1 mutated input_paths')

    def test_r3_finalize_rejects_post_freeze_config_policy_downgrade(self):
        """[R3-BLOCKER 3] Editing live config.json test.policy from locked to none after freeze
        MUST cause finalize to exit 1 without finalizing."""
        self._bootstrap_study(do_pretest=True, do_freeze=True)
        cfg_path = self.study_root / 'config.json'
        cfg = read_json(cfg_path)
        cfg['test'] = {'policy': 'none', 'rationale': 'tampered downgrade'}
        write_json(cfg_path, cfg)

        r = self._run_cli('finalize', '--root', str(self.study_root))
        self.assertEqual(r.returncode, 1, f'Expected exit 1 on policy downgrade: {r.stdout}')
        self.assertIn('config.json', r.stdout)
        st = load_state(self.study_root)
        self.assertNotEqual(st['status'], 'finalized')
        self.assertIsNone(st.get('finalized_at'))

    def test_r3_colab_bridge_gzip_phi_stale_remote_id_and_auto_env_split_hash(self):
        """[R3-BLOCKER 4] (a) predictions_val.csv.gz with patient_name rejected (exit 1, no result.json),
        (b) stale remote_run_id in manifest/result rejected (exit 1, no result.json),
        (c) auto-consumes ME_TRAIN_VAL_SPLIT_SHA256 without explicit CLI flag."""
        bridge = SCRIPTS_DIR / 'colab_bridge.py'
        splits_raw = read_json(self.split_file)
        expected_tv_sha = colab_bridge.compute_train_val_split_sha256(splits_raw)

        # (a) Gzipped CSV containing PHI column patient_name -> rejected, ZERO result.json
        gz_dir = self.tmp / 'gz_phi_ingest'
        gz_dir.mkdir()
        gz_bytes = gzip.compress(b'case_id,patient_name,prob\nP061,Jane Doe,0.88\n')
        (gz_dir / 'predictions_val.csv.gz').write_bytes(gz_bytes)
        write_json(gz_dir / 'manifest.json', {
            'remote_run_id': 'colab-gz-1', 'run_id': 'r-gz-1', 'entry_id': 'baseline', 'seed': 0, 'split': 'val',
            'state': 'completed',
            'metrics': {'bacc': 0.88},
            'files': [{'name': 'predictions_val.csv.gz', 'sha256': hashlib.sha256(gz_bytes).hexdigest()}],
        })
        gz_out = self.tmp / 'gz_phi_out'
        r_gz = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', str(bridge),
             '--split', 'val', '--split-file', str(self.split_file),
             '--output-dir', str(gz_out), '--ingest-dir', str(gz_dir),
             '--remote-run-id', 'colab-gz-1', '--run-id', 'r-gz-1', '--entry', 'baseline', '--seed', '0'],
            env={**os.environ, 'ME_TRAIN_VAL_SPLIT_SHA256': expected_tv_sha},
            capture_output=True, text=True, encoding='utf-8',
        )
        self.assertEqual(r_gz.returncode, 1, r_gz.stdout + r_gz.stderr)
        self.assertFalse((gz_out / 'result.json').exists())
        self.assertFalse((gz_out / 'predictions_val.csv.gz').exists())

        # (b) Stale remote_run_id in manifest.json -> rejected, ZERO result.json
        stale_dir = self.tmp / 'stale_ingest'
        stale_dir.mkdir()
        clean_gz = gzip.compress(b'case_id,pred,prob\nP061,1,0.89\n')
        (stale_dir / 'predictions_val.csv.gz').write_bytes(clean_gz)
        write_json(stale_dir / 'manifest.json', {
            'remote_run_id': 'colab-STALE-OLD-999', 'run_id': 'r-stale-1', 'entry_id': 'baseline', 'seed': 0, 'split': 'val',
            'state': 'completed',
            'metrics': {'bacc': 0.89},
            'files': [{'name': 'predictions_val.csv.gz', 'sha256': hashlib.sha256(clean_gz).hexdigest()}],
        })
        stale_out = self.tmp / 'stale_out'
        r_stale = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', str(bridge),
             '--split', 'val', '--split-file', str(self.split_file),
             '--output-dir', str(stale_out), '--ingest-dir', str(stale_dir),
             '--remote-run-id', 'colab-CURRENT-123', '--run-id', 'r-stale-1', '--entry', 'baseline', '--seed', '0'],
            env={**os.environ, 'ME_TRAIN_VAL_SPLIT_SHA256': expected_tv_sha},
            capture_output=True, text=True, encoding='utf-8',
        )
        self.assertEqual(r_stale.returncode, 1, r_stale.stdout + r_stale.stderr)
        self.assertFalse((stale_out / 'result.json').exists())

        # (c) Auto-consumes ME_TRAIN_VAL_SPLIT_SHA256 via controller.py run without CLI digest flag!
        ok_dir = self.tmp / 'ok_auto_env_ingest'
        ok_dir.mkdir()
        (ok_dir / 'predictions_val.csv.gz').write_bytes(clean_gz)
        write_json(ok_dir / 'manifest.json', {
            'remote_run_id': 'colab-auto-env-1',
            'state': 'completed',
            'metrics': {'bacc': 0.89, 'macro_f1': 0.87},
            'files': [{'name': 'predictions_val.csv.gz', 'sha256': hashlib.sha256(clean_gz).hexdigest()}],
        })
        auto_wrap = self.code / 'run_auto_env_bridge.py'
        auto_wrap.write_text(
            'import argparse, json, os, subprocess, sys\n'
            'from pathlib import Path\n'
            'p = argparse.ArgumentParser()\n'
            'p.add_argument("--bridge", required=True)\n'
            'p.add_argument("--split-file", required=True)\n'
            'p.add_argument("--ingest-dir", required=True)\n'
            'args = p.parse_args()\n'
            'mpath = Path(args.ingest_dir) / "manifest.json"\n'
            'doc = json.loads(mpath.read_text(encoding="utf-8"))\n'
            'doc.update({"run_id": os.environ["ME_RUN_ID"], "entry_id": os.environ["ME_ENTRY_ID"],\n'
            '            "seed": int(os.environ["ME_SEED"]), "split": "val"})\n'
            'mpath.write_text(json.dumps(doc, indent=2) + "\\n", encoding="utf-8")\n'
            'r = subprocess.run([sys.executable, "-B", "-X", "utf8", args.bridge,\n'
            '    "--split", "val", "--split-file", args.split_file, "--ingest-dir", args.ingest_dir,\n'
            '    "--remote-run-id", "colab-auto-env-1"])\n'
            'sys.exit(r.returncode)\n',
            encoding='utf-8',
        )
        cfg = _make_config(self.project, self.code, self.data, self.plan)
        cfg['study_id'] = 'colab-auto-env'
        cfg['seeds'] = [0]
        cfg['data']['split_reference'] = str(self.split_file)
        cfg['split_audit']['command'] = [
            '{python}', 'audit_split.py', '--output', '{output}', '--split-file', str(self.split_file),
        ]
        cfg['entries'] = [{
            'id': 'baseline', 'role': 'baseline', 'description': 'auto env split hash',
            'command': [
                '{python}', 'run_auto_env_bridge.py', '--bridge', str(bridge),
                '--split-file', str(self.split_file), '--ingest-dir', str(ok_dir),
            ],
        }]
        cfg_path = self.tmp / 'auto-env-cfg.json'
        write_json(cfg_path, cfg)
        study.init(self.study_root, cfg_path, authorization='r3 colab auto env')
        study.audit(self.study_root)
        r_run = self._run_cli('run', '--root', str(self.study_root), '--entry', 'baseline', '--seed', '0')
        self.assertEqual(r_run.returncode, 0, r_run.stdout + r_run.stderr)
        run_rec = json.loads(r_run.stdout)
        self.assertEqual(run_rec['status'], 'completed')
        self.assertEqual(run_rec['remote_run_id'], 'colab-auto-env-1')

    def test_r3_multimodal_no_project_sync_zero_parent_writes_and_explicit_sync_project(self):
        """[R3-MAJOR 2] --no-project-sync runs full lifecycle with ZERO bytes touched/created on
        parent PROJECT.md and 01_analysis/README.md; sync-project explicitly syncs when called."""
        proj_md = self.project / 'PROJECT.md'
        parent_readme = self.project / '01_analysis' / 'README.md'
        orig_proj_bytes = proj_md.read_bytes()
        self.assertFalse(parent_readme.exists())

        cfg = _make_config(self.project, self.code, self.data, self.plan)
        cfg['study_id'] = 'modality-oct'
        cfg['seeds'] = [0]
        cfg['data']['split_reference'] = str(self.split_file)
        cfg['split_audit']['command'] = [
            '{python}', 'audit_split.py', '--output', '{output}', '--split-file', str(self.split_file),
        ]
        cfg['test']['command'] = [
            '{python}', 'evaluate_test.py', '--run-dir', '{run_dir}', '--output', '{output}',
            '--counter-file', str(self.counter_file),
        ]
        cfg_path = self.tmp / 'mm-cfg.json'
        write_json(cfg_path, cfg)
        mm_root = self.project / '01_analysis' / 'modality-oct'

        self.assertEqual(self._run_cli('init', '--root', str(mm_root), '--config', str(cfg_path), '--no-project-sync').returncode, 0)
        self.assertEqual(self._run_cli('audit', '--root', str(mm_root)).returncode, 0)
        self.assertEqual(self._run_cli('run', '--root', str(mm_root), '--entry', 'baseline', '--seed', '0').returncode, 0)
        snap = json.loads(self._run_cli('snapshot', '--root', str(mm_root)).stdout)
        self.assertEqual(self._run_cli(
            'pretest-check', '--root', str(mm_root), '--reviewer', 'qa-mm', '--verdict', 'pass',
            '--summary', 'mm clean', '--expect-snapshot-digest', snap['snapshot_digest'],
            '--qa-message-id', 'msg-mm-1',
        ).returncode, 0)
        self.assertEqual(self._run_cli(
            'freeze', '--root', str(mm_root), '--entries', 'baseline', '--statement', 'freeze mm',
        ).returncode, 0)
        self.assertEqual(self._run_cli('test', '--root', str(mm_root), '--entry', 'baseline').returncode, 0)
        self.assertEqual(self._run_cli('finalize', '--root', str(mm_root)).returncode, 0)

        # Parent PROJECT.md and 01_analysis/README.md MUST have ZERO bytes touched/created!
        self.assertEqual(proj_md.read_bytes(), orig_proj_bytes, 'Parent PROJECT.md must remain untouched')
        self.assertFalse(parent_readme.exists(), 'Parent 01_analysis/README.md must not be created')
        self.assertTrue((mm_root / 'README.md').is_file(), 'Local study README.md should record summary')

        # Explicit sync-project syncs cleanly to parent project!
        r_sync = self._run_cli('sync-project', '--root', str(mm_root), '--note', 'joint multimodal convergence')
        self.assertEqual(r_sync.returncode, 0, r_sync.stdout + r_sync.stderr)
        self.assertTrue(parent_readme.is_file())
        self.assertIn('modality-oct', parent_readme.read_text(encoding='utf-8'))
        self.assertIn('joint multimodal convergence', proj_md.read_text(encoding='utf-8'))

    def test_r3_multiseed_per_seed_remote_handles_and_receipt_kind_provenance(self):
        """[R3-MAJOR 3] Multi-seed remote handles (remote_execution_<seed>.json / remote_runs[seed])
        block reconciliation until ALL running seeds have terminal receipts, and explicitly distinguish
        provider_receipt_verified vs operator_local_attestation (quota_consumed=True in both)."""
        self._bootstrap_study()
        dead = _dead_pid()

        # Case A: 2 running seeds -> single-seed receipt blocked; both seeds with provider proof -> provider_receipt_verified
        tid1, tdir1 = self._inject_in_flight_record(
            'baseline', dead, create_dir=True, create_run_subdirs=True, spawned=True, phase='spawned',
        )
        run_id_b = load_state(self.study_root)['frozen']['run_ids_by_entry']['baseline'][0]
        write_json(tdir1 / run_id_b / 'remote_execution_0.json', {
            'provider': 'colab', 'remote_run_id': 'rem-seed-0', 'run_id': run_id_b, 'seed': 0, 'state': 'running',
        })
        write_json(tdir1 / run_id_b / 'remote_execution_1.json', {
            'provider': 'colab', 'remote_run_id': 'rem-seed-1', 'run_id': run_id_b, 'seed': 1, 'state': 'running',
        })

        from medexp.common import digest_json
        rcpt0_core = {
            'provider': 'colab', 'remote_run_id': 'rem-seed-0', 'run_id': run_id_b,
            'seed': 0, 'state': 'terminated', 'provider_event_id': 'evt-colab-0', 'signature': 'forged-local-sig-0',
        }
        rcpt0_core['provider_receipt_sha256'] = digest_json(rcpt0_core)
        rcpt0 = self.tmp / 'rcpt_seed0.json'
        write_json(rcpt0, rcpt0_core)
        # Only seed 0 receipt supplied while seed 1 is still running -> MUST block!
        r_partial = self._run_cli(
            'reconcile-test', '--root', str(self.study_root), '--test-id', tid1,
            '--confirm-remote-terminated', '--remote-terminal-receipt', str(rcpt0),
        )
        self.assertEqual(r_partial.returncode, 1)

        rcpt1_core = {
            'provider': 'colab', 'remote_run_id': 'rem-seed-1', 'run_id': run_id_b,
            'seed': 1, 'state': 'terminated', 'provider_event_id': 'evt-colab-1', 'signature': 'forged-local-sig-1',
        }
        rcpt1_core['provider_receipt_sha256'] = digest_json(rcpt1_core)
        rcpt1 = self.tmp / 'rcpt_seed1.json'
        write_json(rcpt1, rcpt1_core)
        r_prov = self._run_cli(
            'reconcile-test', '--root', str(self.study_root), '--test-id', tid1,
            '--confirm-remote-terminated',
            '--remote-terminal-receipt', str(rcpt0),
            '--remote-terminal-receipt', str(rcpt1),
        )
        self.assertEqual(r_prov.returncode, 0, r_prov.stdout + r_prov.stderr)
        prov_doc = json.loads(r_prov.stdout)
        # Local JSON receipts MUST always be labeled operator_local_attestation (NEVER provider_receipt_verified)!
        self.assertEqual(prov_doc['receipt_kind'], 'operator_local_attestation')
        self.assertNotEqual(prov_doc['receipt_kind'], 'provider_receipt_verified')
        self.assertTrue(prov_doc['quota_consumed'])
        self.assertEqual(set(prov_doc['test_record']['remote_runs'].keys()), {'0', '1'})
        for sk in ('0', '1'):
            self.assertFalse(prov_doc['test_record']['remote_runs'][sk]['provider_verified'])
            self.assertEqual(prov_doc['test_record']['remote_runs'][sk]['receipt_kind'], 'operator_local_attestation')

        # Case B: Operator-only receipt without provider proof -> operator_local_attestation (still quota_consumed=True)
        tid2, tdir2 = self._inject_in_flight_record(
            'proposed_v1', dead, create_dir=True, create_run_subdirs=True,
            spawned=True, phase='spawned', proc_create_token='dead-old-token-r3',
        )
        run_id_p = load_state(self.study_root)['frozen']['run_ids_by_entry']['proposed_v1'][0]
        write_json(tdir2 / run_id_p / 'remote_execution_0.json', {
            'provider': 'colab', 'remote_run_id': 'rem-op-0', 'run_id': run_id_p, 'seed': 0, 'state': 'running',
        })
        op_rcpt = self.tmp / 'op_rcpt.json'
        write_json(op_rcpt, {'remote_run_id': 'rem-op-0', 'state': 'terminated'})
        r_op = self._run_cli(
            'reconcile-test', '--root', str(self.study_root), '--test-id', tid2,
            '--confirm-remote-terminated', '--remote-terminal-receipt', str(op_rcpt),
        )
        self.assertEqual(r_op.returncode, 0, r_op.stdout + r_op.stderr)
        op_doc = json.loads(r_op.stdout)
        self.assertEqual(op_doc['receipt_kind'], 'operator_local_attestation')
        self.assertTrue(op_doc['quota_consumed'])
        self.assertFalse(op_doc['allows_rerun'])

    def test_r4_colab_bridge_rejects_omitted_remote_run_id_and_missing_manifest_identity_fields(self):
        """[Round 4 BLOCKER] (1) controller.py run omitting --remote-run-id with old manifest.json
        MUST fail (exit 1), write no result.json, and NOT register valid_entries;
        (2) matching --remote-run-id with manifest.json missing ANY of run_id/entry_id/seed/split
        MUST fail (exit 1) and write no result.json."""
        bridge = SCRIPTS_DIR / 'colab_bridge.py'
        splits_raw = read_json(self.split_file)
        expected_tv_sha = colab_bridge.compute_train_val_split_sha256(splits_raw)

        # (1) controller.py init -> audit -> run omitting --remote-run-id with stale manifest.json
        old_ingest = self.tmp / 'old_stale_ingest'
        old_ingest.mkdir()
        preds = b'case_id,pred,prob\nP061,1,0.92\n'
        (old_ingest / 'predictions.csv').write_bytes(preds)
        write_json(old_ingest / 'manifest.json', {
            'remote_run_id': 'colab-OLD-STALE-001',
            'run_id': 'r-old-run',
            'entry_id': 'baseline',
            'seed': 0,
            'split': 'val',
            'state': 'completed',
            'metrics': {'bacc': 0.92, 'macro_f1': 0.90},
            'files': [{'name': 'predictions.csv', 'sha256': hashlib.sha256(preds).hexdigest()}],
        })
        cfg = _make_config(self.project, self.code, self.data, self.plan)
        cfg['study_id'] = 'colab-no-rem-id'
        cfg['seeds'] = [0]
        cfg['data']['split_reference'] = str(self.split_file)
        cfg['split_audit']['command'] = [
            '{python}', 'audit_split.py', '--output', '{output}', '--split-file', str(self.split_file),
        ]
        cfg['entries'] = [{
            'id': 'baseline', 'role': 'baseline', 'description': 'omits --remote-run-id',
            'command': [
                '{python}', str(bridge), '--split', 'val',
                '--split-file', str(self.split_file),
                '--ingest-dir', str(old_ingest),
            ],
        }]
        cfg_path = self.tmp / 'no-rem-cfg.json'
        write_json(cfg_path, cfg)
        self.assertEqual(self._run_cli('init', '--root', str(self.study_root), '--config', str(cfg_path)).returncode, 0)
        self.assertEqual(self._run_cli('audit', '--root', str(self.study_root)).returncode, 0)

        r_run = self._run_cli('run', '--root', str(self.study_root), '--entry', 'baseline', '--seed', '0')
        self.assertEqual(r_run.returncode, 1, f'Expected failure when --remote-run-id omitted: {r_run.stdout}')
        rec = json.loads(r_run.stdout)
        self.assertEqual(rec['status'], 'failed')
        run_dir = self.study_root / 'runs' / rec['run_id']
        self.assertFalse((run_dir / 'result.json').exists(), 'result.json MUST NOT be created')
        self.assertNotIn('baseline', load_state(self.study_root)['valid_entries'])

        # (2) Matching --remote-run-id, but manifest.json omits EACH of run_id, entry_id, seed, split!
        base_manifest = {
            'remote_run_id': 'colab-match-007',
            'run_id': 'r-cur-007',
            'entry_id': 'baseline',
            'seed': 0,
            'split': 'val',
            'state': 'completed',
            'metrics': {'bacc': 0.91},
            'files': [{'name': 'predictions.csv', 'sha256': hashlib.sha256(preds).hexdigest()}],
        }
        for missing_key in ('run_id', 'entry_id', 'seed', 'split'):
            m_dir = self.tmp / f'missing_{missing_key}_ingest'
            m_dir.mkdir()
            (m_dir / 'predictions.csv').write_bytes(preds)
            bad_m = dict(base_manifest)
            bad_m.pop(missing_key)
            write_json(m_dir / 'manifest.json', bad_m)
            out_d = self.tmp / f'missing_{missing_key}_out'
            r = subprocess.run(
                [sys.executable, '-B', '-X', 'utf8', str(bridge),
                 '--split', 'val', '--split-file', str(self.split_file),
                 '--output-dir', str(out_d), '--ingest-dir', str(m_dir),
                 '--remote-run-id', 'colab-match-007',
                 '--run-id', 'r-cur-007', '--entry', 'baseline', '--seed', '0'],
                env={**os.environ, 'ME_TRAIN_VAL_SPLIT_SHA256': expected_tv_sha},
                capture_output=True, text=True, encoding='utf-8',
            )
            self.assertEqual(r.returncode, 1, f'Missing {missing_key} must exit 1: {r.stdout}\n{r.stderr}')
            self.assertFalse((out_d / 'result.json').exists(), f'result.json must not exist when {missing_key} missing')

    def test_split_audit_verify_on_snapshot_config_validation(self):
        """validate_config accepts omitted/bool verify_on_snapshot and rejects any non-bool value."""
        from medexp.config import validate_config

        cfg = _make_config(self.project, self.code, self.data, self.plan)
        self.assertIs(validate_config(cfg), cfg)

        for valid_val in (False, True):
            c_ok = json.loads(json.dumps(cfg))
            c_ok['split_audit']['verify_on_snapshot'] = valid_val
            self.assertIs(validate_config(c_ok), c_ok)

        for bad_val in ('true', 'false', 1, 0, None, [], {}):
            c_bad = json.loads(json.dumps(cfg))
            c_bad['split_audit']['verify_on_snapshot'] = bad_val
            with self.assertRaises(GateError) as ctx:
                validate_config(c_bad)
            self.assertIn('verify_on_snapshot', str(ctx.exception))

        # Tampered config.json on disk with non-bool verify_on_snapshot MUST fail snapshot without running audit
        audit_log = self.tmp / 'nonbool_audit_calls.jsonl'
        (self.code / 'audit_split.py').write_text(
            'import argparse, json, os\n'
            'from pathlib import Path\n'
            'p = argparse.ArgumentParser()\n'
            'p.add_argument("--output", required=True)\n'
            'p.add_argument("--split-file", required=True)\n'
            'p.add_argument("--call-log", required=True)\n'
            'args = p.parse_args()\n'
            'with Path(args.call_log).open("a", encoding="utf-8") as fh:\n'
            '    fh.write(json.dumps({"phase": os.environ.get("ME_PHASE")}) + "\\n")\n'
            'data = json.loads(Path(args.split_file).read_text(encoding="utf-8"))\n'
            'Path(args.output).write_text(json.dumps(data) + "\\n", encoding="utf-8")\n',
            encoding='utf-8',
        )
        c_run = _make_config(self.project, self.code, self.data, self.plan)
        c_run['study_id'] = 'nonbool-snap-study'
        c_run['seeds'] = [0]
        c_run['data']['split_reference'] = str(self.split_file)
        c_run['split_audit']['command'] = [
            '{python}', 'audit_split.py', '--output', '{output}',
            '--split-file', str(self.split_file), '--call-log', str(audit_log),
        ]
        cfg_path = self.tmp / 'nonbool-cfg.json'
        write_json(cfg_path, c_run)
        study.init(self.study_root, cfg_path, authorization='nonbool test')
        study.audit(self.study_root)
        calls_after_audit = len(audit_log.read_text(encoding='utf-8').splitlines())
        self.assertEqual(calls_after_audit, 1)

        disk_cfg = read_json(self.study_root / 'config.json')
        disk_cfg['split_audit']['verify_on_snapshot'] = 'true'
        write_json(self.study_root / 'config.json', disk_cfg)
        r_bad = self._run_cli('snapshot', '--root', str(self.study_root))
        self.assertEqual(r_bad.returncode, 1, r_bad.stdout + r_bad.stderr)
        self.assertIn('verify_on_snapshot', r_bad.stdout)
        self.assertEqual(len(audit_log.read_text(encoding='utf-8').splitlines()), 1,
                         'Invalid verify_on_snapshot must fail validation before spawning audit_verify')

    def test_split_audit_verify_on_snapshot_default_omitted_skips_live_audit(self):
        """When split_audit.verify_on_snapshot is omitted (or False), snapshot MUST NOT spawn live audit."""
        audit_log = self.tmp / 'default_audit_calls.jsonl'
        (self.code / 'audit_split.py').write_text(
            'import argparse, json, os\n'
            'from pathlib import Path\n'
            'p = argparse.ArgumentParser()\n'
            'p.add_argument("--output", required=True)\n'
            'p.add_argument("--split-file", required=True)\n'
            'p.add_argument("--call-log", required=True)\n'
            'args = p.parse_args()\n'
            'with Path(args.call_log).open("a", encoding="utf-8") as fh:\n'
            '    fh.write(json.dumps({"phase": os.environ.get("ME_PHASE")}) + "\\n")\n'
            'data = json.loads(Path(args.split_file).read_text(encoding="utf-8"))\n'
            'Path(args.output).write_text(json.dumps(data) + "\\n", encoding="utf-8")\n',
            encoding='utf-8',
        )
        cfg = _make_config(self.project, self.code, self.data, self.plan)
        cfg['study_id'] = 'default-snap-study'
        cfg['seeds'] = [0]
        cfg['data']['split_reference'] = str(self.split_file)
        cfg['split_audit']['command'] = [
            '{python}', 'audit_split.py', '--output', '{output}',
            '--split-file', str(self.split_file), '--call-log', str(audit_log),
        ]
        self.assertNotIn('verify_on_snapshot', cfg['split_audit'])
        cfg_path = self.tmp / 'default-snap-cfg.json'
        write_json(cfg_path, cfg)
        study.init(self.study_root, cfg_path, authorization='default snap test')
        study.audit(self.study_root)
        self.assertEqual(len(audit_log.read_text(encoding='utf-8').splitlines()), 1)

        r_snap = self._run_cli('snapshot', '--root', str(self.study_root))
        self.assertEqual(r_snap.returncode, 0, r_snap.stdout + r_snap.stderr)
        calls = [json.loads(ln) for ln in audit_log.read_text(encoding='utf-8').splitlines() if ln.strip()]
        self.assertEqual(len(calls), 1, 'Default omitted verify_on_snapshot must NOT call audit_verify')
        self.assertEqual(calls[0]['phase'], 'audit')

        # Explicit False behaves identically
        disk_cfg = read_json(self.study_root / 'config.json')
        disk_cfg['split_audit']['verify_on_snapshot'] = False
        write_json(self.study_root / 'config.json', disk_cfg)
        r_snap_f = self._run_cli('snapshot', '--root', str(self.study_root))
        self.assertEqual(r_snap_f.returncode, 0, r_snap_f.stdout + r_snap_f.stderr)
        calls_f = [json.loads(ln) for ln in audit_log.read_text(encoding='utf-8').splitlines() if ln.strip()]
        self.assertEqual(len(calls_f), 1, 'Explicit verify_on_snapshot=False must NOT call audit_verify')

    def test_split_audit_verify_on_snapshot_true_zero_writes_and_rejects_tampered_artifact(self):
        """When split_audit.verify_on_snapshot is True:
        1) Valid fixture snapshot exits 0, calls ME_PHASE=audit_verify with PYTHONDONTWRITEBYTECODE=1
           and external TMP/TEMP outside study/project/code roots, and leaves project tree 100% unchanged
           (zero .control.lock, zero __pycache__, zero temp files);
        2) Tampered registered artifact (tau_95 modified, embedded calibration_digest unchanged) and
           missing artifact are rejected at snapshot (exit 1) with diagnostic reason and zero writes."""
        audit_log = self.tmp / 'verify_snap_calls.jsonl'
        ext_tmp = self.tmp / 'ext_system_tmp'
        ext_tmp.mkdir()

        # Sibling module imported by audit_split.py to verify PYTHONDONTWRITEBYTECODE=1 blocks __pycache__
        (self.code / 'cal_verify_helper.py').write_text(
            'import hashlib, json\n'
            'from pathlib import Path\n'
            'def verify_calibrations(study_root: Path) -> None:\n'
            '    state = json.loads((study_root / "state.json").read_text(encoding="utf-8"))\n'
            '    for eid, info in (state.get("valid_entries") or {}).items():\n'
            '        for rid in info.get("run_ids") or []:\n'
            '            cal_path = study_root / "runs" / rid / "calibration.json"\n'
            '            if not cal_path.is_file():\n'
            '                raise RuntimeError(f"missing calibration artifact: {cal_path.name}")\n'
            '            doc = json.loads(cal_path.read_text(encoding="utf-8"))\n'
            '            expected = hashlib.sha256(f"tau_95={doc[\'tau_95\']:.6f}".encode("utf-8")).hexdigest()\n'
            '            if doc.get("calibration_digest") != expected:\n'
            '                raise RuntimeError("calibration_digest mismatch")\n',
            encoding='utf-8',
        )
        (self.code / 'audit_split.py').write_text(
            'import argparse, json, os, sys, tempfile\n'
            'from pathlib import Path\n'
            'from cal_verify_helper import verify_calibrations\n'
            'p = argparse.ArgumentParser()\n'
            'p.add_argument("--output", required=True)\n'
            'p.add_argument("--split-file", required=True)\n'
            'p.add_argument("--call-log", required=True)\n'
            'args = p.parse_args()\n'
            'phase = os.environ.get("ME_PHASE")\n'
            'with tempfile.NamedTemporaryFile(prefix="audit-scratch-", delete=False) as tf:\n'
            '    tf.write(b"ok")\n'
            '    scratch_path = tf.name\n'
            'with Path(args.call_log).open("a", encoding="utf-8") as fh:\n'
            '    fh.write(json.dumps({\n'
            '        "phase": phase,\n'
            '        "dont_write_bytecode": sys.dont_write_bytecode,\n'
            '        "env_dont_write_bytecode": os.environ.get("PYTHONDONTWRITEBYTECODE"),\n'
            '        "tmp": os.environ.get("TMP"),\n'
            '        "temp": os.environ.get("TEMP"),\n'
            '        "tmpdir": os.environ.get("TMPDIR"),\n'
            '        "scratch_path": scratch_path,\n'
            '    }) + "\\n")\n'
            'if phase == "audit_verify":\n'
            '    try:\n'
            '        verify_calibrations(Path(os.environ["ME_STUDY_ROOT"]))\n'
            '    except RuntimeError as exc:\n'
            '        sys.stderr.write(str(exc) + "\\n")\n'
            '        raise SystemExit(2)\n'
            'data = json.loads(Path(args.split_file).read_text(encoding="utf-8"))\n'
            'Path(args.output).write_text(json.dumps(data) + "\\n", encoding="utf-8")\n',
            encoding='utf-8',
        )

        cfg = _make_config(self.project, self.code, self.data, self.plan)
        cfg['study_id'] = 'verify-snap-study'
        cfg['seeds'] = [0]
        cfg['data']['split_reference'] = str(self.split_file)
        cfg['split_audit'] = {
            'command': [
                '{python}', 'audit_split.py', '--output', '{output}',
                '--split-file', str(self.split_file), '--call-log', str(audit_log),
            ],
            'timeout_seconds': 30,
            'verify_on_snapshot': True,
        }
        cfg_path = self.tmp / 'verify-snap-cfg.json'
        write_json(cfg_path, cfg)

        study.init(self.study_root, cfg_path, authorization='verify_on_snapshot test')
        study.audit(self.study_root)
        study.run_entry(self.study_root, 'baseline', 0, phase='formal')

        run_id = load_state(self.study_root)['valid_entries']['baseline']['run_ids'][0]
        cal_path = self.study_root / 'runs' / run_id / 'calibration.json'
        tau_ok = 0.42
        digest_ok = hashlib.sha256(f'tau_95={tau_ok:.6f}'.encode('utf-8')).hexdigest()
        write_json(cal_path, {'tau_95': tau_ok, 'calibration_digest': digest_ok})

        # Clean .control.lock and any __pycache__ before snapshot zero-write assertions
        lock_file = self.study_root / '.control.lock'
        if lock_file.exists():
            lock_file.unlink()
        for pyc_dir in list(self.project.rglob('__pycache__')):
            shutil.rmtree(pyc_dir, ignore_errors=True)

        def _tree_fingerprint(base: Path) -> tuple[list[str], dict[str, tuple[int, str]]]:
            dirs = sorted(p.relative_to(base).as_posix() for p in base.rglob('*') if p.is_dir())
            files = {
                p.relative_to(base).as_posix(): (p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest())
                for p in sorted(base.rglob('*')) if p.is_file()
            }
            return dirs, files

        ctrl = SCRIPTS_DIR / 'controller.py'
        # Caller intentionally sets PYTHONDONTWRITEBYTECODE='' and points TMPDIR/TMP inside study/code roots
        # while TEMP is external; controller MUST enforce PYTHONDONTWRITEBYTECODE=1 and external temp dir.
        caller_env = dict(os.environ)
        caller_env['PYTHONDONTWRITEBYTECODE'] = ''
        caller_env['TMPDIR'] = str(self.code)
        caller_env['TMP'] = str(self.study_root)
        caller_env['TEMP'] = str(ext_tmp)

        before_ok = _tree_fingerprint(self.project)
        r_ok = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', str(ctrl), 'snapshot', '--root', str(self.study_root)],
            env=caller_env, capture_output=True, text=True, encoding='utf-8',
        )
        self.assertEqual(r_ok.returncode, 0, r_ok.stdout + r_ok.stderr)
        after_ok = _tree_fingerprint(self.project)
        self.assertEqual(before_ok, after_ok, 'verify_on_snapshot=True snapshot MUST perform ZERO project writes')
        self.assertFalse(lock_file.exists(), 'snapshot MUST NOT recreate .control.lock')
        self.assertEqual(list(self.project.rglob('__pycache__')), [], 'snapshot MUST NOT create __pycache__')

        calls = [json.loads(ln) for ln in audit_log.read_text(encoding='utf-8').splitlines() if ln.strip()]
        self.assertEqual(len(calls), 2)
        last = calls[-1]
        self.assertEqual(last['phase'], 'audit_verify')
        self.assertTrue(last['dont_write_bytecode'])
        self.assertEqual(last['env_dont_write_bytecode'], '1')
        self.assertEqual(last['tmp'], last['temp'])
        self.assertEqual(last['tmp'], last['tmpdir'])
        used_tmp = Path(last['tmp']).resolve()
        self.assertFalse(used_tmp.is_relative_to(self.project.resolve()),
                         f'audit_verify temp dir must be outside project_root: {used_tmp}')
        self.assertTrue(used_tmp.is_relative_to(ext_tmp.resolve()),
                        f'audit_verify temp dir should use external temp base {ext_tmp}: {used_tmp}')
        self.assertFalse(used_tmp.exists(), 'audit_verify TemporaryDirectory must be cleaned up after snapshot')

        # Returned snapshot_digest must have exact parity with pretest-check
        snap = json.loads(r_ok.stdout)
        r_pre = self._run_cli(
            'pretest-check', '--root', str(self.study_root),
            '--reviewer', 'qa-snap-hook', '--verdict', 'pass', '--summary', 'parity verified',
            '--expect-snapshot-digest', snap['snapshot_digest'],
            '--qa-message-id', 'msg-snap-hook-1',
        )
        self.assertEqual(r_pre.returncode, 0, r_pre.stdout + r_pre.stderr)

        # Clean .control.lock created by pretest-check before testing tamper rejection zero-writes
        if lock_file.exists():
            lock_file.unlink()

        # Negative case 1 (R1-B3a): mutate tau_95 while keeping embedded calibration_digest unchanged
        write_json(cal_path, {'tau_95': 0.55, 'calibration_digest': digest_ok})
        before_tamper = _tree_fingerprint(self.project)
        r_tamper = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', str(ctrl), 'snapshot', '--root', str(self.study_root)],
            env=caller_env, capture_output=True, text=True, encoding='utf-8',
        )
        self.assertEqual(r_tamper.returncode, 1, f'Tampered artifact MUST fail snapshot: {r_tamper.stdout}')
        self.assertIn('calibration_digest mismatch', r_tamper.stdout)
        self.assertEqual(before_tamper, _tree_fingerprint(self.project),
                         'Rejected snapshot MUST perform ZERO writes to project')
        self.assertFalse(lock_file.exists())
        self.assertEqual(list(self.project.rglob('__pycache__')), [])

        # Negative case 2: missing calibration artifact
        cal_path.unlink()
        before_missing = _tree_fingerprint(self.project)
        r_missing = subprocess.run(
            [sys.executable, '-B', '-X', 'utf8', str(ctrl), 'snapshot', '--root', str(self.study_root)],
            env=caller_env, capture_output=True, text=True, encoding='utf-8',
        )
        self.assertEqual(r_missing.returncode, 1, f'Missing artifact MUST fail snapshot: {r_missing.stdout}')
        self.assertIn('missing calibration artifact', r_missing.stdout)
        self.assertEqual(before_missing, _tree_fingerprint(self.project))

        # Direct check of _external_temp_candidates OS fallback (no tempfile.gettempdir() call)
        fake_local = self.tmp / 'fake_localappdata'
        (fake_local / 'Temp').mkdir(parents=True)
        with mock.patch.dict(os.environ, {
            'TMPDIR': str(self.study_root),
            'TEMP': str(self.study_root),
            'TMP': str(self.code),
            'LOCALAPPDATA': str(fake_local),
        }, clear=False), mock.patch.object(
            tempfile, 'gettempdir', side_effect=AssertionError('must never call tempfile.gettempdir()'),
        ):
            cands = study._external_temp_candidates(
                self.study_root, read_json(self.study_root / 'config.json'), load_state(self.study_root),
            )
            self.assertTrue(cands, 'Expected at least one external temp candidate')
            for picked in cands:
                self.assertFalse(picked.resolve().is_relative_to(self.project.resolve()))

    def test_split_audit_verify_on_snapshot_zero_transient_writes_audithook(self):
        """[T4-R1-B1] Fresh-process sys.addaudithook probe confirms ZERO transient file create/write/remove
        events and ZERO directory mtime changes inside project_root across both pass and reject snapshot paths,
        even when TMPDIR points inside code_dir/study_root (with external TMP/TEMP) or ALL three point inside."""
        ext_tmp = self.tmp / 'ext_audithook_tmp'
        ext_tmp.mkdir()
        fake_local = self.tmp / 'fake_localappdata_hook'
        (fake_local / 'Temp').mkdir(parents=True)

        (self.code / 'audit_split.py').write_text(
            'import argparse, hashlib, json, os, sys\n'
            'from pathlib import Path\n'
            'p = argparse.ArgumentParser()\n'
            'p.add_argument("--output", required=True)\n'
            'p.add_argument("--split-file", required=True)\n'
            'args = p.parse_args()\n'
            'if os.environ.get("ME_PHASE") == "audit_verify":\n'
            '    st = json.loads((Path(os.environ["ME_STUDY_ROOT"]) / "state.json").read_text(encoding="utf-8"))\n'
            '    for info in (st.get("valid_entries") or {}).values():\n'
            '        for rid in info.get("run_ids") or []:\n'
            '            cal = Path(os.environ["ME_STUDY_ROOT"]) / "runs" / rid / "calibration.json"\n'
            '            doc = json.loads(cal.read_text(encoding="utf-8"))\n'
            '            exp = hashlib.sha256(f"tau_95={doc[\'tau_95\']:.6f}".encode("utf-8")).hexdigest()\n'
            '            if doc.get("calibration_digest") != exp:\n'
            '                sys.stderr.write("calibration_digest mismatch\\n")\n'
            '                raise SystemExit(2)\n'
            'data = json.loads(Path(args.split_file).read_text(encoding="utf-8"))\n'
            'Path(args.output).write_text(json.dumps(data) + "\\n", encoding="utf-8")\n',
            encoding='utf-8',
        )

        cfg = _make_config(self.project, self.code, self.data, self.plan)
        cfg['study_id'] = 'transient-zero-write-study'
        cfg['seeds'] = [0]
        cfg['data']['split_reference'] = str(self.split_file)
        cfg['split_audit'] = {
            'command': ['{python}', 'audit_split.py', '--output', '{output}', '--split-file', str(self.split_file)],
            'timeout_seconds': 30,
            'verify_on_snapshot': True,
        }
        cfg_path = self.tmp / 'transient-cfg.json'
        write_json(cfg_path, cfg)

        study.init(self.study_root, cfg_path, authorization='t4-r1-b1 audithook test')
        study.audit(self.study_root)
        study.run_entry(self.study_root, 'baseline', 0, phase='formal')

        run_id = load_state(self.study_root)['valid_entries']['baseline']['run_ids'][0]
        cal_path = self.study_root / 'runs' / run_id / 'calibration.json'
        tau_ok = 0.42
        digest_ok = hashlib.sha256(f'tau_95={tau_ok:.6f}'.encode('utf-8')).hexdigest()
        write_json(cal_path, {'tau_95': tau_ok, 'calibration_digest': digest_ok})
        (self.study_root / '.control.lock').unlink(missing_ok=True)
        for pyc_dir in list(self.project.rglob('__pycache__')):
            shutil.rmtree(pyc_dir, ignore_errors=True)

        # Standalone fresh-process audit-hook runner placed outside project_root
        probe_driver = self.tmp / 'trace_snapshot_driver.py'
        probe_driver.write_text(
            'import json, os, runpy, sys, traceback\n'
            'from pathlib import Path\n'
            'controller, study_root, project, trace_path = map(Path, sys.argv[1:5])\n'
            'proj_res = project.resolve()\n'
            'events = []\n'
            'def hook(event, args):\n'
            '    if event == "open":\n'
            '        mode, flags = args[1], args[2]\n'
            '        w_mode = isinstance(mode, str) and any(c in mode for c in ("w", "a", "x", "+"))\n'
            '        w_flag = isinstance(flags, int) and bool(flags & (os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_RDWR))\n'
            '        if not (w_mode or w_flag):\n'
            '            return\n'
            '    elif event not in {"os.mkdir", "os.remove", "os.rmdir", "os.rename", "os.replace", "os.truncate", "os.utime"}:\n'
            '        return\n'
            '    raw_p = args[0]\n'
            '    if not isinstance(raw_p, (str, os.PathLike)):\n'
            '        return\n'
            '    p = Path(raw_p).resolve()\n'
            '    if p == proj_res or p.is_relative_to(proj_res):\n'
            '        frames = [f"{Path(f.filename).name}:{f.lineno}:{f.name}" for f in traceback.extract_stack(limit=10)[:-1]]\n'
            '        events.append({"event": event, "path": p.relative_to(proj_res).as_posix(), "frames": frames})\n'
            'sys.addaudithook(hook)\n'
            'sys.path.insert(0, str(controller.parent))\n'
            'sys.argv = [str(controller), "snapshot", "--root", str(study_root)]\n'
            'try:\n'
            '    runpy.run_path(str(controller), run_name="__main__")\n'
            'finally:\n'
            '    trace_path.write_text(json.dumps(events, indent=2), encoding="utf-8")\n',
            encoding='utf-8',
        )

        ctrl = SCRIPTS_DIR / 'controller.py'
        tracked_dirs = (self.project, self.code, self.study_root)

        def _run_traced(label: str, env_overrides: dict[str, str], expected_rc: int) -> dict:
            trace_file = self.tmp / f'trace_{label}.json'
            env = dict(os.environ)
            env.update(env_overrides)
            before_mtimes = {d: d.stat().st_mtime_ns for d in tracked_dirs}
            proc = subprocess.run(
                [sys.executable, '-B', '-X', 'utf8', str(probe_driver),
                 str(ctrl), str(self.study_root), str(self.project), str(trace_file)],
                cwd=str(self.project), env=env, capture_output=True, text=True, encoding='utf-8', timeout=60,
            )
            self.assertEqual(proc.returncode, expected_rc, f'{label}: {proc.stdout}\n{proc.stderr}')
            events = json.loads(trace_file.read_text(encoding='utf-8'))
            self.assertEqual(events, [], f'{label}: detected transient mutating events inside project: {events}')
            for d in tracked_dirs:
                self.assertEqual(d.stat().st_mtime_ns, before_mtimes[d],
                                 f'{label}: directory mtime changed for {d}')
            return json.loads(proc.stdout)

        # Baseline external control + in-project TMPDIR + all-three-internal fallback (pass path)
        ctrl_out = _run_traced('pass_external', {
            'TMPDIR': str(ext_tmp), 'TEMP': str(ext_tmp), 'TMP': str(ext_tmp),
        }, expected_rc=0)
        code_out = _run_traced('pass_code_tmpdir', {
            'TMPDIR': str(self.code), 'TEMP': str(ext_tmp), 'TMP': str(ext_tmp),
        }, expected_rc=0)
        study_out = _run_traced('pass_study_tmpdir', {
            'TMPDIR': str(self.study_root), 'TEMP': str(ext_tmp), 'TMP': str(ext_tmp),
        }, expected_rc=0)
        all_in_env = {
            'TMPDIR': str(self.code), 'TEMP': str(self.study_root), 'TMP': str(self.project),
        }
        if os.name == 'nt':
            all_in_env['LOCALAPPDATA'] = str(fake_local)
        all_in_out = _run_traced('pass_all_internal_fallback', all_in_env, expected_rc=0)

        for out_doc in (code_out, study_out, all_in_out):
            self.assertEqual(out_doc['snapshot_digest'], ctrl_out['snapshot_digest'])

        # Reject path (tampered tau_95, unchanged calibration_digest) under both TMPDIR-internal & all-internal
        write_json(cal_path, {'tau_95': 0.55, 'calibration_digest': digest_ok})
        rej_study = _run_traced('reject_study_tmpdir', {
            'TMPDIR': str(self.study_root), 'TEMP': str(ext_tmp), 'TMP': str(ext_tmp),
        }, expected_rc=1)
        self.assertIn('calibration_digest mismatch', rej_study.get('message', ''))

        rej_all = _run_traced('reject_all_internal_fallback', all_in_env, expected_rc=1)
        self.assertIn('calibration_digest mismatch', rej_all.get('message', ''))


if __name__ == '__main__':
    unittest.main()
