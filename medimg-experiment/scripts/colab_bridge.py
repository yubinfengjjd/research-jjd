"""Authoritative stdlib-only Colab/Drive bridge adapter for medimg-experiment.

Guarantees:
1. Split isolation: computes canonical train_val_split_sha256 (train + val ONLY, stripping
   all locked test IDs when --split val) vs full split_hash (allowed ONLY when --split test).
2. Remote handle lifecycle: writes ME_OUTPUT_DIR/remote_execution.json with initial
   state="running" before execution/ingestion, and updates it to "completed" or "failed".
3. Artifact ingestion safety: reassembles <2.0 MB .partXX chunks verified against
   manifest.json SHA-256, enforces <=2.9 MB per-file cap, and rejects PHI columns across
   CSV/TSV/JSON/JSONL tables.
4. Canonical output: writes ME_OUTPUT_DIR/result.json compatible with controller.py run/test,
   exiting non-zero on any failure so locked-test quota and reconcile-test semantics match
   local execution identically.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import uuid

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from medexp.common import GateError, digest_json, read_json, require, safe_path, sha256_file, timestamp, write_json

MAX_CHUNK_BYTES = 2_000_000      # strictly < 2.0 MB per .partXX chunk
MAX_FILE_BYTES = 2_900_000       # strictly <= 2.9 MB per Drive artifact file

PHI_COLUMNS = frozenset({
    'patient_name', 'full_name', 'name', 'first_name', 'last_name',
    'mrn', 'medical_record_number', 'hospital_id',
    'dob', 'date_of_birth', 'birth_date', 'birthdate',
    'id_number', 'national_id', 'ssn', 'social_security_number',
    'phone', 'phone_number', 'mobile', 'telephone',
    'email', 'email_address', 'address', 'home_address', 'street_address',
})


def _extract_canonical_splits(raw: dict) -> dict[str, list[str]]:
    require(isinstance(raw, dict), 'split JSON 必须为对象')
    splits = raw.get('splits') if isinstance(raw.get('splits'), dict) else raw
    require(isinstance(splits, dict) and splits, 'split JSON 缺少 splits 字段')
    out: dict[str, list[str]] = {}
    for name, info in splits.items():
        if isinstance(info, dict):
            ids = info.get('group_ids')
        elif isinstance(info, list):
            ids = info
        else:
            continue
        require(isinstance(ids, list) and ids and all(isinstance(x, str) and x for x in ids),
                f'分集 {name} 缺少非空字符串列表 group_ids')
        out[name] = sorted(ids)
    require('train' in out and 'val' in out, 'split JSON 必须包含 train 与 val 分集')
    return out


def compute_train_val_split_sha256(raw: dict) -> str:
    canonical = _extract_canonical_splits(raw)
    return digest_json({'train': canonical['train'], 'val': canonical['val']})


def compute_full_split_sha256(raw: dict) -> str:
    canonical = _extract_canonical_splits(raw)
    return digest_json(canonical)


def stage_split_bundle(raw: dict, split_mode: str, dest: Path,
                       expect_train_val_sha256: str | None = None,
                       expect_split_hash: str | None = None) -> dict:
    canonical = _extract_canonical_splits(raw)
    tv_sha = digest_json({'train': canonical['train'], 'val': canonical['val']})
    if expect_train_val_sha256:
        require(tv_sha == expect_train_val_sha256,
                f'train_val_split_sha256 不一致: expected={expect_train_val_sha256[:12]}, actual={tv_sha[:12]}')

    if split_mode == 'val':
        # Strip ALL test records so locked test IDs are never exported during exploration.
        staged_splits = {}
        raw_splits = raw.get('splits') if isinstance(raw.get('splits'), dict) else {}
        for k in ('train', 'val'):
            info = raw_splits.get(k) if isinstance(raw_splits.get(k), dict) else {'group_ids': canonical[k]}
            staged_splits[k] = {**info, 'group_ids': list(canonical[k])}
        staged = {
            'group_unit': raw.get('group_unit', 'patient_id'),
            'splits': staged_splits,
            'train_val_split_sha256': tv_sha,
        }
        require('test' not in staged['splits'], '探索模式严禁导出 test 分集')
        write_json(dest, staged)
        return {'train_val_split_sha256': tv_sha, 'split_hash': None, 'staged_path': str(dest)}

    require(split_mode == 'test', f'不支持的 split 模式: {split_mode}')
    require('test' in canonical, 'test 模式要求 split JSON 包含 test 分集')
    full_sha = digest_json(canonical)
    if expect_split_hash:
        require(full_sha == expect_split_hash,
                f'split_hash 不一致: expected={expect_split_hash[:12]}, actual={full_sha[:12]}')
    staged = {
        'group_unit': raw.get('group_unit', 'patient_id'),
        'splits': raw.get('splits') if isinstance(raw.get('splits'), dict) else {
            k: {'group_ids': list(v)} for k, v in canonical.items()
        },
        'train_val_split_sha256': tv_sha,
        'split_hash': full_sha,
    }
    write_json(dest, staged)
    return {'train_val_split_sha256': tv_sha, 'split_hash': full_sha, 'staged_path': str(dest)}


def _norm_field(name: str) -> str:
    cleaned = name.lstrip('\ufeff').strip().lower()
    return re.sub(r'[\s\-]+', '_', cleaned)


_PHI_VALUE_RES = (
    re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}'),
    re.compile(r'\b\d{3}-\d{2}-\d{4}\b'),
)


def _check_phi_value(val, path_label: str) -> None:
    if isinstance(val, str) and val:
        for rx in _PHI_VALUE_RES:
            if rx.search(val):
                raise GateError(f'检测到疑似 PHI 敏感值，已拒绝导入: file={path_label}')


def _scan_json_obj_for_phi(obj, path_label: str) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and _norm_field(k) in PHI_COLUMNS:
                raise GateError(f'检测到疑似 PHI 敏感字段，已拒绝导入: file={path_label}, column={k}')
            _scan_json_obj_for_phi(v, path_label)
    elif isinstance(obj, list):
        for item in obj:
            _scan_json_obj_for_phi(item, path_label)
    else:
        _check_phi_value(obj, path_label)


def _scan_tabular_stream(fh, delim: str, fname: str) -> None:
    reader = csv.reader(fh, delimiter=delim)
    header = next(reader, None)
    if header:
        for col in header:
            if _norm_field(col) in PHI_COLUMNS:
                raise GateError(f'检测到疑似 PHI 敏感列，已拒绝导入: file={fname}, column={col}')
    for row_idx, row in enumerate(reader, start=2):
        for cell in row:
            _check_phi_value(cell, f'{fname}:L{row_idx}')


def _scan_jsonl_stream(fh, fname: str) -> None:
    for idx, line in enumerate(fh, start=1):
        if not line.strip():
            continue
        _scan_json_obj_for_phi(json.loads(line), f'{fname}:L{idx}')


def scan_file_for_phi(file_path: Path) -> None:
    lower = file_path.name.lower()
    is_gz = lower.endswith('.gz')
    inner = lower[:-3] if is_gz else lower
    opener = (lambda p: gzip.open(p, 'rt', encoding='utf-8-sig', newline='')) if is_gz else (
        lambda p: p.open('r', encoding='utf-8-sig', newline=''))
    try:
        if inner.endswith(('.csv', '.tsv')):
            with opener(file_path) as fh:
                _scan_tabular_stream(fh, '\t' if inner.endswith('.tsv') else ',', file_path.name)
        elif inner.endswith('.jsonl'):
            with opener(file_path) as fh:
                _scan_jsonl_stream(fh, file_path.name)
        elif inner.endswith('.json'):
            with opener(file_path) as fh:
                _scan_json_obj_for_phi(json.load(fh), file_path.name)
        elif is_gz:
            # Fail closed on corrupt gzip archives even if inner extension is unknown.
            with gzip.open(file_path, 'rb') as fh:
                while fh.read(1 << 16):
                    pass
    except GateError:
        raise
    except (OSError, EOFError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GateError(f'产物文件损坏或不可解析（fail-closed）: file={file_path.name}: {exc}') from exc


def _safe_rel_child(base: Path, rel_name: str) -> Path:
    require(isinstance(rel_name, str) and rel_name.strip() and not Path(rel_name).is_absolute(),
            f'文件名必须为安全的相对路径: {rel_name}')
    cand = (base / rel_name).resolve()
    base_res = base.resolve()
    require(cand.is_relative_to(base_res) and cand != base_res, f'路径越出允许目录: {rel_name}')
    return cand


def _verify_doc_identity(doc: dict, label: str, expected: dict, *, require_all_five: bool = False) -> None:
    str_keys = ('remote_run_id', 'run_id', 'entry_id', 'split')
    for key in str_keys:
        exp_v = expected.get(key)
        if require_all_five:
            require(isinstance(exp_v, str) and bool(exp_v.strip()), f'缺少当前调用的预期身份字段: {key}')
        actual_v = doc.get(key)
        if require_all_five:
            require(isinstance(actual_v, str) and bool(actual_v.strip()),
                    f'{label} 缺少必需的非空身份字段: {key}')
        if actual_v is not None and exp_v is not None:
            require(str(actual_v) == str(exp_v),
                    f'{label} 的 {key} ({actual_v}) 与预期 ({exp_v}) 不一致，拒绝导入陈旧/错配远端产物')
    exp_seed = expected.get('seed')
    actual_seed = doc.get('seed')
    if require_all_five:
        require(isinstance(exp_seed, int) and not isinstance(exp_seed, bool), '缺少当前调用的预期 seed')
        require(isinstance(actual_seed, int) and not isinstance(actual_seed, bool),
                f'{label} 缺少必需的整数身份字段: seed')
    if actual_seed is not None and exp_seed is not None:
        require(not isinstance(actual_seed, bool) and int(actual_seed) == int(exp_seed),
                f'{label} 的 seed ({actual_seed}) 与预期 ({exp_seed}) 不一致')


def ingest_drive_artifacts(ingest_dir: Path, manifest_path: Path, out_dir: Path,
                           expected_identity: dict | None = None) -> dict:
    ingest_dir = safe_path(ingest_dir)
    manifest_path = safe_path(manifest_path)
    out_dir = safe_path(out_dir)
    require(ingest_dir.is_dir(), f'ingest_dir 不存在: {ingest_dir}')
    require(manifest_path.is_file(), f'manifest.json 不存在: {manifest_path}')

    manifest = read_json(manifest_path)
    require(isinstance(manifest, dict), 'manifest.json 必须为 JSON 对象')

    expected = dict(expected_identity or {})
    _verify_doc_identity(manifest, 'manifest.json', expected, require_all_five=True)

    for sidecar_name in ('status.json', 'result.json'):
        sidecar = ingest_dir / sidecar_name
        if sidecar.is_file():
            sdoc = read_json(sidecar)
            require(isinstance(sdoc, dict), f'{sidecar_name} 必须为 JSON 对象')
            _verify_doc_identity(sdoc, sidecar_name, expected, require_all_five=False)
            s_state = str(sdoc.get('state') or '').strip().lower()
            if s_state and s_state != 'completed':
                raise GateError(f'{sidecar_name} 报告远端未完成 (state={s_state})')

    remote_state = str(manifest.get('state', 'completed')).strip().lower()
    if remote_state in ('failed', 'error', 'timed_out', 'cancelled', 'aborted'):
        err = manifest.get('error') or f'远端 Colab 执行失败 (state={remote_state})'
        raise GateError(str(err))
    require(remote_state == 'completed', f'远端 Colab 任务未完成 (state={remote_state})')

    entries = manifest.get('files', [])
    if isinstance(entries, dict):
        entries = [{'name': k, **(v if isinstance(v, dict) else {'sha256': v})} for k, v in entries.items()]
    require(isinstance(entries, list), 'manifest.files 必须为列表或对象')

    ingested_names: list[str] = []
    written_files: list[Path] = []
    try:
        for item in entries:
            require(isinstance(item, dict), 'manifest.files 元素必须为对象')
            name = item.get('name')
            expected_sha = item.get('sha256')
            require(isinstance(expected_sha, str) and len(expected_sha) == 64,
                    f'manifest 文件 {name} 缺少 64 位 SHA-256 校验值')
            dest_file = _safe_rel_child(out_dir, name)
            dest_file.parent.mkdir(parents=True, exist_ok=True)

            chunks = item.get('chunks')
            if chunks is not None:
                require(isinstance(chunks, list) and len(chunks) >= 1, f'文件 {name} 的 chunks 必须为非空列表')
                hasher = hashlib.sha256()
                tmp_dest = dest_file.with_name(dest_file.name + '.' + uuid.uuid4().hex + '.tmp')
                try:
                    with tmp_dest.open('wb') as out_fh:
                        for ch_name in chunks:
                            ch_path = _safe_rel_child(ingest_dir, ch_name)
                            require(ch_path.is_file(), f'缺少分片文件: {ch_name}')
                            ch_size = ch_path.stat().st_size
                            require(ch_size < MAX_CHUNK_BYTES,
                                    f'分片文件 {ch_name} 超出 <2.0 MB 上限 ({ch_size} >= {MAX_CHUNK_BYTES} bytes)')
                            data = ch_path.read_bytes()
                            hasher.update(data)
                            out_fh.write(data)
                    actual_sha = hasher.hexdigest()
                    require(actual_sha == expected_sha.lower(),
                            f'重组文件 {name} SHA-256 校验失败: expected={expected_sha[:12]}, actual={actual_sha[:12]}')
                    os.replace(tmp_dest, dest_file)
                except BaseException:
                    tmp_dest.unlink(missing_ok=True)
                    raise
            else:
                src_file = _safe_rel_child(ingest_dir, name)
                require(src_file.is_file(), f'缺少远端产物文件: {name}')
                fsize = src_file.stat().st_size
                require(fsize <= MAX_FILE_BYTES,
                        f'单文件 {name} 超出 <=2.9 MB 上限 ({fsize} > {MAX_FILE_BYTES} bytes)')
                actual_sha = sha256_file(src_file)
                require(actual_sha == expected_sha.lower(),
                        f'文件 {name} SHA-256 校验失败: expected={expected_sha[:12]}, actual={actual_sha[:12]}')
                dest_file.write_bytes(src_file.read_bytes())

            written_files.append(dest_file)
            scan_file_for_phi(dest_file)
            if dest_file.name.lower() in ('result.json', 'status.json'):
                _verify_doc_identity(read_json(dest_file), dest_file.name, expected, require_all_five=False)
            ingested_names.append(name)

        metrics = manifest.get('metrics')
        if metrics is None and (out_dir / 'metrics.json').is_file():
            m_doc = read_json(out_dir / 'metrics.json')
            metrics = m_doc.get('metrics', m_doc)
        require(isinstance(metrics, dict) and metrics, '远端产物缺少有效 metrics 字典')
    except BaseException:
        for wf in written_files:
            wf.unlink(missing_ok=True)
        (out_dir / 'result.json').unlink(missing_ok=True)
        raise

    return {
        'metrics': metrics,
        'artifacts': ingested_names,
        'notes': manifest.get('notes'),
        'remote_run_id': expected['remote_run_id'],
    }


def _resolve_expected_remote_run_id(cli_val: str | None, remote_exec_path: Path,
                                    run_id: str, seed: int) -> str | None:
    if isinstance(cli_val, str) and cli_val.strip():
        return cli_val.strip()
    env_val = os.environ.get('ME_REMOTE_RUN_ID', '').strip()
    if env_val:
        return env_val
    if remote_exec_path.is_file():
        try:
            prev = read_json(remote_exec_path)
            if (isinstance(prev, dict)
                    and isinstance(prev.get('remote_run_id'), str) and prev['remote_run_id'].strip()
                    and prev.get('run_id') == (run_id or None)
                    and prev.get('seed') == seed):
                return prev['remote_run_id'].strip()
        except Exception:
            pass
    return None


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description='medimg-experiment Colab/Drive 远端执行桥接器')
    parser.add_argument('--split', choices=('val', 'test'), required=True)
    parser.add_argument('--split-file', required=True, help='原始划分 JSON 路径')
    parser.add_argument('--output-dir', default=os.environ.get('ME_OUTPUT_DIR', ''))
    parser.add_argument('--ingest-dir', required=True, help='Drive/远端产物拉取目录（含 manifest.json 与产物/分片）')
    parser.add_argument('--drive-manifest', default=None, help='manifest.json 路径（默认 <ingest-dir>/manifest.json）')
    parser.add_argument('--remote-run-id', default=None)
    parser.add_argument('--run-id', default=os.environ.get('ME_RUN_ID', ''))
    parser.add_argument('--entry', default=os.environ.get('ME_ENTRY_ID') or os.environ.get('ME_ENTRY', ''))
    parser.add_argument('--seed', type=int, default=int(os.environ.get('ME_SEED', '0')))
    parser.add_argument('--expect-train-val-sha256', default=os.environ.get('ME_TRAIN_VAL_SPLIT_SHA256') or None)
    parser.add_argument('--expect-split-hash', default=os.environ.get('ME_SPLIT_HASH') or None)
    parser.add_argument('--simulate-remote-failure', action='store_true')
    args = parser.parse_args(argv)

    out_dir = safe_path(args.output_dir) if args.output_dir else Path.cwd()
    out_dir.mkdir(parents=True, exist_ok=True)
    remote_exec_path = out_dir / f'remote_execution_{args.seed}.json'
    expected_remote_id = _resolve_expected_remote_run_id(args.remote_run_id, remote_exec_path, args.run_id, args.seed)
    remote_exec = {
        'provider': 'colab',
        'remote_run_id': expected_remote_id,
        'run_id': args.run_id or None,
        'entry_id': args.entry or None,
        'seed': args.seed,
        'split': args.split,
        'state': 'running',
        'started_at': timestamp(),
        'finished_at': None,
    }
    write_json(remote_exec_path, remote_exec)

    try:
        require(bool(expected_remote_id),
                '导入远端产物时必须明确指定预期 remote_run_id（通过 --remote-run-id、ME_REMOTE_RUN_ID 或预登记的 remote_execution_<seed>.json）')
        require(bool(args.run_id and args.run_id.strip()), '必须提供非空 run_id（--run-id 或 ME_RUN_ID）')
        require(bool(args.entry and args.entry.strip()), '必须提供非空 entry_id（--entry 或 ME_ENTRY_ID/ME_ENTRY）')
        if args.split == 'val':
            require(bool(args.expect_train_val_sha256),
                    '探索模式 (--split val) 必须提供 --expect-train-val-sha256 或环境变量 ME_TRAIN_VAL_SPLIT_SHA256')
        else:
            me_phase = os.environ.get('ME_PHASE', '').strip()
            require(me_phase in ('', 'test'), f'非测试阶段 (ME_PHASE={me_phase}) 禁止使用 --split test')
            require(bool(args.expect_split_hash),
                    '测试模式 (--split test) 必须提供 --expect-split-hash 或环境变量 ME_SPLIT_HASH')
        split_raw = read_json(Path(args.split_file))
        staged_info = stage_split_bundle(
            split_raw,
            split_mode=args.split,
            dest=out_dir / ('staged_train_val_split.json' if args.split == 'val' else 'staged_test_split.json'),
            expect_train_val_sha256=args.expect_train_val_sha256,
            expect_split_hash=args.expect_split_hash if args.split == 'test' else None,
        )
        if args.simulate_remote_failure:
            raise GateError('模拟远端 Colab 执行失败')

        ingest_dir = safe_path(args.ingest_dir)
        manifest_path = safe_path(args.drive_manifest) if args.drive_manifest else (ingest_dir / 'manifest.json')
        ingested = ingest_drive_artifacts(
            ingest_dir, manifest_path, out_dir,
            expected_identity={
                'remote_run_id': expected_remote_id,
                'run_id': args.run_id.strip(),
                'entry_id': args.entry.strip(),
                'seed': args.seed,
                'split': args.split,
            },
        )

        result_payload = {
            'metrics': ingested['metrics'],
            'seed': args.seed,
            'run_id': args.run_id.strip(),
            'entry_id': args.entry.strip(),
            'remote_run_id': expected_remote_id,
            'split': args.split,
            'train_val_split_sha256': staged_info['train_val_split_sha256'],
            'artifacts': ingested['artifacts'],
            'notes': ingested.get('notes') or f'colab_bridge split={args.split} remote_run_id={expected_remote_id}',
        }
        if args.split == 'test' and staged_info['split_hash']:
            result_payload['split_hash'] = staged_info['split_hash']
        write_json(out_dir / 'result.json', result_payload)

        remote_exec.update({
            'remote_run_id': expected_remote_id,
            'state': 'completed',
            'finished_at': timestamp(),
            'train_val_split_sha256': staged_info['train_val_split_sha256'],
        })
        if args.split == 'test' and staged_info['split_hash']:
            remote_exec['split_hash'] = staged_info['split_hash']
        write_json(remote_exec_path, remote_exec)
        print(json.dumps({'ok': True, 'remote_execution': remote_exec, 'result_path': str(out_dir / 'result.json')},
                         ensure_ascii=False))
        return 0
    except Exception as exc:
        (out_dir / 'result.json').unlink(missing_ok=True)
        remote_exec.update({
            'state': 'failed',
            'finished_at': timestamp(),
            'error': str(exc),
        })
        write_json(remote_exec_path, remote_exec)
        print(json.dumps({'ok': False, 'error': type(exc).__name__, 'message': str(exc),
                          'remote_run_id': expected_remote_id}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
