"""Lightweight JSON CLI for co-evolving medical imaging experiments (v3)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from medexp.common import GateError, read_json, require, safe_path
from medexp import study

EXEC_ACTIONS = frozenset({'run', 'test', 'audit', 'pretest-check', 'freeze', 'finalize'})
FAIL_STATUSES = frozenset({'failed', 'timed_out', 'blocked', 'error', 'reconciled_consumed'})


def _csv_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [x.strip() for x in raw.split(',') if x.strip()]


def _multi_csv_list(items: list[str] | None) -> list[str] | None:
    if items is None:
        return None
    out: list[str] = []
    for raw in items:
        for part in raw.split(','):
            val = part.strip()
            if val:
                out.append(val)
    return out


def _resolve_study_root(root_arg: str | None, study_arg: str | None = None,
                        project_root_arg: str | None = None) -> Path:
    direct = root_arg or study_arg
    if direct:
        return safe_path(direct)
    if project_root_arg:
        pr = safe_path(project_root_arg)
        if (pr / 'state.json').is_file() and (pr / 'config.json').is_file():
            return pr
        analysis_dir = pr / '01_analysis'
        if analysis_dir.is_dir():
            cands = sorted(
                p.parent for p in analysis_dir.glob('*/state.json')
                if (p.parent / 'config.json').is_file()
            )
            require(len(cands) == 1,
                    f'在 {analysis_dir} 下找到 {len(cands)} 个课题目录，请通过 --root / --study 明确指定')
            return cands[0]
        raise GateError(f'无法从 --project-root 定位受管课题目录（缺少 state.json/config.json）: {pr}')
    raise GateError('请提供 --root（或 --study / --project-root）指定受管课题目录')


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')

    parser = argparse.ArgumentParser(description='医学影像实验与计划书协同控制器（轻量 v3）')
    sub = parser.add_subparsers(dest='action', required=True)

    p_init = sub.add_parser('init', help='初始化课题并校验环境与轻量配置')
    p_init.add_argument('--root', required=True)
    p_init.add_argument('--config', required=True)
    p_init.add_argument('--authorization', default='')
    p_init.add_argument('--no-project-sync', action='store_true')

    p_audit = sub.add_parser('audit', help='执行患者/分组划分防泄漏审计（训练前必过）')
    p_audit.add_argument('--root', required=True)
    p_audit.add_argument('--no-project-sync', action='store_true')

    p_run = sub.add_parser('run', help='执行单次受管训练并登记结果与耗时')
    p_run.add_argument('--root', required=True)
    p_run.add_argument('--entry', required=True)
    p_run.add_argument('--seed', type=int, required=True)
    p_run.add_argument('--phase', choices=('screening', 'formal'), default='formal')
    p_run.add_argument('--command-json', default=None)
    p_run.add_argument('--no-project-sync', action='store_true')

    p_rev = sub.add_parser('revise', help='实验不理想时修订路线、实验条目并同步更新计划书')
    p_rev.add_argument('--root', required=True)
    p_rev.add_argument('--summary', required=True)
    p_rev.add_argument('--entries-json', default=None)
    p_rev.add_argument('--reference', default=None)
    p_rev.add_argument('--hypothesis', default=None)
    p_rev.add_argument('--plan-file', default=None)
    p_rev.add_argument('--reusable-entries', default='')
    p_rev.add_argument('--invalidate-entries', default='')
    p_rev.add_argument('--autopsy-file', default=None, help='Step 1.5 验证集基线失效解剖路径（零触碰测试集）')
    p_rev.add_argument('--changes-json', default=None, help='JSON 文件：四元组改动绑定列表')
    p_rev.add_argument('--change-item', default=None, help='单条改动项（配合 target-failure-mode/target-val-subgroup/innovation-axis）')
    p_rev.add_argument('--target-failure-mode', default=None, help='针对的基线失效模式')
    p_rev.add_argument('--target-val-subgroup', default=None, help='目标受益验证子集')
    p_rev.add_argument('--innovation-axis', default=None, help='所属单一创新轴（problem/data/method/clinical_validation）')
    p_rev.add_argument('--change-entry-id', default=None, help='可选：本条改动绑定的条目 id')
    p_rev.add_argument('--require-autopsy', action='store_true',
                       help='强制校验首轮基线已完成正式验证及 Step 1.5 纯验证集 val_error_autopsy.md（与 --require-revise-binding 独立正交）')
    p_rev.add_argument('--require-revise-binding', action='store_true',
                       help='强制校验路线修订四元组绑定（改动项→失效模式→目标验证子集→单一创新轴）')
    p_rev.add_argument('--no-project-sync', action='store_true')

    p_status = sub.add_parser('status', help='查看当前路线、预算余额、有效验证结果与测试状态')
    p_status.add_argument('--root', default=None)
    p_status.add_argument('--study', default=None)
    p_status.add_argument('--project-root', default=None)

    p_snap = sub.add_parser(
        'snapshot',
        help='对课题树严格只读零写入计算执行身份快照（不创建锁文件、不在课题内建临时文件；启用 split_audit.verify_on_snapshot 时仅在课题外部临时目录运行 ME_PHASE=audit_verify，自定义钩子须对课题树保持只读）',
    )
    p_snap.add_argument('--root', default=None)
    p_snap.add_argument('--study', default=None)
    p_snap.add_argument('--project-root', default=None)

    p_chk = sub.add_parser('pretest-check', help='冻结测试前登记一次绑定快照身份的独立只读核查')
    p_chk.add_argument('--root', required=True)
    p_chk.add_argument('--reviewer', required=True)
    p_chk.add_argument('--verdict', choices=('pass', 'block'), required=True)
    p_chk.add_argument('--summary', required=True)
    p_chk.add_argument('--checked-files', default='')
    p_chk.add_argument('--expect-snapshot-digest', default=None)
    p_chk.add_argument('--expect-route-id', default=None)
    p_chk.add_argument('--expect-route-revision', type=int, default=None)
    p_chk.add_argument('--expect-split-hash', default=None)
    p_chk.add_argument('--expect-code-sha256', default=None)
    p_chk.add_argument('--expect-config-sha256', default=None)
    p_chk.add_argument('--expect-val-run-ids', action='append', default=None)
    p_chk.add_argument('--qa-message-id', default=None)
    p_chk.add_argument('--verdict-token-file', default=None)
    p_chk.add_argument('--legacy-unverified', action='store_true')
    p_chk.add_argument('--no-project-sync', action='store_true')

    p_frz = sub.add_parser('freeze', help='作者选定最终路线并冻结条目（此后禁止继续探索）')
    p_frz.add_argument('--root', required=True)
    p_frz.add_argument('--entries', default=None)
    p_frz.add_argument('--statement', default=None)
    p_frz.add_argument('--rebind-legacy', action='store_true')
    p_frz.add_argument('--e15-message-id', default=None, help='可选：冻结前并行 Editorial-QA E1.5 预检消息 ID 留痕')
    p_frz.add_argument('--e15-summary', default=None, help='可选：冻结前并行 Editorial-QA E1.5 预检结论摘要')
    p_frz.add_argument('--no-project-sync', action='store_true')

    p_test = sub.add_parser('test', help='对已冻结条目执行锁定测试集评估（仅报告，不回流选型）')
    p_test.add_argument('--root', required=True)
    p_test.add_argument('--entry', required=True)
    p_test.add_argument('--rationale', default='冻结最终路线后统一评估锁定测试集')
    p_test.add_argument('--no-project-sync', action='store_true')

    p_rec = sub.add_parser('reconcile-test', help='显式和解中断的 in_flight 锁定测试记录（fail-closed）')
    p_rec.add_argument('--root', required=True)
    p_rec.add_argument('--entry', default=None)
    p_rec.add_argument('--test-id', default=None)
    p_rec.add_argument('--reason', default='')
    p_rec.add_argument('--confirm-remote-terminated', action='store_true')
    p_rec.add_argument('--remote-terminal-receipt', action='append', default=None)
    p_rec.add_argument('--no-project-sync', action='store_true')

    p_fin = sub.add_parser('finalize', help='定稿收口：校验锁定测试完整并生成终版报告（此后禁止新评估）')
    p_fin.add_argument('--root', required=True)
    p_fin.add_argument('--plan-file', default=None)
    p_fin.add_argument('--no-rework', action='store_true')
    p_fin.add_argument('--allow-incomplete-test-reason', default=None)
    p_fin.add_argument('--approved-by', default=None)
    p_fin.add_argument('--no-project-sync', action='store_true')

    p_sync = sub.add_parser('sync-project', help='显式将课题状态同步至父项目 PROJECT.md 与 01_analysis/README.md')
    p_sync.add_argument('--root', default=None)
    p_sync.add_argument('--study', default=None)
    p_sync.add_argument('--project-root', default=None)
    p_sync.add_argument('--note', default='显式同步课题状态至项目总索引')
    p_sync.add_argument('--mark-rework', action='store_true')

    p_exp = sub.add_parser('export', help='导出完整 report.md/report.json；传 --e15-brief 时仅隔离导出纯验证集 E1.5 简报')
    p_exp.add_argument('--root', required=True)
    p_exp.add_argument('--e15-brief', default=None,
                       help='独立隔离导出纯验证集 E1.5 预检简报 Markdown（须指定独立路径，禁止指向 <study>/report.md 或 report.json；不计算/不写入/不返回完整报告或测试集指标）')

    args = parser.parse_args(argv)
    try:
        if args.action in ('status', 'snapshot', 'sync-project'):
            root = _resolve_study_root(args.root, args.study, args.project_root)
        else:
            root = safe_path(args.root)

        if args.action == 'init':
            res = study.init(root, Path(args.config), args.authorization, no_project_sync=bool(args.no_project_sync))
        elif args.action == 'audit':
            res = study.audit(root, no_project_sync=bool(args.no_project_sync))
        elif args.action == 'run':
            res = study.run_entry(
                root, args.entry, args.seed, args.phase,
                Path(args.command_json) if args.command_json else None,
                no_project_sync=bool(args.no_project_sync),
            )
        elif args.action == 'revise':
            merged_bindings: list[dict] = []
            if args.changes_json:
                raw_cb = read_json(Path(args.changes_json))
                require(isinstance(raw_cb, list), '--changes-json 必须包含对象数组')
                merged_bindings.extend(raw_cb)
            inline_fields = (
                args.change_item,
                args.target_failure_mode,
                args.target_val_subgroup,
                args.innovation_axis,
                args.change_entry_id,
            )
            if any(v is not None for v in inline_fields):
                item = {
                    'change': args.change_item,
                    'target_failure_mode': args.target_failure_mode,
                    'target_val_subgroup': args.target_val_subgroup,
                    'innovation_axis': args.innovation_axis,
                }
                if args.change_entry_id is not None:
                    item['entry_id'] = args.change_entry_id
                merged_bindings.append(item)
            res = study.revise_route(
                root, args.summary,
                entries_json=Path(args.entries_json) if args.entries_json else None,
                reference=args.reference,
                hypothesis=args.hypothesis,
                plan_file=Path(args.plan_file) if args.plan_file else None,
                reusable_entries=_csv_list(args.reusable_entries),
                invalidate_entries=_csv_list(args.invalidate_entries),
                autopsy_file=Path(args.autopsy_file) if args.autopsy_file else None,
                change_bindings=merged_bindings or None,
                require_autopsy=bool(args.require_autopsy),
                require_revise_binding=bool(args.require_revise_binding),
                no_project_sync=bool(args.no_project_sync),
            )
        elif args.action == 'status':
            res = study.status(root)
        elif args.action == 'snapshot':
            res = study.snapshot(root)
        elif args.action == 'pretest-check':
            res = study.pretest_check(
                root, args.reviewer, args.verdict, args.summary,
                _csv_list(args.checked_files),
                expect_snapshot_digest=args.expect_snapshot_digest,
                expect_route_id=args.expect_route_id,
                expect_route_revision=args.expect_route_revision,
                expect_split_hash=args.expect_split_hash,
                expect_code_sha256=args.expect_code_sha256,
                expect_config_sha256=args.expect_config_sha256,
                expect_val_run_ids=_multi_csv_list(args.expect_val_run_ids),
                qa_message_id=args.qa_message_id,
                verdict_token_file=Path(args.verdict_token_file) if args.verdict_token_file else None,
                legacy_unverified=bool(args.legacy_unverified),
            )
        elif args.action == 'freeze':
            entries_list = _csv_list(args.entries) if args.entries else None
            res = study.freeze(
                root, entries_list, args.statement,
                rebind_legacy=bool(args.rebind_legacy),
                e15_message_id=args.e15_message_id,
                e15_summary=args.e15_summary,
                no_project_sync=bool(args.no_project_sync),
            )
        elif args.action == 'test':
            res = study.run_test(root, args.entry, args.rationale, no_project_sync=bool(args.no_project_sync))
        elif args.action == 'reconcile-test':
            receipts = [Path(p) for p in args.remote_terminal_receipt] if args.remote_terminal_receipt else None
            res = study.reconcile_test(
                root,
                entry_id=args.entry,
                test_id=args.test_id,
                reason=args.reason,
                confirm_remote_terminated=bool(args.confirm_remote_terminated),
                remote_terminal_receipt=receipts,
                no_project_sync=bool(args.no_project_sync),
            )
        elif args.action == 'finalize':
            res = study.finalize_study(
                root,
                Path(args.plan_file) if args.plan_file else None,
                mark_rework=not args.no_rework,
                allow_incomplete_test_reason=args.allow_incomplete_test_reason,
                approved_by=args.approved_by,
                no_project_sync=bool(args.no_project_sync),
            )
        elif args.action == 'sync-project':
            res = study.sync_project(root, note=args.note, mark_rework=bool(args.mark_rework))
        else:
            res = study.export_report(
                root,
                e15_brief_path=Path(args.e15_brief) if args.e15_brief else None,
            )

        print(json.dumps(res, ensure_ascii=False, allow_nan=False, indent=2))
        if isinstance(res, dict):
            if res.get('ok') is False:
                return 1
            if args.action in EXEC_ACTIONS and res.get('status') in FAIL_STATUSES:
                return 1
        return 0
    except Exception as exc:
        print(json.dumps({
            'ok': False,
            'status': 'error',
            'error': type(exc).__name__,
            'message': str(exc),
        }, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
