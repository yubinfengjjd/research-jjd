"""Comprehensive regression tests for lightweight medimg-experiment (v3)."""
from __future__ import annotations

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

SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = SKILL_ROOT / 'scripts'
SYNTH_DIR = SKILL_ROOT / 'assets' / 'synthetic'
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_package
from medexp import study
from medexp.common import GateError, load_state, read_json, write_json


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

        # Pass verdict allows freeze
        study.pretest_check(self.study_root, 'independent-reviewer', 'pass',
                            'verified no test leak, split_hash matches, code aligns with v2',
                            ['train.py', 'audit_split.py', 'evaluate_test.py'])
        frz = study.freeze(self.study_root, ['baseline', 'proposed_v2', 'ablation_no_aux'],
                           '作者审阅报告后选定 v2 为最终路线')
        self.assertEqual(frz['route_revision'], 2)

        # Further exploration/revision MUST be blocked after freeze
        with self.assertRaises(GateError):
            study.run_entry(self.study_root, 'proposed_v2', 99)
        with self.assertRaises(GateError):
            study.revise_route(self.study_root, summary='should fail after freeze')

        # Run locked test for frozen entries
        t_base = study.run_test(self.study_root, 'baseline')
        t_prop = study.run_test(self.study_root, 'proposed_v2')
        self.assertIsNone(t_base['error'])
        self.assertIsNone(t_prop['error'])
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
        self.assertEqual(rep_json['test_looks'], 2)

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
            study.pretest_check(
                self.study_root, 'independent-reviewer', 'pass',
                'verified splits, code, and configs',
                ['train.py', 'audit_split.py', 'evaluate_test.py'],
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
        self.assertEqual(codes, [0, 2], f'Expected one 0 and one 2; p1=({p1.returncode},{out1},{err1}) p2=({p2.returncode},{out2},{err2})')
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
                                 create_dir: bool = True, landed_file: str | None = None) -> tuple[str, Path]:
        st = load_state(self.study_root)
        frozen = st['frozen']
        run_ids = frozen['run_ids_by_entry'][entry_id]
        test_id = f't-orphan-{entry_id}'
        test_dir = self.study_root / 'tests' / test_id
        if create_dir:
            test_dir.mkdir(parents=True, exist_ok=True)
            for rid in run_ids:
                (test_dir / rid).mkdir(parents=True, exist_ok=True)
            if landed_file:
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
            'pid': pid,
            'host': host,
            'started_at': '2026-01-01T00:00:00+00:00',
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
            test_id, _ = self._inject_in_flight_record('baseline', sleeper.pid)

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

    def test_in_flight_dead_zero_outputs_reconciles_and_allows_explicit_rerun(self):
        self._bootstrap_study()
        dead = _dead_pid()
        test_id, test_dir = self._inject_in_flight_record('baseline', dead, create_dir=True, landed_file=None)
        # Presence of test.log alone (no metrics/predictions) still counts as zero landed test outputs.
        run_id = load_state(self.study_root)['frozen']['run_ids_by_entry']['baseline'][0]
        (test_dir / run_id / 'test.log').write_text('Traceback: crashed before inference\n', encoding='utf-8')

        # Blocked before explicit reconciliation
        with self.assertRaises(GateError):
            study.run_test(self.study_root, 'baseline')
        self.assertEqual(self._exec_count(), 0)

        # Reconcile via CLI to also verify controller.py reconcile-test subcommand
        ctrl = SCRIPTS_DIR / 'controller.py'
        r = subprocess.run(
            [sys.executable, '-X', 'utf8', str(ctrl), 'reconcile-test',
             '--root', str(self.study_root), '--test-id', test_id, '--reason', 'OOM kill before output'],
            capture_output=True, text=True, encoding='utf-8',
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        payload = json.loads(r.stdout)
        self.assertTrue(payload['allows_rerun'])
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


if __name__ == '__main__':
    unittest.main()
