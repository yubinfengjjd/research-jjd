"""Lightweight, co-evolving medical imaging experiment controller (v3).

Enforces the three scientific guardrails:
  1. Disjoint patient/group split audit before any training.
  2. Locked test set isolation (accessible only after independent pre-test
     check and explicit author freeze; test results never feed back into search).
  3. Honest, append-only run & route ledgers with cumulative budget tracking.

Everything else stays lightweight: any task/metric, local pretrained cache
inheritance, flexible route & entry revision with baseline reuse, and clean
plan synchronization with zero directory pollution.
"""
from __future__ import annotations

import copy
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time
import uuid

from .common import (
    GateError, atomic_text, digest_json, inside, load_state, locked, number,
    parse_utc, read_json, require, safe_path, save_state, sha256_bytes,
    sha256_file, timestamp, write_json,
)
from .config import validate_command, validate_config, validate_entries
from .plan_sync import archive_and_update_plan, find_project_root, sync_project_index
from .process import OwnedProcess
from . import stats

_IGNORED_CODE_DIRS = frozenset({
    '.git', '__pycache__', '.pytest_cache', '.mypy_cache',
    '.ruff_cache', '.ipynb_checkpoints',
})
_IGNORED_CODE_SUFFIXES = frozenset({'.pyc', '.pyo'})

if os.name == 'nt':
    from ctypes import wintypes as _wintypes
    _k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _k32.OpenProcess.argtypes = [_wintypes.DWORD, _wintypes.BOOL, _wintypes.DWORD]
    _k32.OpenProcess.restype = _wintypes.HANDLE
    _k32.GetExitCodeProcess.argtypes = [_wintypes.HANDLE, ctypes.POINTER(_wintypes.DWORD)]
    _k32.GetExitCodeProcess.restype = _wintypes.BOOL
    _k32.WaitForSingleObject.argtypes = [_wintypes.HANDLE, _wintypes.DWORD]
    _k32.WaitForSingleObject.restype = _wintypes.DWORD
    _k32.CloseHandle.argtypes = [_wintypes.HANDLE]
    _k32.CloseHandle.restype = _wintypes.BOOL


def _git_run(code_dir: Path, args: list[str], binary: bool = False) -> subprocess.CompletedProcess | None:
    env = dict(os.environ)
    env['GIT_OPTIONAL_LOCKS'] = '0'
    try:
        return subprocess.run(
            ['git', '-c', 'core.quotepath=false', '-C', str(code_dir), *args],
            capture_output=True,
            text=not binary,
            encoding=None if binary else 'utf-8',
            errors=None if binary else 'replace',
            timeout=15,
            env=env,
            creationflags=0x08000000 if os.name == 'nt' else 0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def _git_head(code_dir: Path) -> str | None:
    r = _git_run(code_dir, ['rev-parse', '--short', 'HEAD'])
    return r.stdout.strip() if r and r.returncode == 0 and r.stdout.strip() else None


def _check_pid_liveness(pid, host: str | None = None) -> str:
    """Return 'alive', 'dead', or 'unknown' (fail-closed when unverifiable)."""
    if host and isinstance(host, str) and host.strip() and host.strip() != socket.gethostname():
        return 'unknown'
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return 'unknown'
    if pid == os.getpid():
        return 'alive'

    if os.name == 'nt':
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        SYNCHRONIZE = 0x00100000
        STILL_ACTIVE = 259
        ERROR_ACCESS_DENIED = 5
        ERROR_INVALID_PARAMETER = 87
        WAIT_OBJECT_0 = 0
        WAIT_TIMEOUT = 0x00000102

        has_sync = True
        handle = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid)
        if not handle:
            err = ctypes.get_last_error()
            if err == ERROR_INVALID_PARAMETER:
                return 'dead'
            if err == ERROR_ACCESS_DENIED:
                has_sync = False
                handle = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
                if not handle:
                    err2 = ctypes.get_last_error()
                    if err2 == ERROR_ACCESS_DENIED:
                        return 'alive'
                    if err2 == ERROR_INVALID_PARAMETER:
                        return 'dead'
                    return 'unknown'
            else:
                return 'unknown'
        try:
            exit_code = _wintypes.DWORD(0)
            if not _k32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return 'unknown'
            if exit_code.value != STILL_ACTIVE:
                return 'dead'
            if has_sync:
                wait_res = _k32.WaitForSingleObject(handle, 0)
                if wait_res == WAIT_OBJECT_0:
                    return 'dead'
                if wait_res == WAIT_TIMEOUT:
                    return 'alive'
                return 'unknown'
            return 'alive'
        finally:
            _k32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
        return 'alive'
    except ProcessLookupError:
        return 'dead'
    except PermissionError:
        return 'alive'
    except OSError:
        return 'unknown'


def _parse_and_validate_split_audit(data: dict, cfg: dict) -> tuple[dict, str, dict]:
    require(isinstance(data, dict), '划分审计输出必须为 JSON 对象')
    require(data.get('group_unit') == cfg['data']['group_unit'],
            f'审计 group_unit ({data.get("group_unit")}) 与配置 ({cfg["data"]["group_unit"]}) 不一致')
    splits = data.get('splits')
    needed = ['train', 'val'] + (['test'] if cfg['test']['policy'] == 'locked' else [])
    require(isinstance(splits, dict) and all(k in splits for k in needed),
            f'划分审计缺少必需分集: {", ".join(needed)}')

    seen = {}
    summary = {}
    canonical_ids = {}
    for name, info in splits.items():
        require(isinstance(info, dict), f'分集 {name} 必须为对象')
        ids = info.get('group_ids')
        require(isinstance(ids, list) and ids and all(isinstance(x, str) and x for x in ids),
                f'{name} 缺少非空字符串列表 group_ids')
        require(len(ids) == len(set(ids)), f'{name} 内部存在重复 group_id')
        for gid in ids:
            require(gid not in seen, f'检测到跨划分泄漏：分组 {gid} 同时出现在 {seen.get(gid)} 与 {name}')
            seen[gid] = name
        canonical_ids[name] = sorted(ids)
        summary[name] = {
            'n_groups': len(ids),
            'class_counts': info.get('class_counts'),
        }
    return summary, digest_json(canonical_ids), canonical_ids


def _is_ignored_relpath(rel_posix: str) -> bool:
    parts = [p for p in rel_posix.strip('/').split('/') if p]
    if any(p in _IGNORED_CODE_DIRS for p in parts):
        return True
    if parts and Path(parts[-1]).suffix.lower() in _IGNORED_CODE_SUFFIXES:
        return True
    return False


def _compute_code_identity(code_dir: Path, study_root: Path | None = None) -> dict:
    code_dir = safe_path(code_dir)
    require(code_dir.is_dir(), f'code_dir 目录不存在: {code_dir}')
    study_resolved = safe_path(study_root) if study_root is not None else None

    entries = []
    for dirpath, dirnames, filenames in os.walk(code_dir, topdown=True, followlinks=False):
        cur = Path(dirpath)
        kept_dirs = []
        for d in sorted(dirnames):
            if d in _IGNORED_CODE_DIRS:
                continue
            cand = cur / d
            if study_resolved is not None:
                try:
                    if cand.resolve() == study_resolved or cand.resolve().is_relative_to(study_resolved):
                        continue
                except OSError:
                    pass
            kept_dirs.append(d)
        dirnames[:] = kept_dirs

        for fname in sorted(filenames):
            if Path(fname).suffix.lower() in _IGNORED_CODE_SUFFIXES:
                continue
            full = cur / fname
            rel = full.relative_to(code_dir).as_posix()
            if full.is_symlink():
                entries.append([rel, 'symlink', os.readlink(full)])
            else:
                entries.append([rel, 'file', sha256_file(full)])
    entries.sort(key=lambda item: item[0])
    tree_sha256 = digest_json(entries)

    top_res = _git_run(code_dir, ['rev-parse', '--show-toplevel'])
    is_git = bool(top_res and top_res.returncode == 0 and top_res.stdout.strip())
    git_head = None
    git_short = None
    git_dirty = None
    git_status_sha256 = None
    git_diff_sha256 = None

    if is_git:
        git_top = safe_path(top_res.stdout.strip())
        study_rel_top = None
        if study_resolved is not None and study_resolved.is_relative_to(git_top):
            study_rel_top = study_resolved.relative_to(git_top).as_posix().rstrip('/')

        r_head = _git_run(code_dir, ['rev-parse', 'HEAD'])
        if r_head and r_head.returncode == 0 and r_head.stdout.strip():
            git_head = r_head.stdout.strip()
        r_short = _git_run(code_dir, ['rev-parse', '--short', 'HEAD'])
        if r_short and r_short.returncode == 0 and r_short.stdout.strip():
            git_short = r_short.stdout.strip()

        r_status = _git_run(code_dir, ['status', '--porcelain=v1', '--untracked-files=all', '--', '.'])
        status_lines = []
        if r_status and r_status.returncode == 0:
            for line in r_status.stdout.splitlines():
                if not line.strip():
                    continue
                path_part = line[3:].strip()
                if ' -> ' in path_part:
                    path_part = path_part.split(' -> ', 1)[1].strip()
                path_part = path_part.strip('"').replace('\\', '/')
                if _is_ignored_relpath(path_part):
                    continue
                if study_rel_top and (path_part == study_rel_top or path_part.startswith(study_rel_top + '/')):
                    continue
                status_lines.append(line)
        status_lines.sort()
        git_dirty = bool(status_lines)
        git_status_sha256 = digest_json(status_lines)

        if git_head:
            r_diff = _git_run(code_dir, ['diff', 'HEAD', '--', '.'], binary=True)
            diff_bytes = r_diff.stdout if r_diff and r_diff.returncode == 0 else b''
        else:
            r_d1 = _git_run(code_dir, ['diff', '--', '.'], binary=True)
            r_d2 = _git_run(code_dir, ['diff', '--cached', '--', '.'], binary=True)
            diff_bytes = (r_d1.stdout if r_d1 and r_d1.returncode == 0 else b'') + b'\n--CACHED--\n' + (
                r_d2.stdout if r_d2 and r_d2.returncode == 0 else b'')
        git_diff_sha256 = sha256_bytes(diff_bytes)

    digest = digest_json({
        'is_git_repo': is_git,
        'git_head': git_head,
        'git_dirty': git_dirty,
        'git_status_sha256': git_status_sha256,
        'git_diff_sha256': git_diff_sha256,
        'tree_sha256': tree_sha256,
    })
    return {
        'code_dir': str(code_dir),
        'is_git_repo': is_git,
        'git_head': git_head,
        'git_short': git_short,
        'git_dirty': git_dirty,
        'git_status_sha256': git_status_sha256,
        'git_diff_sha256': git_diff_sha256,
        'tree_sha256': tree_sha256,
        'file_count': len(entries),
        'digest': digest,
    }


def _resolve_split_reference_path(cfg: dict, state: dict) -> Path | None:
    ref = str((cfg.get('data') or {}).get('split_reference') or '').strip()
    if not ref:
        return None
    candidates: list[Path] = []
    p_ref = Path(ref)
    if p_ref.is_absolute():
        candidates.append(p_ref)
    else:
        candidates.append(Path(cfg['code_dir']) / ref)
        if state.get('project_root'):
            candidates.append(Path(state['project_root']) / ref)
        for dp in (cfg.get('data') or {}).get('paths', []):
            dpath = Path(dp)
            if dpath.is_dir():
                candidates.append(dpath / ref)
    for cand in candidates:
        try:
            if cand.is_file():
                return safe_path(cand)
        except (OSError, GateError):
            continue
    return None


def _compute_split_identity(root: Path, cfg: dict, state: dict) -> dict:
    audit_rec = state.get('audit')
    require(isinstance(audit_rec, dict) and audit_rec.get('passed') and audit_rec.get('path'),
            '划分审计尚未通过，无法计算 split_hash 身份快照')
    recorded_hash = audit_rec.get('split_hash')
    require(isinstance(recorded_hash, str) and recorded_hash, '状态中缺少已锁定的 split_hash')

    audit_path = safe_path(audit_rec['path'])
    require(audit_path.is_file(), f'split_hash 校验失败：划分审计证据文件缺失 ({audit_path})')
    audit_data = read_json(audit_path)
    _, audit_file_split_hash, _ = _parse_and_validate_split_audit(audit_data, cfg)
    audit_file_sha256 = sha256_file(audit_path)
    require(
        audit_file_split_hash == recorded_hash,
        f'split_hash 漂移/篡改：审计文件 {audit_path} 的重算 split_hash ({audit_file_split_hash[:12]}) '
        f'与已锁定值 ({recorded_hash[:12]}) 不一致',
    )

    split_ref_path = _resolve_split_reference_path(cfg, state)
    split_ref_sha256 = sha256_file(split_ref_path) if split_ref_path is not None else None

    # Re-run split_audit.command freshly into a temporary directory to detect live split drift on disk.
    py = str(safe_path(cfg['environment']['python']))
    with tempfile.TemporaryDirectory(prefix='medexp-split-verify-') as tmp_dir:
        tmp_out = Path(tmp_dir) / 'split-audit-live.json'
        tmp_log = Path(tmp_dir) / 'split-audit-live.log'
        argv = _expand_argv(cfg['split_audit']['command'], {'{python}': py, '{output}': str(tmp_out)})
        env = _build_env(cfg, {'ME_PHASE': 'audit_verify', 'ME_STUDY_ROOT': str(root)})
        proc = OwnedProcess(argv, str(safe_path(cfg['code_dir'])), env, str(tmp_log))
        try:
            code = proc.wait(timeout=float(cfg['split_audit'].get('timeout_seconds', 120)))
        except subprocess.TimeoutExpired:
            proc.terminate()
            raise GateError('实时校验 split_hash 时划分审计脚本超时')
        finally:
            proc.close()
        require(code == 0, f'实时校验 split_hash 失败：划分审计脚本退出码 {code}')
        require(tmp_out.is_file(), '实时校验 split_hash 失败：划分审计脚本未生成输出 JSON')
        live_data = read_json(tmp_out)
        _, live_split_hash, _ = _parse_and_validate_split_audit(live_data, cfg)

    require(
        live_split_hash == recorded_hash,
        f'split_hash 漂移/篡改：磁盘实时划分 split_hash ({live_split_hash[:12]}) '
        f'与审计锁定值 ({recorded_hash[:12]}) 不一致',
    )

    payload = {
        'split_hash': live_split_hash,
        'audit_file_sha256': audit_file_sha256,
        'audit_file_split_hash': audit_file_split_hash,
        'live_split_hash': live_split_hash,
        'split_reference': cfg['data']['split_reference'],
        'split_reference_sha256': split_ref_sha256,
    }
    return {
        **payload,
        'audit_file_path': str(audit_path),
        'split_reference_path': str(split_ref_path) if split_ref_path is not None else None,
        'digest': digest_json(payload),
    }


def _compute_runs_spec_digest(root: Path, cfg: dict, entry_ids: list[str],
                              run_ids_by_entry: dict[str, list[str]]) -> str:
    entry_map = {e['id']: e for e in cfg.get('entries', [])}
    items = []
    for eid in entry_ids:
        rids = list(run_ids_by_entry.get(eid) or [])
        run_entries = []
        for rid in rids:
            rdir = root / 'runs' / rid
            rec_path = rdir / 'record.json'
            res_path = rdir / 'result.json'
            rec_digest = None
            artifacts_digests = []
            if rec_path.is_file():
                rrec = read_json(rec_path)
                rec_digest = digest_json(rrec)
                for art in rrec.get('artifacts') or []:
                    ap = Path(art)
                    full_ap = safe_path(ap) if ap.is_absolute() else (rdir / ap)
                    artifacts_digests.append([
                        str(art),
                        sha256_file(full_ap) if full_ap.is_file() else 'missing',
                    ])
            else:
                rec_digest = 'missing'
            res_digest = sha256_file(res_path) if res_path.is_file() else 'missing'
            # Also hash top-level payload/checkpoint files in run_dir (excluding train.log, record.json, result.json).
            extra_files = []
            if rdir.is_dir():
                for child in sorted(rdir.iterdir(), key=lambda p: p.name):
                    if child.is_file() and child.name not in ('record.json', 'result.json', 'train.log'):
                        extra_files.append([child.name, sha256_file(child)])
            run_entries.append({
                'run_id': rid,
                'record_sha256': rec_digest,
                'result_sha256': res_digest,
                'artifacts': artifacts_digests,
                'files': extra_files,
            })
        items.append({
            'entry_id': eid,
            'entry_config': entry_map.get(eid),
            'runs': run_entries,
        })
    return digest_json(items)


def _compute_execution_snapshot(root: Path, cfg: dict, state: dict,
                                frozen_entries: list[str] | None = None,
                                frozen_runs: dict[str, list[str]] | None = None) -> dict:
    validate_config(cfg)
    config_sha256 = digest_json(cfg)
    route_revision = int(state['route_revision'])
    route_id = f'v{route_revision}'
    code_identity = _compute_code_identity(safe_path(cfg['code_dir']), study_root=root)
    split_identity = _compute_split_identity(root, cfg, state)
    entries_spec_sha256 = digest_json({
        'reference': cfg['reference'],
        'entries': cfg['entries'],
        'test': cfg['test'],
        'primary_metric': cfg['primary_metric'],
        'secondary_metrics': cfg.get('secondary_metrics', []),
        'seeds': cfg['seeds'],
    })

    valid = state.get('valid_entries', {})
    valid_ids = sorted(valid.keys())
    valid_runs = {eid: list((valid[eid] or {}).get('run_ids') or []) for eid in valid_ids}
    valid_entries_sha256 = _compute_runs_spec_digest(root, cfg, valid_ids, valid_runs)

    frozen_entries_spec_sha256 = None
    if frozen_entries is not None and frozen_runs is not None:
        frozen_entries_spec_sha256 = _compute_runs_spec_digest(
            root, cfg, list(frozen_entries),
            {eid: list(frozen_runs.get(eid) or []) for eid in frozen_entries},
        )

    core = {
        'route_id': route_id,
        'route_revision': route_revision,
        'code_identity_digest': code_identity['digest'],
        'config_sha256': config_sha256,
        'split_hash': split_identity['split_hash'],
        'split_identity_digest': split_identity['digest'],
        'entries_spec_sha256': entries_spec_sha256,
        'valid_entries_sha256': valid_entries_sha256,
        'frozen_entries_spec_sha256': frozen_entries_spec_sha256,
    }
    return {
        'captured_at': timestamp(),
        'route_id': route_id,
        'route_revision': route_revision,
        'code_identity': code_identity,
        'config_sha256': config_sha256,
        'split_hash': split_identity['split_hash'],
        'split_identity': split_identity,
        'entries_spec_sha256': entries_spec_sha256,
        'valid_entries_sha256': valid_entries_sha256,
        'frozen_entries_spec_sha256': frozen_entries_spec_sha256,
        'snapshot_digest': digest_json(core),
    }


def _assert_snapshot_parity(expected: dict, current: dict, stage_from: str, stage_to: str,
                            check_frozen_entries: bool = False) -> None:
    require(isinstance(expected, dict) and expected.get('snapshot_digest'),
            f'{stage_from} 缺少执行身份快照，请重新执行 {stage_from}')
    drifts: list[str] = []

    if current['route_revision'] != expected.get('route_revision') or current['route_id'] != expected.get('route_id'):
        drifts.append(f'route_id (expected={expected.get("route_id")}, current={current["route_id"]})')

    exp_code = expected.get('code_identity') or {}
    cur_code = current['code_identity']
    if cur_code['digest'] != exp_code.get('digest'):
        sub = []
        for field in ('is_git_repo', 'git_head', 'git_dirty', 'git_status_sha256', 'git_diff_sha256', 'tree_sha256'):
            if cur_code.get(field) != exp_code.get(field):
                sub.append(field)
        drifts.append(f'code_identity ({", ".join(sub) or "digest"})')

    if current['config_sha256'] != expected.get('config_sha256'):
        drifts.append(
            f'config.json/study-config.json (expected={str(expected.get("config_sha256"))[:12]}, '
            f'current={current["config_sha256"][:12]})'
        )

    exp_split = expected.get('split_identity') or {}
    cur_split = current['split_identity']
    if current['split_hash'] != expected.get('split_hash') or cur_split['digest'] != exp_split.get('digest'):
        drifts.append(
            f'split_hash (expected={str(expected.get("split_hash"))[:12]}, '
            f'current={current["split_hash"][:12]})'
        )

    if current['entries_spec_sha256'] != expected.get('entries_spec_sha256'):
        drifts.append(
            f'entries_spec (expected={str(expected.get("entries_spec_sha256"))[:12]}, '
            f'current={current["entries_spec_sha256"][:12]})'
        )

    if current['valid_entries_sha256'] != expected.get('valid_entries_sha256'):
        drifts.append(
            f'valid_entries/checkpoints (expected={str(expected.get("valid_entries_sha256"))[:12]}, '
            f'current={current["valid_entries_sha256"][:12]})'
        )

    if check_frozen_entries:
        if current.get('frozen_entries_spec_sha256') != expected.get('frozen_entries_spec_sha256'):
            drifts.append(
                f'frozen_entries_spec/checkpoints (expected={str(expected.get("frozen_entries_spec_sha256"))[:12]}, '
                f'current={str(current.get("frozen_entries_spec_sha256"))[:12]})'
            )

    if drifts:
        raise GateError(
            f'{stage_to} 与 {stage_from} 执行身份快照不一致（检测到漂移/篡改），已拒绝执行：{"; ".join(drifts)}'
        )


def _test_matches_freeze(rec: dict, freeze_id: str | None, route_revision: int, entry_id: str) -> bool:
    if rec.get('entry') != entry_id:
        return False
    if freeze_id and rec.get('freeze_id'):
        return rec.get('freeze_id') == freeze_id
    return rec.get('route_revision') == route_revision


def _effective_test_status(rec: dict) -> str:
    st = rec.get('status')
    if isinstance(st, str) and st:
        return st
    return 'completed' if not rec.get('error') else 'failed'


def _inspect_test_outputs(test_dir: Path | None, expected_paths: list[str] | None = None) -> dict:
    """Detect whether any test outputs/predictions/metrics landed on disk."""
    landed: set[str] = set()
    dir_exists = bool(test_dir is not None and test_dir.is_dir())
    if dir_exists and test_dir is not None:
        summary_path = (test_dir / 'summary.json').resolve()
        for dirpath, _, filenames in os.walk(test_dir):
            cur = Path(dirpath)
            for fname in filenames:
                fpath = (cur / fname).resolve()
                if fpath == summary_path:
                    continue
                if fname == 'test.log' and fpath.parent.parent == test_dir.resolve():
                    continue
                landed.add(str(fpath))
    for p_str in expected_paths or []:
        if not p_str:
            continue
        try:
            p = Path(p_str)
            if p.is_file():
                landed.add(str(p.resolve()))
        except OSError:
            continue
    return {
        'test_dir_exists': dir_exists,
        'landed_outputs': sorted(landed),
    }


def _check_environment(cfg: dict) -> dict:
    env_cfg = cfg['environment']
    py = str(safe_path(env_cfg['python']))
    r = subprocess.run(
        [py, '-X', 'utf8', '-c', 'import sys; print(sys.executable); print(sys.version.split()[0])'],
        capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
        creationflags=0x08000000 if os.name == 'nt' else 0,
    )
    require(r.returncode == 0, f'Python 解释器不可用: {r.stderr[-500:]}')
    lines = [x.strip() for x in r.stdout.splitlines() if x.strip()]
    info = {'python': lines[0] if lines else py, 'python_version': lines[1] if len(lines) > 1 else 'unknown',
            'device': env_cfg['device']}
    if env_cfg['device'] == 'cuda':
        rc = subprocess.run(
            [py, '-X', 'utf8', '-c',
             'import torch; assert torch.cuda.is_available(), "CUDA unavailable"; print(torch.cuda.get_device_name(0))'],
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=30,
            creationflags=0x08000000 if os.name == 'nt' else 0,
        )
        require(rc.returncode == 0, f'配置的 CUDA 设备不可用（不静默降级 CPU）: {rc.stderr[-500:]}')
        info['gpu'] = rc.stdout.strip()
    return info


def _remaining_budget(cfg: dict, state: dict) -> tuple[float, float | None]:
    spent = float(state.get('training_spent_seconds', 0.0))
    rem_train = float(cfg['budgets']['max_training_seconds']) - spent
    rem_deadline = None
    if cfg['budgets'].get('deadline_utc'):
        rem_deadline = (parse_utc(cfg['budgets']['deadline_utc']) - datetime.now(timezone.utc)).total_seconds()
    return rem_train, rem_deadline


def _build_env(cfg: dict, extra: dict[str, str]) -> dict[str, str]:
    env = dict(os.environ)
    env['PYTHONUTF8'] = '1'
    env['PYTHONUNBUFFERED'] = '1'
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    env.setdefault('WANDB_MODE', 'disabled')
    if not cfg['environment'].get('inherit_cache', True):
        cache_dir = extra.get('ME_CACHE_DIR')
        if cache_dir:
            env['TORCH_HOME'] = cache_dir
            env['HF_HOME'] = cache_dir
            env['TIMM_CACHE_DIR'] = cache_dir
    env.update(extra)
    return env


def _expand_argv(template: list[str], mapping: dict[str, str]) -> list[str]:
    out = []
    for token in template:
        val = token
        for k, v in mapping.items():
            val = val.replace(k, v)
        out.append(val)
    return out


def _append_route(root: Path, record: dict) -> None:
    with (root / 'routes.jsonl').open('a', encoding='utf-8', newline='\n') as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + '\n')
        fh.flush()
        os.fsync(fh.fileno())


def _load_routes(root: Path) -> list[dict]:
    p = root / 'routes.jsonl'
    if not p.is_file():
        return []
    return [json.loads(line) for line in p.read_text(encoding='utf-8').splitlines() if line.strip()]


def _summarize_entry_runs(root: Path, cfg: dict, entry_id: str, route_revision: int) -> dict | None:
    pm = cfg['primary_metric']['name']
    higher = cfg['primary_metric']['direction'] == 'higher'
    completed = []
    for rec_path in sorted((root / 'runs').glob('*/record.json')):
        rec = read_json(rec_path)
        if (rec.get('entry') == entry_id and rec.get('phase') == 'formal'
                and rec.get('status') == 'completed' and not rec.get('invalidated')
                and rec.get('route_revision') == route_revision):
            completed.append(rec)
    if not completed:
        return None
    # Keep latest completed run per seed if retried
    by_seed = {}
    for rec in completed:
        by_seed[rec['seed']] = rec
    ordered = [by_seed[s] for s in sorted(by_seed)]
    vals = [float(r['primary_value']) for r in ordered]
    sec_summary = {}
    for sec in cfg.get('secondary_metrics', []):
        name = sec['name']
        svals = [float(r['metrics'][name]) for r in ordered if name in r.get('metrics', {})]
        if svals:
            sec_summary[name] = {
                'mean': stats.aggregate(svals, 'mean', sec['direction'] == 'higher'),
                'sd': stats.seed_sd(svals),
            }
    return {
        'entry': entry_id,
        'route_revision': route_revision,
        'n_seeds': len(ordered),
        'seeds': [r['seed'] for r in ordered],
        'run_ids': [r['run_id'] for r in ordered],
        'values': vals,
        'mean': stats.aggregate(vals, 'mean', higher),
        'median': stats.aggregate(vals, 'median', higher),
        'sd': stats.seed_sd(vals),
        'secondary': sec_summary,
        'primary_metric': pm,
        'updated_at': timestamp(),
    }


# ---------------------------------------------------------------------------
# 1. init
# ---------------------------------------------------------------------------

def init(root: Path, config_path: Path, authorization: str | None = None) -> dict:
    root = safe_path(root)
    require(not root.exists(), f'实验输出目录已存在，请使用全新目录: {root}')
    cfg = validate_config(read_json(config_path))
    for data_p in cfg['data']['paths']:
        require(not root.is_relative_to(safe_path(data_p)), '实验输出目录不能位于原始数据目录内')

    env_info = _check_environment(cfg)
    proj_root = find_project_root(root, cfg.get('project_root'))

    root.mkdir(parents=True)
    for sub in ('plans/history', 'runs', 'tests', 'evidence'):
        (root / sub).mkdir(parents=True, exist_ok=True)

    plan_src = safe_path(cfg['plan_path'])
    shutil.copy2(plan_src, root / 'plans' / 'initial-plan.md')
    shutil.copy2(plan_src, root / 'plans' / 'history' / 'plan-v01.md')
    write_json(root / 'config.json', cfg)

    state = {
        'schema_version': 3,
        'study_id': cfg['study_id'],
        'status': 'initialized',
        'route_revision': 1,
        'created_at': timestamp(),
        'authorization': (authorization or '').strip() or 'author-initiated',
        'project_root': str(proj_root) if proj_root else None,
        'initial_plan_sha256': sha256_file(root / 'plans' / 'initial-plan.md'),
        'environment': env_info,
        'audit': None,
        'training_spent_seconds': 0.0,
        'valid_entries': {},
        'pretest_check': None,
        'frozen': None,
        'test_looks': 0,
        'tests': [],
    }
    save_state(root, state, 'initialized')
    _append_route(root, {
        'route_revision': 1,
        'time': timestamp(),
        'summary': '初始研究路线（v1）',
        'hypothesis': cfg['hypothesis'],
        'entries': [e['id'] for e in cfg['entries']],
        'reused_entries': [],
        'code_commit': _git_head(safe_path(cfg['code_dir'])),
    })
    sync_project_index(root, proj_root, state, cfg, '初始化实验课题（v1），待执行划分防泄漏审计')
    return state


# ---------------------------------------------------------------------------
# 2. audit
# ---------------------------------------------------------------------------

def audit(root: Path) -> dict:
    root = safe_path(root)
    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        require(state.get('frozen') is None, '方案已冻结，禁止重新审计划分')
        require(state.get('audit') is None, '划分审计已通过并锁定；更改划分须新建课题以避免混用证据')

        out_path = root / 'evidence' / f'split-audit-{uuid.uuid4().hex[:8]}.json'
        log_path = out_path.with_suffix('.log')
        py = str(safe_path(cfg['environment']['python']))
        argv = _expand_argv(cfg['split_audit']['command'], {'{python}': py, '{output}': str(out_path)})
        env = _build_env(cfg, {'ME_PHASE': 'audit', 'ME_STUDY_ROOT': str(root)})

        proc = OwnedProcess(argv, str(safe_path(cfg['code_dir'])), env, str(log_path))
        try:
            code = proc.wait(timeout=float(cfg['split_audit'].get('timeout_seconds', 120)))
        except subprocess.TimeoutExpired:
            proc.terminate()
            raise GateError(f'划分审计超时，详见日志: {log_path}')
        finally:
            proc.close()

        require(code == 0, f'划分审计脚本退出码 {code}，详见日志: {log_path}')
        require(out_path.is_file(), f'划分审计脚本未生成输出 JSON: {out_path}')
        data = read_json(out_path)
        summary, split_hash, _ = _parse_and_validate_split_audit(data, cfg)

        audit_rec = {
            'passed': True,
            'time': timestamp(),
            'path': str(out_path),
            'group_unit': data['group_unit'],
            'split_hash': split_hash,
            'summary': summary,
        }
        state['audit'] = audit_rec
        state['status'] = 'exploring'
        save_state(root, state, 'split_audit_passed')
        proj_root = find_project_root(root, state.get('project_root'))
        sync_project_index(root, proj_root, state, cfg, '划分防泄漏审计通过，已锁定 split_hash，进入探索实验')
        return audit_rec


# ---------------------------------------------------------------------------
# 3. run
# ---------------------------------------------------------------------------

def run_entry(root: Path, entry_id: str, seed: int, phase: str = 'formal',
              command_json: Path | None = None) -> dict:
    root = safe_path(root)
    require(phase in ('screening', 'formal'), 'phase 必须为 screening 或 formal')
    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        require(state.get('audit') and state['audit'].get('passed'), '请先运行 audit 通过划分防泄漏检查，再开始训练')
        require(state.get('frozen') is None and state.get('status') != 'finalized',
                '当前方案已冻结或定稿，禁止继续探索训练')
        entry = next((e for e in cfg['entries'] if e['id'] == entry_id), None)
        require(entry is not None, f'条目 {entry_id} 不在当前路线配置中')

        rem_train, rem_deadline = _remaining_budget(cfg, state)
        require(rem_train > 0, f'累计训练时长预算已用尽 ({state["training_spent_seconds"]:.1f}s / {cfg["budgets"]["max_training_seconds"]}s)')
        if rem_deadline is not None:
            require(rem_deadline > 0, f'整体截止时间已到 ({cfg["budgets"]["deadline_utc"]})')

        if command_json is not None:
            cmd_template = validate_command(read_json(command_json), 'command_json')
        elif phase == 'screening' and entry.get('screening_command'):
            cmd_template = list(entry['screening_command'])
        else:
            cmd_template = list(entry['command'])

        run_id = f'r-{uuid.uuid4().hex[:10]}'
        run_dir = root / 'runs' / run_id
        run_dir.mkdir(parents=True)
        tmp_dir = run_dir / 'tmp'
        tmp_dir.mkdir()
        cache_dir = run_dir / 'cache'
        if not cfg['environment'].get('inherit_cache', True):
            cache_dir.mkdir()

        py = str(safe_path(cfg['environment']['python']))
        argv = _expand_argv(cmd_template, {
            '{python}': py,
            '{seed}': str(seed),
            '{output_dir}': str(run_dir),
            '{entry}': entry_id,
            '{phase}': phase,
        })
        env = _build_env(cfg, {
            'ME_RUN_ID': run_id,
            'ME_ENTRY': entry_id,
            'ME_PHASE': phase,
            'ME_SEED': str(seed),
            'ME_OUTPUT_DIR': str(run_dir),
            'ME_STUDY_ROOT': str(root),
            'ME_DEVICE': cfg['environment']['device'],
            'ME_SPLIT_HASH': state['audit']['split_hash'],
            'ME_CACHE_DIR': str(cache_dir),
            'TMP': str(tmp_dir),
            'TEMP': str(tmp_dir),
        })

        timeout = min(float(cfg['budgets']['run_timeout_seconds']), rem_train)
        if rem_deadline is not None:
            timeout = min(timeout, rem_deadline)

        record = {
            'run_id': run_id,
            'entry': entry_id,
            'role': entry['role'],
            'phase': phase,
            'seed': seed,
            'route_revision': state['route_revision'],
            'command': argv,
            'code_commit': _git_head(safe_path(cfg['code_dir'])),
            'split_hash': state['audit']['split_hash'],
            'status': 'running',
            'started_at': timestamp(),
            'finished_at': None,
            'elapsed_seconds': 0.0,
            'exit_code': None,
            'primary_metric': cfg['primary_metric']['name'],
            'primary_value': None,
            'metrics': {},
            'artifacts': [],
            'notes': None,
            'error': None,
            'invalidated': False,
        }
        write_json(run_dir / 'record.json', record)

    # Execute outside the short state lock so status inspection stays responsive.
    log_path = run_dir / 'train.log'
    t0 = time.monotonic()
    exit_code = None
    error_msg = None
    proc = OwnedProcess(argv, str(safe_path(cfg['code_dir'])), env, str(log_path))
    try:
        exit_code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.terminate()
        error_msg = f'训练超时（>{timeout:.1f}s），已终止进程树并保留日志'
    except Exception as exc:
        proc.terminate()
        error_msg = f'进程执行异常: {type(exc).__name__}: {exc}'
    finally:
        proc.close()
    elapsed = time.monotonic() - t0

    # Parse result.json cleanly; never hard-crash the study on a failed run!
    metrics = {}
    primary_val = None
    artifacts = []
    notes = None
    cases_file = None

    if error_msg is None and exit_code != 0:
        error_msg = f'训练脚本非零退出（exit_code={exit_code}），详见 train.log'

    if error_msg is None:
        result_path = run_dir / 'result.json'
        if not result_path.is_file():
            error_msg = '训练进程退出码 0，但未在 ME_OUTPUT_DIR 生成 result.json'
        else:
            try:
                res = read_json(result_path)
                raw_metrics = res.get('metrics')
                require(isinstance(raw_metrics, dict), 'result.json 必须包含 metrics 对象')
                pm_name = cfg['primary_metric']['name']
                require(pm_name in raw_metrics, f'result.json 缺少主指标 {pm_name}')
                primary_val = number(raw_metrics[pm_name], f'metrics.{pm_name}')
                for k, v in raw_metrics.items():
                    if isinstance(v, (int, float)) and not isinstance(v, bool):
                        metrics[k] = float(v)
                if isinstance(res.get('artifacts'), list):
                    artifacts = [str(x) for x in res['artifacts']]
                if isinstance(res.get('notes'), str):
                    notes = res['notes']
                # Optional cases.jsonl presence check (never mandatory for multi-class/global metrics)
                cpath = res.get('cases_path')
                cand_cases = inside(run_dir, cpath) if isinstance(cpath, str) and cpath else (run_dir / 'cases.jsonl')
                if cand_cases.is_file():
                    cases_file = str(cand_cases)
            except Exception as exc:
                error_msg = f'解析 result.json 失败: {exc}'

    status_val = 'completed' if error_msg is None else 'failed'
    record.update(
        status=status_val,
        finished_at=timestamp(),
        elapsed_seconds=round(elapsed, 3),
        exit_code=exit_code,
        primary_value=primary_val,
        metrics=metrics,
        artifacts=artifacts,
        notes=notes,
        cases_file=cases_file,
        error=error_msg,
    )
    write_json(run_dir / 'record.json', record)

    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        state['training_spent_seconds'] = round(float(state.get('training_spent_seconds', 0.0)) + elapsed, 3)
        if status_val == 'completed' and phase == 'formal':
            summary = _summarize_entry_runs(root, cfg, entry_id, state['route_revision'])
            if summary:
                state['valid_entries'][entry_id] = summary
        save_state(root, state, f'run_{status_val}:{entry_id}:seed={seed}')
        proj_root = find_project_root(root, state.get('project_root'))
        note = (f'完成 `{entry_id}` ({phase}, seed={seed}): {cfg["primary_metric"]["name"]}={primary_val:.4g}'
                if status_val == 'completed'
                else f'`{entry_id}` ({phase}, seed={seed}) 失败：{error_msg}')
        sync_project_index(root, proj_root, state, cfg, note)
    return record


# ---------------------------------------------------------------------------
# 4. revise (Plan <-> Experiment co-evolution)
# ---------------------------------------------------------------------------

def revise_route(root: Path, summary: str, entries_json: Path | None = None,
                 reference: str | None = None, hypothesis: str | None = None,
                 plan_file: Path | None = None,
                 reusable_entries: list[str] | None = None,
                 invalidate_entries: list[str] | None = None) -> dict:
    root = safe_path(root)
    require(isinstance(summary, str) and summary.strip(), '必须写明本次修订路线的诊断原因与变动摘要')
    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        require(state.get('frozen') is None and state.get('status') != 'finalized',
                '当前方案已冻结或定稿，禁止自动修订路线')
        max_routes = int(cfg['budgets']['max_routes'])
        next_rev = int(state['route_revision']) + 1
        require(next_rev <= max_routes, f'已达到授权路线修订上限（{max_routes} 轮）；请向作者汇报当前结果')

        old_entries = {e['id']: e for e in cfg['entries']}
        new_cfg = copy.deepcopy(cfg)
        if entries_json is not None:
            new_entries = read_json(entries_json)
            new_ref = reference or new_cfg['reference']
            validate_entries(new_entries, new_ref)
            new_cfg['entries'] = new_entries
            new_cfg['reference'] = new_ref
        elif reference is not None:
            validate_entries(new_cfg['entries'], reference)
            new_cfg['reference'] = reference

        if hypothesis and hypothesis.strip():
            new_cfg['hypothesis'] = hypothesis.strip()

        new_entry_map = {e['id']: e for e in new_cfg['entries']}
        inv_set = set(invalidate_entries or [])
        explicit_reuse = set(reusable_entries or [])

        # Preserve unaffected entries (e.g., unchanged baseline/comparison); drop removed or invalidated entries.
        kept_valid = {}
        reused = []
        for eid, info in state.get('valid_entries', {}).items():
            if eid not in new_entry_map or eid in inv_set:
                continue
            same_cmd = old_entries.get(eid, {}).get('command') == new_entry_map[eid].get('command')
            if eid in explicit_reuse or (same_cmd and new_entry_map[eid]['role'] in ('baseline', 'comparison')):
                kept_valid[eid] = {**info, 'reused_in_revision': next_rev}
                reused.append(eid)

        state['route_revision'] = next_rev
        state['valid_entries'] = kept_valid
        state['pretest_check'] = None  # Any route change requires a fresh pre-test check before freezing
        write_json(root / 'config.json', new_cfg)

        proj_root = find_project_root(root, state.get('project_root'))
        plan_sync_res = None
        if plan_file is not None:
            plan_sync_res = archive_and_update_plan(root, proj_root, plan_file, next_rev)

        route_rec = {
            'route_revision': next_rev,
            'time': timestamp(),
            'summary': summary.strip(),
            'hypothesis': new_cfg['hypothesis'],
            'entries': [e['id'] for e in new_cfg['entries']],
            'reused_entries': reused,
            'invalidated_entries': sorted(inv_set),
            'code_commit': _git_head(safe_path(new_cfg['code_dir'])),
            'plan_sync': plan_sync_res,
        }
        _append_route(root, route_rec)
        save_state(root, state, f'route_revised_v{next_rev}')
        sync_project_index(root, proj_root, state, new_cfg,
                           f'修订至路线 v{next_rev}：{summary.strip()}（复用：{", ".join(reused) or "无"}）')
        return {'state': state, 'route': route_rec}


# ---------------------------------------------------------------------------
# 5. status
# ---------------------------------------------------------------------------

def status(root: Path) -> dict:
    root = safe_path(root)
    state = load_state(root)
    cfg = read_json(root / 'config.json')
    rem_train, rem_deadline = _remaining_budget(cfg, state)
    in_flight = []
    for t in state.get('tests', []):
        if _effective_test_status(t) == 'in_flight':
            liveness = _check_pid_liveness(t.get('pid'), t.get('host'))
            in_flight.append({
                'test_id': t.get('test_id'),
                'attempt_id': t.get('attempt_id'),
                'entry': t.get('entry'),
                'route_revision': t.get('route_revision'),
                'freeze_id': t.get('freeze_id'),
                'pid': t.get('pid'),
                'host': t.get('host'),
                'started_at': t.get('started_at') or t.get('time'),
                'pid_liveness': liveness,
            })
    return {
        'study_id': state['study_id'],
        'status': state['status'],
        'route_revision': state['route_revision'],
        'max_routes': cfg['budgets']['max_routes'],
        'audit_passed': bool((state.get('audit') or {}).get('passed')),
        'split_hash': (state.get('audit') or {}).get('split_hash'),
        'primary_metric': cfg['primary_metric'],
        'training_spent_seconds': state['training_spent_seconds'],
        'training_remaining_seconds': round(max(0.0, rem_train), 2),
        'deadline_remaining_seconds': round(rem_deadline, 2) if rem_deadline is not None else None,
        'entries': [e['id'] for e in cfg['entries']],
        'valid_entries': state.get('valid_entries', {}),
        'pretest_check': state.get('pretest_check'),
        'frozen': state.get('frozen'),
        'test_looks': state.get('test_looks', 0),
        'tests': state.get('tests', []),
        'in_flight_tests': in_flight,
        'needs_reconciliation': any(item['pid_liveness'] != 'alive' for item in in_flight),
    }


# ---------------------------------------------------------------------------
# 6. pretest-check (Single independent read-only check before freezing/testing)
# ---------------------------------------------------------------------------

def pretest_check(root: Path, reviewer: str, verdict: str, summary: str,
                  checked_files: list[str] | None = None) -> dict:
    root = safe_path(root)
    require(isinstance(reviewer, str) and reviewer.strip(), '请提供核查者标识（如独立子代理/审阅者名）')
    require(verdict in ('pass', 'block'), 'verdict 必须为 pass 或 block')
    require(isinstance(summary, str) and summary.strip(), '请写明核查结论与依据')
    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        require(state.get('audit') and state['audit'].get('passed'), '划分审计尚未通过，不能执行测试前核查')
        snapshot = _compute_execution_snapshot(root, cfg, state)
        rec = {
            'reviewer': reviewer.strip(),
            'verdict': verdict,
            'summary': summary.strip(),
            'checked_files': list(checked_files or []),
            'route_revision': state['route_revision'],
            'route_id': snapshot['route_id'],
            'code_commit': snapshot['code_identity']['git_short'],
            'split_hash': snapshot['split_hash'],
            'config_sha256': snapshot['config_sha256'],
            'snapshot': snapshot,
            'time': timestamp(),
        }
        write_json(root / 'evidence' / f'pretest-check-v{state["route_revision"]:02d}-{uuid.uuid4().hex[:6]}.json', rec)
        state['pretest_check'] = rec
        save_state(root, state, f'pretest_check_{verdict}')
        return rec


# ---------------------------------------------------------------------------
# 7. freeze (Author selects winning route & entries before locked test)
# ---------------------------------------------------------------------------

def freeze(root: Path, entry_ids: list[str], statement: str) -> dict:
    root = safe_path(root)
    require(bool(entry_ids), '请至少指定一个要冻结的条目 id')
    require(isinstance(statement, str) and statement.strip(), '必须记录作者选定最终路线的确认语句')
    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        require(state.get('frozen') is None, '当前课题已经冻结')
        check = state.get('pretest_check')
        require(check and check.get('verdict') == 'pass' and check.get('route_revision') == state['route_revision'],
                '冻结前必须完成当前路线的独立测试前核查（pretest-check --verdict pass）')

        valid = state.get('valid_entries', {})
        frozen_runs = {}
        for eid in entry_ids:
            require(eid in valid and valid[eid].get('run_ids'), f'条目 {eid} 尚无有效的正式验证运行，不能冻结')
            frozen_runs[eid] = list(valid[eid]['run_ids'])

        current_snapshot = _compute_execution_snapshot(
            root, cfg, state,
            frozen_entries=list(entry_ids),
            frozen_runs=frozen_runs,
        )
        _assert_snapshot_parity(
            check.get('snapshot'),
            current_snapshot,
            stage_from='pretest-check',
            stage_to='freeze',
            check_frozen_entries=False,
        )

        freeze_id = f'frz-{uuid.uuid4().hex[:10]}'
        frozen_info = {
            'freeze_id': freeze_id,
            'route_revision': state['route_revision'],
            'route_id': current_snapshot['route_id'],
            'entries': list(entry_ids),
            'run_ids_by_entry': frozen_runs,
            'statement': statement.strip(),
            'pretest_check': check,
            'code_commit': current_snapshot['code_identity']['git_short'],
            'split_hash': current_snapshot['split_hash'],
            'config_sha256': current_snapshot['config_sha256'],
            'snapshot': current_snapshot,
            'time': timestamp(),
        }
        state['frozen'] = frozen_info
        state['status'] = 'frozen'
        save_state(root, state, 'route_frozen_for_test')
        proj_root = find_project_root(root, state.get('project_root'))
        sync_project_index(root, proj_root, state, cfg,
                           f'已冻结最终路线 v{state["route_revision"]}（条目：{", ".join(entry_ids)}），待锁定测试')
        return frozen_info


# ---------------------------------------------------------------------------
# 8. test (Locked test set — report only, never feeds back into search)
# ---------------------------------------------------------------------------

def _transition_test_record(root: Path, test_id: str, attempt_id: str, updates: dict, event: str,
                            cfg: dict, note: str) -> dict:
    with locked(root):
        state = load_state(root)
        target = None
        for rec in state.get('tests', []):
            if rec.get('test_id') == test_id and rec.get('attempt_id') == attempt_id:
                target = rec
                break
        require(target is not None, f'内部状态异常：未找到预留的锁定测试记录 {test_id}')
        target.update(updates)
        test_dir = Path(target['test_dir'])
        if test_dir.is_dir():
            write_json(test_dir / 'summary.json', target)
        save_state(root, state, event)
        proj_root = find_project_root(root, state.get('project_root'))
        sync_project_index(root, proj_root, state, cfg, note)
        return copy.deepcopy(target)


def run_test(root: Path, entry_id: str, rationale: str = '冻结最终路线后统一评估锁定测试集') -> dict:
    root = safe_path(root)
    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        require(cfg['test']['policy'] == 'locked', '当前配置未设锁定测试集（test.policy=none）')
        frozen = state.get('frozen')
        require(frozen is not None, '必须先通过 pretest-check 并 freeze 最终路线后，才允许运行锁定测试集')
        require(entry_id in frozen['entries'], f'条目 {entry_id} 不在已冻结清单中: {frozen["entries"]}')

        freeze_id = frozen.get('freeze_id')
        frozen_rev = int(frozen['route_revision'])
        for rec in state.get('tests', []):
            if not _test_matches_freeze(rec, freeze_id, frozen_rev, entry_id):
                continue
            st = _effective_test_status(rec)
            if st == 'in_flight':
                liveness = _check_pid_liveness(rec.get('pid'), rec.get('host'))
                if liveness == 'alive':
                    raise GateError(
                        f'条目 {entry_id} 的锁定测试 ({rec.get("test_id")}) 正在执行中'
                        f'（status=in_flight, pid={rec.get("pid")}, started_at={rec.get("started_at")}），'
                        f'严禁并发重复评估锁定测试集'
                    )
                if liveness == 'dead':
                    raise GateError(
                        f'条目 {entry_id} 存在异常中断的 in_flight 锁定测试记录 ({rec.get("test_id")}, '
                        f'pid={rec.get("pid")})，需先通过 reconcile-test 显式和解后再决定后续操作'
                    )
                raise GateError(
                    f'条目 {entry_id} 存在存活状态不可确认的 in_flight 锁定测试记录 ({rec.get("test_id")}, '
                    f'pid={rec.get("pid")}, liveness=unknown)，按 fail-closed 原则阻断重复测试'
                )
            if st in ('completed', 'passed'):
                raise GateError(f'条目 {entry_id} 在当前冻结路线已完成锁定测试 ({rec.get("test_id")})，不重复消耗查看次数')
            if st == 'reconciled_consumed':
                raise GateError(
                    f'条目 {entry_id} 的锁定测试 ({rec.get("test_id")}) 此前中断时已产出测试输出并经和解消费'
                    f'（status=reconciled_consumed），禁止静默重跑'
                )
            if st == 'failed':
                prior_landed = list(rec.get('landed_outputs') or [])
                if not prior_landed and rec.get('test_dir'):
                    insp = _inspect_test_outputs(
                        Path(rec['test_dir']),
                        list(rec.get('expected_output_paths') or []) + list(rec.get('expected_cases_paths') or []),
                    )
                    prior_landed = insp['landed_outputs']
                if prior_landed:
                    raise GateError(
                        f'条目 {entry_id} 先前失败的锁定测试 ({rec.get("test_id")}) 已产生测试输出文件'
                        f'（{len(prior_landed)} 个），按锁定测试保护原则禁止静默重跑'
                    )

        # Verify cryptographic/snapshot parity freshly on disk BEFORE reserving or spawning anything.
        current_snapshot = _compute_execution_snapshot(
            root, cfg, state,
            frozen_entries=list(frozen['entries']),
            frozen_runs=frozen['run_ids_by_entry'],
        )
        _assert_snapshot_parity(
            frozen.get('snapshot'),
            current_snapshot,
            stage_from='freeze',
            stage_to='test',
            check_frozen_entries=True,
        )

        run_ids = list(frozen['run_ids_by_entry'][entry_id])
        state['test_looks'] = int(state.get('test_looks', 0)) + 1
        look_num = state['test_looks']
        test_id = f't-{uuid.uuid4().hex[:8]}'
        attempt_id = f'att-{uuid.uuid4().hex[:10]}'
        test_dir = root / 'tests' / test_id
        test_dir.mkdir(parents=True)
        started_at = timestamp()
        expected_outputs = [str(test_dir / rid / 'result.json') for rid in run_ids]
        expected_cases = [str(test_dir / rid / 'cases.jsonl') for rid in run_ids]

        reservation = {
            'test_id': test_id,
            'attempt_id': attempt_id,
            'freeze_id': freeze_id,
            'entry': entry_id,
            'route_revision': frozen_rev,
            'look_number': look_num,
            'status': 'in_flight',
            'pid': os.getpid(),
            'host': socket.gethostname(),
            'started_at': started_at,
            'finished_at': None,
            'time': started_at,
            'rationale': rationale,
            'test_dir': str(test_dir),
            'expected_run_ids': run_ids,
            'expected_output_paths': expected_outputs,
            'expected_cases_paths': expected_cases,
            'snapshot_digest': current_snapshot['snapshot_digest'],
            'exit_codes': {},
            'landed_outputs': [],
            'summary': None,
            'error': None,
            'reconciliation': None,
        }
        state['tests'].append(reservation)
        write_json(test_dir / 'summary.json', reservation)
        save_state(root, state, f'locked_test_in_flight:{entry_id}:{test_id}')
        audit_path = Path(state['audit']['path'])
        locked_split_hash = state['audit']['split_hash']

    audit_data = read_json(audit_path)
    expected_test_ids = set(audit_data['splits']['test']['group_ids'])
    py = str(safe_path(cfg['environment']['python']))
    pm_name = cfg['primary_metric']['name']
    higher = cfg['primary_metric']['direction'] == 'higher'

    per_run = []
    exit_codes: dict[str, int | None] = {}
    error_msg = None
    interrupted_exc: BaseException | None = None

    try:
        for rid in run_ids:
            rdir = root / 'runs' / rid
            rrec = read_json(rdir / 'record.json')
            out_dir = test_dir / rid
            out_dir.mkdir(parents=True)
            argv = _expand_argv(cfg['test']['command'], {
                '{python}': py,
                '{run_dir}': str(rdir),
                '{output}': str(out_dir),
                '{entry}': entry_id,
                '{seed}': str(rrec['seed']),
            })
            env = _build_env(cfg, {
                'ME_PHASE': 'test',
                'ME_RUN_ID': rid,
                'ME_RUN_DIR': str(rdir),
                'ME_OUTPUT_DIR': str(out_dir),
                'ME_DEVICE': cfg['environment']['device'],
                'ME_SPLIT_HASH': locked_split_hash,
            })
            proc = OwnedProcess(argv, str(safe_path(cfg['code_dir'])), env, str(out_dir / 'test.log'))
            try:
                code = proc.wait(timeout=float(cfg['test'].get('timeout_seconds', 600)))
                exit_codes[rid] = code
            except subprocess.TimeoutExpired:
                proc.terminate()
                exit_codes[rid] = None
                error_msg = f'测试脚本超时（run={rid}）'
                break
            except BaseException:
                proc.terminate()
                raise
            finally:
                proc.close()

            if code != 0:
                error_msg = f'测试脚本非零退出（run={rid}, exit_code={code}）'
                break
            res_path = out_dir / 'result.json'
            if not res_path.is_file():
                error_msg = f'测试脚本未生成 result.json（run={rid}）'
                break
            try:
                res = read_json(res_path)
                raw_metrics = res.get('metrics', {})
                pval = number(raw_metrics.get(pm_name), f'test metrics.{pm_name}')
                cases_p = out_dir / 'cases.jsonl'
                if cases_p.is_file():
                    # Verify case_id coverage matches audited test split whenever cases.jsonl is provided
                    seen_ids = set()
                    for line in cases_p.read_text(encoding='utf-8').splitlines():
                        if line.strip():
                            seen_ids.add(json.loads(line)['case_id'])
                    require(seen_ids == expected_test_ids, '测试 cases.jsonl 的 case_id 与划分审计 test 分组不一致')
                per_run.append({
                    'run_id': rid,
                    'seed': rrec['seed'],
                    'primary_value': pval,
                    'metrics': {k: float(v) for k, v in raw_metrics.items() if isinstance(v, (int, float)) and not isinstance(v, bool)},
                    'cases_file': str(cases_p) if cases_p.is_file() else None,
                })
            except Exception as exc:
                error_msg = f'测试结果校验失败（run={rid}）: {exc}'
                break
    except Exception as exc:
        error_msg = f'测试执行异常: {type(exc).__name__}: {exc}'
    except BaseException as exc:
        interrupted_exc = exc
        error_msg = f'测试执行被中断: {type(exc).__name__}'

    summary = None
    if error_msg is None and per_run:
        vals = [r['primary_value'] for r in per_run]
        summary = {
            'n_seeds': len(vals),
            'values': vals,
            'mean': stats.aggregate(vals, 'mean', higher),
            'median': stats.aggregate(vals, 'median', higher),
            'sd': stats.seed_sd(vals),
            'per_run': per_run,
        }

    insp = _inspect_test_outputs(test_dir, expected_outputs + expected_cases)
    finished_at = timestamp()
    terminal_status = 'completed' if (error_msg is None and summary is not None) else 'failed'
    note = (f'锁定测试 `{entry_id}`：{pm_name}={summary["mean"]:.4g} ± {summary["sd"]:.4g}（仅报告）'
            if summary else f'锁定测试 `{entry_id}` 失败：{error_msg}')
    final_rec = _transition_test_record(
        root, test_id, attempt_id,
        updates={
            'status': terminal_status,
            'finished_at': finished_at,
            'time': finished_at,
            'exit_codes': exit_codes,
            'landed_outputs': insp['landed_outputs'],
            'summary': summary,
            'error': error_msg,
        },
        event=f'locked_test_{terminal_status}:{entry_id}:{test_id}',
        cfg=cfg,
        note=note,
    )
    if interrupted_exc is not None:
        raise interrupted_exc
    return final_rec


def reconcile_test(root: Path, entry_id: str | None = None, test_id: str | None = None,
                   reason: str = '') -> dict:
    """Explicit, fail-closed reconciliation for an orphaned in_flight locked-test record.

    Semantics:
      - Fail closed (raise GateError, leave record in_flight) if recorded PID is alive or
        liveness is unverifiable (e.g. invalid PID, remote host, permission/OS error).
      - Once confirmed dead:
        * If ANY test output/prediction/metric file landed OR test_dir is missing (cannot
          prove zero outputs), transition to status='reconciled_consumed' (allows_rerun=False),
          permanently consuming this locked-test attempt to prevent silent retries.
        * ONLY when confirmed dead AND test_dir exists AND zero test outputs landed,
          transition to status='reconciled_aborted' (allows_rerun=True), recording the
          full interruption audit trail while permitting an explicit fresh run_test.
    """
    root = safe_path(root)
    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        candidates = [
            rec for rec in state.get('tests', [])
            if _effective_test_status(rec) == 'in_flight'
            and (entry_id is None or rec.get('entry') == entry_id)
            and (test_id is None or rec.get('test_id') == test_id)
        ]
        require(bool(candidates), '未找到匹配的 in_flight 锁定测试记录，无需和解')
        require(len(candidates) == 1,
                f'找到多条匹配的 in_flight 记录 ({[c.get("test_id") for c in candidates]})，请指定 --test-id 或 --entry')

        rec = candidates[0]
        pid = rec.get('pid')
        host = rec.get('host')
        liveness = _check_pid_liveness(pid, host)
        if liveness == 'alive':
            raise GateError(
                f'锁定测试记录 {rec.get("test_id")} (entry={rec.get("entry")}, pid={pid}) 所属进程仍在运行，'
                f'按 fail-closed 原则拒绝和解'
            )
        if liveness != 'dead':
            raise GateError(
                f'锁定测试记录 {rec.get("test_id")} (entry={rec.get("entry")}, pid={pid}, host={host}) '
                f'进程存活状态不可确认（liveness={liveness}），按 fail-closed 原则拒绝和解'
            )

        test_dir = Path(rec['test_dir']) if rec.get('test_dir') else None
        expected = list(rec.get('expected_output_paths') or []) + list(rec.get('expected_cases_paths') or [])
        insp = _inspect_test_outputs(test_dir, expected)
        landed = insp['landed_outputs']
        dir_exists = insp['test_dir_exists']

        reconciled_at = timestamp()
        if landed or not dir_exists:
            new_status = 'reconciled_consumed'
            outcome = 'consumed_outputs_landed' if landed else 'consumed_missing_test_dir'
            allows_rerun = False
            default_reason = (
                f'中断的锁定测试已产出 {len(landed)} 个输出/指标文件，按锁定测试一次性原则消费本次机会（禁止重跑）'
                if landed else
                '中断的锁定测试目录缺失，无法证明零输出落盘，按 fail-closed 原则消费本次机会（禁止重跑）'
            )
            err_msg = (
                '锁定测试中断前已有输出落盘，经 reconcile-test 和解后标记为已消费（reconciled_consumed）'
                if landed else
                '锁定测试目录缺失且进程已中断，经 reconcile-test fail-closed 和解为已消费（reconciled_consumed）'
            )
        else:
            new_status = 'reconciled_aborted'
            outcome = 'aborted_no_output'
            allows_rerun = True
            default_reason = '已确认中断进程终止且零测试输出/指标落盘，归档中断记录并允许显式重跑'
            err_msg = '锁定测试进程中断且确认无输出落盘，经 reconcile-test 归档（reconciled_aborted）'

        reconcile_info = {
            'reconciled_at': reconciled_at,
            'outcome': outcome,
            'pid_checked': pid,
            'host_checked': host,
            'pid_liveness': liveness,
            'test_dir_exists': dir_exists,
            'landed_outputs': landed,
            'allows_rerun': allows_rerun,
            'reason': reason.strip() if isinstance(reason, str) and reason.strip() else default_reason,
        }
        rec.update({
            'status': new_status,
            'finished_at': reconciled_at,
            'time': reconciled_at,
            'landed_outputs': landed,
            'error': err_msg,
            'reconciliation': reconcile_info,
        })
        if test_dir is not None and test_dir.is_dir():
            write_json(test_dir / 'summary.json', rec)

        audit_file = root / 'evidence' / f'test-reconcile-{rec["test_id"]}-{uuid.uuid4().hex[:6]}.json'
        write_json(audit_file, {
            'test_id': rec['test_id'],
            'attempt_id': rec.get('attempt_id'),
            'entry': rec.get('entry'),
            'route_revision': rec.get('route_revision'),
            'freeze_id': rec.get('freeze_id'),
            'new_status': new_status,
            'reconciliation': reconcile_info,
        })
        save_state(root, state, f'locked_test_reconciled:{rec.get("entry")}:{rec["test_id"]}:{new_status}')
        proj_root = find_project_root(root, state.get('project_root'))
        sync_project_index(
            root, proj_root, state, cfg,
            f'和解中断的锁定测试 `{rec.get("entry")}` ({rec["test_id"]}) -> `{new_status}`（allows_rerun={allows_rerun}）',
        )
        return {
            'test_record': copy.deepcopy(rec),
            'audit_path': str(audit_file),
            'allows_rerun': allows_rerun,
        }


# ---------------------------------------------------------------------------
# 9. export & finalize
# ---------------------------------------------------------------------------

def _optional_paired_ci(cfg: dict, runs_a: list[Path], runs_b: list[Path]) -> dict | None:
    ci_cfg = cfg.get('ci')
    if not ci_cfg:
        return None
    if not runs_a or not runs_b or any(not p.is_file() for p in runs_a + runs_b):
        return None
    try:
        st = ci_cfg['statistic']
        a_cases = [stats.read_cases(p, st) for p in runs_a]
        b_cases = [stats.read_cases(p, st) for p in runs_b]
        return stats.paired_bootstrap(
            st, a_cases, b_cases,
            higher=cfg['primary_metric']['direction'] == 'higher',
            resamples=int(ci_cfg.get('resamples', 1000)),
            level=float(ci_cfg.get('level', 0.95)),
            seed=int(ci_cfg.get('seed', 42)),
        )
    except Exception as exc:
        return {'note': f'未计算配对 CI: {exc}'}


def export_report(root: Path) -> dict:
    root = safe_path(root)
    state = load_state(root)
    cfg = read_json(root / 'config.json')
    routes = _load_routes(root)
    all_runs = [read_json(p) for p in sorted((root / 'runs').glob('*/record.json'))]
    pm = cfg['primary_metric']['name']
    ref_id = cfg['reference']
    valid = state.get('valid_entries', {})

    val_comparisons = {}
    if ref_id in valid:
        ref_cases = [root / 'runs' / rid / 'cases.jsonl' for rid in valid[ref_id]['run_ids']]
        for eid, info in valid.items():
            if eid == ref_id:
                continue
            cand_cases = [root / 'runs' / rid / 'cases.jsonl' for rid in info['run_ids']]
            ci = _optional_paired_ci(cfg, cand_cases, ref_cases)
            if ci:
                val_comparisons[eid] = ci

    report_data = {
        'study_id': cfg['study_id'],
        'task': cfg['task'],
        'status': state['status'],
        'route_revision': state['route_revision'],
        'primary_metric': cfg['primary_metric'],
        'audit': state.get('audit'),
        'budgets': {
            'training_spent_seconds': state['training_spent_seconds'],
            'max_training_seconds': cfg['budgets']['max_training_seconds'],
            'route_revision': state['route_revision'],
            'max_routes': cfg['budgets']['max_routes'],
            'deadline_utc': cfg['budgets'].get('deadline_utc'),
        },
        'routes': routes,
        'valid_entries': valid,
        'validation_comparisons': val_comparisons,
        'pretest_check': state.get('pretest_check'),
        'frozen': state.get('frozen'),
        'test_looks': state.get('test_looks', 0),
        'tests': state.get('tests', []),
        'runs': all_runs,
    }
    write_json(root / 'report.json', report_data)

    md = [
        f'# 实验报告：{cfg["study_id"]}',
        '',
        f'- **任务**：{cfg["task"]} ｜ **主指标**：`{pm}`（{cfg["primary_metric"]["direction"]}）',
        f'- **当前状态**：`{state["status"]}` ｜ **当前路线**：`v{state["route_revision"]} / {cfg["budgets"]["max_routes"]}`',
        f'- **累计训练耗时**：`{state["training_spent_seconds"]:.1f}s / {cfg["budgets"]["max_training_seconds"]}s`',
        f'- **划分防泄漏审计**：`{"PASS" if (state.get("audit") or {}).get("passed") else "未运行"}`（split_hash: `{(state.get("audit") or {}).get("split_hash", "—")[:12]}`）',
        '',
        '## 1. 路线演进摘要',
        '',
        '| 路线 | 时间 (UTC) | 修订依据 / 变更说明 | 复用条目 | 包含条目 |',
        '|---|---|---|---|---|',
    ]
    for rt in routes:
        md.append(
            f'| v{rt["route_revision"]} | {rt["time"][:19]} | {rt["summary"]} | '
            f'{", ".join(rt.get("reused_entries") or []) or "—"} | {", ".join(rt.get("entries") or [])} |'
        )

    md += [
        '',
        f'## 2. 当前路线验证集结果（参照基线：`{ref_id}`）',
        '',
        f'| 条目 | 角色 | Seed 数 | {pm}（均值 ± SD） | 来源路线 | 相对基线配对 CI |',
        '|---|---|---:|---|---|---|',
    ]
    for entry in cfg['entries']:
        eid = entry['id']
        info = valid.get(eid)
        if info:
            sd_str = f'{info["sd"]:.4g}' if info['n_seeds'] >= 2 else '—'
            ci = val_comparisons.get(eid)
            ci_str = (f'Δ={ci["effect"]:.4g} [{ci["ci_low"]:.4g}, {ci["ci_high"]:.4g}]'
                      if ci and 'effect' in ci else (ci.get('note', '—') if ci else '—'))
            md.append(f'| `{eid}` | {entry["role"]} | {info["n_seeds"]} | {info["mean"]:.4g} ± {sd_str} | v{info["route_revision"]} | {ci_str} |')
        else:
            md.append(f'| `{eid}` | {entry["role"]} | 0 | 未运行 | — | — |')

    md += [
        '',
        '## 3. 冻结方案与锁定测试集结果',
        '',
        f'- **冻结方案**：`{", ".join((state.get("frozen") or {}).get("entries", [])) or "尚未冻结"}`',
        f'- **测试集累计查看次数**：`{state.get("test_looks", 0)}`',
        '',
    ]
    if state.get('tests'):
        md += [f'| 测试 ID | 条目 | 路线 | 查看次序 | 测试集 {pm}（均值 ± SD） | 状态 |', '|---|---|---|---|---|---|']
        for t in state['tests']:
            s = t.get('summary')
            val_s = f'{s["mean"]:.4g} ± {s["sd"]:.4g}' if s else '—'
            eff = _effective_test_status(t)
            if eff in ('completed', 'passed') and s:
                st_s = '完成（仅报告）'
            elif eff == 'in_flight':
                st_s = f'执行中/待和解 (in_flight, pid={t.get("pid")})'
            elif eff == 'reconciled_consumed':
                st_s = f'已和解消费 (reconciled_consumed): {t.get("error")}'
            elif eff == 'reconciled_aborted':
                st_s = f'已和解中止 (reconciled_aborted): {t.get("error")}'
            else:
                st_s = f'失败: {t.get("error")}'
            md.append(f'| `{t["test_id"]}` | `{t["entry"]}` | v{t["route_revision"]} | #{t["look_number"]} | {val_s} | {st_s} |')
    else:
        md.append('尚无锁定测试记录（探索阶段严禁触碰测试集）。')

    md += [
        '',
        '## 4. 全部运行明细（含筛选与失败尝试）',
        '',
        f'| Run ID | 条目 | 阶段 | 路线 | Seed | 状态 | 耗时 (s) | {pm} | 备注/错误 |',
        '|---|---|---|---|---:|---|---:|---|---|',
    ]
    for r in all_runs:
        pv = f'{r["primary_value"]:.4g}' if r.get('primary_value') is not None else '—'
        note = r.get('error') or r.get('notes') or ''
        md.append(
            f'| `{r["run_id"]}` | `{r["entry"]}` | {r["phase"]} | v{r["route_revision"]} | '
            f'{r["seed"]} | {r["status"]} | {r.get("elapsed_seconds", 0):.1f} | {pv} | {note} |'
        )

    atomic_text(root / 'report.md', '\n'.join(md) + '\n')
    return {
        'report_json': str(root / 'report.json'),
        'report_md': str(root / 'report.md'),
        'status': state['status'],
    }


def finalize_study(root: Path, plan_file: Path | None = None, mark_rework: bool = True) -> dict:
    root = safe_path(root)
    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        require(state.get('frozen') is not None, '请先执行 freeze 冻结最终路线后再定稿收口')
        in_flight = [t for t in state.get('tests', []) if _effective_test_status(t) == 'in_flight']
        require(not in_flight, f'存在未完成或待和解的 in_flight 锁定测试 ({[t.get("test_id") for t in in_flight]})，不能定稿收口')
        proj_root = find_project_root(root, state.get('project_root'))
        plan_res = None
        if plan_file is not None:
            plan_res = archive_and_update_plan(root, proj_root, plan_file, state['route_revision'])
        state['status'] = 'finalized'
        state['finalized_at'] = timestamp()
        save_state(root, state, 'study_finalized')
        sync_res = sync_project_index(
            root, proj_root, state, cfg,
            f'实验定稿收口（最终路线 v{state["route_revision"]}，条目：{", ".join(state["frozen"]["entries"])}）',
            mark_rework=mark_rework,
        )
    rep = export_report(root)
    return {'status': 'finalized', 'plan_sync': plan_res, 'project_sync': sync_res, 'report': rep}
