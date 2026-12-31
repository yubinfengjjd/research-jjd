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
from .process import OwnedProcess, check_process_liveness, get_process_create_token
from . import medai_gates, stats

_IGNORED_CODE_DIRS = frozenset({
    '.git', '__pycache__', '.pytest_cache', '.mypy_cache',
    '.ruff_cache', '.ipynb_checkpoints',
})
_IGNORED_CODE_SUFFIXES = frozenset({'.pyc', '.pyo'})
_SCRIPT_SUFFIXES = frozenset({'.py', '.sh', '.ps1', '.bat', '.cmd', '.r', '.js', '.ts'})
_REMOTE_TERMINAL_STATES = frozenset({'completed', 'failed', 'cancelled', 'terminated', 'timed_out', 'aborted'})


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


def _norm_realpath(p: Path) -> str:
    res = p.resolve()
    return str(res).replace('\\', '/').lower() if os.name == 'nt' else str(res)


def _is_link(p: Path) -> bool:
    if p.is_symlink():
        return True
    is_junc = getattr(p, 'is_junction', None)
    if callable(is_junc):
        try:
            return bool(is_junc())
        except OSError:
            return False
    return False


def _require_not_finalized(state: dict, action: str) -> None:
    require(
        state.get('status') != 'finalized' and not state.get('finalized_at'),
        f'当前课题已定稿（status=finalized），禁止执行 {action}',
    )


def _is_legacy_frozen(frozen: dict | None) -> bool:
    if not isinstance(frozen, dict):
        return False
    snap = frozen.get('snapshot')
    return (
        not frozen.get('freeze_id')
        or not isinstance(snap, dict)
        or not snap.get('snapshot_digest')
    )


def _check_record_liveness(rec: dict) -> dict:
    """Verify liveness of an in_flight record (controller PID + optional child PID) with anti-PID-reuse."""
    host = rec.get('host')
    ctrl_res = check_process_liveness(rec.get('pid'), host, rec.get('proc_create_token'))
    if ctrl_res['state'] == 'alive':
        return {'state': 'alive', 'reason': ctrl_res['reason'], 'which': 'controller', 'controller': ctrl_res, 'child': None}
    if ctrl_res['state'] != 'dead':
        return {'state': 'unknown', 'reason': ctrl_res['reason'], 'which': 'controller', 'controller': ctrl_res, 'child': None}

    child_pid = rec.get('child_pid')
    if child_pid is not None and child_pid != rec.get('pid'):
        child_res = check_process_liveness(child_pid, host, rec.get('child_proc_create_token'))
        if child_res['state'] == 'alive':
            return {'state': 'alive', 'reason': child_res['reason'], 'which': 'child', 'controller': ctrl_res, 'child': child_res}
        if child_res['state'] != 'dead':
            return {'state': 'unknown', 'reason': child_res['reason'], 'which': 'child', 'controller': ctrl_res, 'child': child_res}
        return {'state': 'dead', 'reason': child_res['reason'], 'which': 'both', 'controller': ctrl_res, 'child': child_res}

    return {'state': 'dead', 'reason': ctrl_res['reason'], 'which': 'controller', 'controller': ctrl_res, 'child': None}


def _parse_and_validate_split_audit(data: dict, cfg: dict) -> tuple[dict, str, str, dict]:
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
    full_hash = digest_json(canonical_ids)
    train_val_hash = digest_json({'train': canonical_ids['train'], 'val': canonical_ids['val']})
    return summary, full_hash, train_val_hash, canonical_ids


def _is_ignored_relpath(rel_posix: str) -> bool:
    parts = [p for p in rel_posix.strip('/').split('/') if p]
    if any(p in _IGNORED_CODE_DIRS for p in parts):
        return True
    if parts and Path(parts[-1]).suffix.lower() in _IGNORED_CODE_SUFFIXES:
        return True
    return False


def _hash_tree_entries(base_dir: Path, *, ignored_dirs: frozenset[str] = _IGNORED_CODE_DIRS,
                       ignored_suffixes: frozenset[str] = _IGNORED_CODE_SUFFIXES,
                       exclude_resolved: set[str] | None = None,
                       label: str = 'tree') -> list:
    """Recursively hash every file and symlink (with resolved target bytes & cycle detection)."""
    base_res = safe_path(base_dir)
    require(base_res.is_dir(), f'{label} 目录不存在: {base_res}')
    excludes = exclude_resolved or set()
    entries: list = []

    def _walk(cur_dir: Path, rel_prefix: str, ancestors: set[str]) -> None:
        try:
            children = sorted(cur_dir.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            raise GateError(f'{label} 无法读取目录 {cur_dir}: {exc}') from exc

        for child in children:
            name = child.name
            is_lnk = _is_link(child)
            rel = f'{rel_prefix}/{name}' if rel_prefix else name

            if is_lnk:
                try:
                    raw_target = os.readlink(child)
                except OSError as exc:
                    raise GateError(f'{label} 无法读取符号链接 {rel}: {exc}') from exc
                require(child.exists(), f'{label} 存在损坏/悬空符号链接（fail-closed）: {rel} -> {raw_target}')
                target_res = safe_path(child)
                target_key = _norm_realpath(target_res)
                if target_res.is_dir():
                    require(target_key not in ancestors,
                            f'{label} 检测到符号链接循环（fail-closed）: {rel} -> {raw_target}')
                    if target_key in excludes:
                        continue
                    entries.append([rel, 'dir_symlink', raw_target])
                    _walk(target_res, rel, ancestors | {target_key})
                elif target_res.is_file():
                    entries.append([rel, 'file_symlink', raw_target, sha256_file(target_res)])
                else:
                    raise GateError(f'{label} 包含不可校验的符号链接目标（fail-closed）: {rel} -> {raw_target}')
                continue

            if child.is_dir():
                if name in ignored_dirs:
                    continue
                child_res = safe_path(child)
                child_key = _norm_realpath(child_res)
                if child_key in excludes:
                    continue
                if child_key in ancestors:
                    raise GateError(f'{label} 检测到目录循环（fail-closed）: {rel}')
                _walk(child_res, rel, ancestors | {child_key})
            elif child.is_file():
                if Path(name).suffix.lower() in ignored_suffixes:
                    continue
                entries.append([rel, 'file', sha256_file(child)])

    _walk(base_res, '', {_norm_realpath(base_res)})
    entries.sort(key=lambda item: item[0])
    return entries


def _check_relative_not_escaping(raw_ref: str, base_dir: Path, allowed_roots: list[Path], label: str) -> Path:
    """Resolve a path reference and reject relative '..' escapes outside allowed_roots."""
    p_raw = Path(raw_ref)
    if p_raw.is_absolute():
        cand = p_raw
    else:
        # Lexical normalization without following symlinks first to catch '..' escapes cleanly.
        cand = Path(os.path.normpath(str(base_dir / p_raw)))
        allowed_norms = [Path(os.path.normpath(str(r.resolve()))) for r in allowed_roots]
        inside_any = False
        for ar in allowed_norms:
            try:
                if cand == ar or cand.is_relative_to(ar):
                    inside_any = True
                    break
            except ValueError:
                continue
        require(inside_any, f'{label} 存在越界相对路径逃逸（fail-closed）: {raw_ref}')
    return cand


def _hash_single_path_item(cand: Path, label: str, *, exclude_resolved: set[str] | None = None) -> dict:
    is_lnk = _is_link(cand)
    raw_target = None
    if is_lnk:
        raw_target = os.readlink(cand)
        require(cand.exists(), f'{label} 存在损坏/悬空符号链接（fail-closed）: {cand} -> {raw_target}')
    require(cand.exists(), f'{label} 路径不存在（fail-closed）: {cand}')
    resolved = safe_path(cand)
    if resolved.is_dir():
        tree = _hash_tree_entries(resolved, exclude_resolved=exclude_resolved, label=label)
        return {
            'kind': 'dir_symlink' if is_lnk else 'dir',
            'path': str(resolved),
            'link_target': raw_target,
            'tree_sha256': digest_json(tree),
            'file_count': len(tree),
        }
    if resolved.is_file():
        return {
            'kind': 'file_symlink' if is_lnk else 'file',
            'path': str(resolved),
            'link_target': raw_target,
            'sha256': sha256_file(resolved),
        }
    raise GateError(f'{label} 路径既非文件也非目录（fail-closed）: {cand}')


def _collect_command_script_targets(cfg: dict, code_dir: Path, proj_root: Path | None,
                                    study_root: Path | None) -> list[tuple[str, Path]]:
    """Inspect configured audit/run/test command tokens for script files outside code_dir or '..' escapes."""
    allowed_roots = [code_dir]
    if proj_root is not None:
        allowed_roots.append(proj_root)

    commands: list[tuple[str, list[str]]] = [
        ('split_audit.command', list((cfg.get('split_audit') or {}).get('command') or [])),
    ]
    if (cfg.get('test') or {}).get('command'):
        commands.append(('test.command', list(cfg['test']['command'])))
    for entry in cfg.get('entries', []):
        eid = entry.get('id', '?')
        commands.append((f'entry[{eid}].command', list(entry.get('command') or [])))
        if entry.get('screening_command'):
            commands.append((f'entry[{eid}].screening_command', list(entry['screening_command'])))

    py_str = str(safe_path(cfg['environment']['python']))
    found: dict[str, tuple[str, Path]] = {}
    code_res = code_dir.resolve()
    proj_res = proj_root.resolve() if proj_root is not None else None
    study_res = study_root.resolve() if study_root is not None else None

    for label, cmd in commands:
        prev_was_flag = False
        found_script_pos = False
        for idx, tok in enumerate(cmd):
            if not isinstance(tok, str) or not tok:
                prev_was_flag = False
                continue
            if tok.startswith('-'):
                prev_was_flag = (tok not in ('-B', '-u', '-I', '-E', '-s', '-S'))
                continue
            if '{' in tok or tok == py_str:
                prev_was_flag = False
                continue
            p_tok = Path(tok)
            looks_like_script = p_tok.suffix.lower() in _SCRIPT_SUFFIXES
            is_positional_script = (not prev_was_flag) and (not found_script_pos) and (
                idx == 0 or (idx >= 1 and cmd[0] in ('{python}', py_str))
            )
            prev_was_flag = False
            if not looks_like_script and not is_positional_script:
                continue
            if is_positional_script:
                found_script_pos = True

            if not p_tok.is_absolute() and ('..' in p_tok.parts):
                cand = _check_relative_not_escaping(tok, code_dir, allowed_roots, label)
            elif p_tok.is_absolute():
                cand = p_tok
            else:
                cand = Path(os.path.normpath(str(code_dir / p_tok)))

            if _is_link(cand) and not cand.exists():
                raise GateError(f'{label} 引用了损坏/悬空符号链接（fail-closed）: {tok}')
            if not cand.exists():
                continue
            res = safe_path(cand)
            if res == code_res or res.is_relative_to(code_res):
                continue
            if study_res is not None and (res == study_res or res.is_relative_to(study_res)):
                continue
            # If script lives in a subdirectory inside project_root (e.g. project/scripts/foo.py),
            # hash its parent module directory; otherwise hash the script file itself.
            if res.is_file() and proj_res is not None and res.is_relative_to(proj_res) and res.parent != proj_res:
                target_path = res.parent
            else:
                target_path = cand if _is_link(cand) else res
            key = _norm_realpath(target_path)
            if key not in found:
                found[key] = (f'{label}:{tok}', target_path)
    return [found[k] for k in sorted(found)]


def _compute_code_identity(code_dir: Path, cfg: dict | None = None, state: dict | None = None,
                           study_root: Path | None = None) -> dict:
    code_dir = safe_path(code_dir)
    require(code_dir.is_dir(), f'code_dir 目录不存在: {code_dir}')
    study_resolved = safe_path(study_root) if study_root is not None else None
    exclude_resolved: set[str] = set()
    if study_resolved is not None:
        exclude_resolved.add(_norm_realpath(study_resolved))

    entries = _hash_tree_entries(code_dir, exclude_resolved=exclude_resolved, label='code_dir')
    tree_sha256 = digest_json(entries)

    # Hash project-level code/scripts/src trees, configured script module trees, and declared input/artifact paths.
    extra_items: list[dict] = []
    seen_extra: set[str] = {_norm_realpath(code_dir)}
    proj_root: Path | None = None
    if state and state.get('project_root'):
        pr = safe_path(state['project_root'])
        if pr.is_dir():
            proj_root = pr
    elif cfg and cfg.get('project_root'):
        pr = safe_path(cfg['project_root'])
        if pr.is_dir():
            proj_root = pr

    if proj_root is not None:
        for sub_name in ('code', 'scripts', 'src'):
            sub_dir = proj_root / sub_name
            if not sub_dir.exists() and not _is_link(sub_dir):
                continue
            if _is_link(sub_dir) and not sub_dir.exists():
                raise GateError(f'项目目录 {sub_name} 为损坏符号链接（fail-closed）: {sub_dir}')
            sub_res = safe_path(sub_dir)
            sub_key = _norm_realpath(sub_res)
            if sub_res.is_dir() and sub_key not in seen_extra and sub_key not in exclude_resolved:
                # Skip if already nested inside code_dir.
                if sub_res.is_relative_to(code_dir):
                    continue
                seen_extra.add(sub_key)
                extra_items.append({
                    'label': f'project/{sub_name}',
                    **_hash_single_path_item(sub_dir, f'project/{sub_name}', exclude_resolved=exclude_resolved),
                })

    if cfg is not None:
        for lbl, tpath in _collect_command_script_targets(cfg, code_dir, proj_root, study_resolved):
            tkey = _norm_realpath(safe_path(tpath))
            if tkey not in seen_extra:
                seen_extra.add(tkey)
                extra_items.append({
                    'label': lbl,
                    **_hash_single_path_item(tpath, lbl, exclude_resolved=exclude_resolved),
                })

        allowed_decl_roots = [code_dir]
        if proj_root is not None:
            allowed_decl_roots.append(proj_root)
        if study_resolved is not None:
            allowed_decl_roots.append(study_resolved)
        for dp in (cfg.get('data') or {}).get('paths', []):
            try:
                allowed_decl_roots.append(safe_path(dp))
            except (OSError, GateError):
                pass

        declared_specs: list[tuple[str, str]] = []
        for field in ('input_paths', 'artifact_paths'):
            for raw in cfg.get(field) or []:
                declared_specs.append((f'config.{field}', str(raw)))
        for entry in cfg.get('entries', []):
            eid = entry.get('id', '?')
            for field in ('input_paths', 'artifact_paths'):
                for raw in entry.get(field) or []:
                    declared_specs.append((f'entry[{eid}].{field}', str(raw)))
        for lbl, raw in declared_specs:
            cand = _check_relative_not_escaping(raw, code_dir, allowed_decl_roots, lbl)
            item = _hash_single_path_item(cand, lbl, exclude_resolved=exclude_resolved)
            extra_items.append({'label': lbl, 'raw': raw, **item})

    extra_items.sort(key=lambda d: (d.get('label', ''), d.get('path', '')))
    extra_trees_sha256 = digest_json(extra_items)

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
        'extra_trees_sha256': extra_trees_sha256,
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
        'extra_trees_sha256': extra_trees_sha256,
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
            if _is_link(cand) and not cand.exists():
                raise GateError(f'split_reference 为损坏符号链接（fail-closed）: {cand}')
            if cand.is_file():
                return cand
        except GateError:
            raise
        except OSError:
            continue
    return None


def _external_temp_candidates(root: Path, cfg: dict, state: dict) -> list[Path]:
    """Return existing system temp dirs strictly outside study/code/project roots without probing disk."""
    forbidden: list[Path] = [safe_path(root), safe_path(cfg['code_dir'])]
    for raw in (state.get('project_root'), cfg.get('project_root')):
        if raw:
            try:
                forbidden.append(safe_path(raw))
            except (OSError, GateError):
                pass
    try:
        discovered_proj = find_project_root(root, state.get('project_root') or cfg.get('project_root'))
        if discovered_proj is not None:
            forbidden.append(safe_path(discovered_proj))
    except (OSError, GateError):
        pass

    raw_candidates: list[Path] = []
    for key in ('TMPDIR', 'TEMP', 'TMP'):
        val = os.environ.get(key)
        if val and val.strip():
            raw_candidates.append(Path(val.strip()))
    if os.name == 'nt':
        local_app = os.environ.get('LOCALAPPDATA')
        if local_app and local_app.strip():
            raw_candidates.append(Path(local_app.strip()) / 'Temp')
        user_prof = os.environ.get('USERPROFILE')
        if user_prof and user_prof.strip():
            raw_candidates.append(Path(user_prof.strip()) / 'AppData' / 'Local' / 'Temp')
        sys_root = os.environ.get('SYSTEMROOT') or os.environ.get('WINDIR') or r'C:\Windows'
        raw_candidates.append(Path(sys_root) / 'Temp')
        raw_candidates.extend((Path(r'C:\TEMP'), Path(r'C:\TMP')))
    else:
        raw_candidates.extend((Path('/tmp'), Path('/var/tmp'), Path('/usr/tmp')))

    external: list[Path] = []
    seen: set[str] = set()
    for cand in raw_candidates:
        try:
            res = safe_path(cand)
        except (OSError, GateError):
            continue
        if any(res == f or res.is_relative_to(f) for f in forbidden):
            continue
        key = _norm_realpath(res)
        if key in seen:
            continue
        seen.add(key)
        if res.is_dir():
            external.append(res)
    return external


def _create_external_temp_dir(root: Path, cfg: dict, state: dict) -> tempfile.TemporaryDirectory:
    """Create a TemporaryDirectory strictly outside study/code/project roots without calling gettempdir()."""
    for ext_dir in _external_temp_candidates(root, cfg, state):
        try:
            return tempfile.TemporaryDirectory(prefix='medexp-split-verify-', dir=str(ext_dir))
        except OSError:
            continue
    raise GateError('无法定位课题目录之外的可写系统临时目录，拒绝执行只读实时划分校验')


def _compute_split_identity(root: Path, cfg: dict, state: dict, *, run_live_audit: bool = True) -> dict:
    audit_rec = state.get('audit')
    require(isinstance(audit_rec, dict) and audit_rec.get('passed') and audit_rec.get('path'),
            '划分审计尚未通过，无法计算 split_hash 身份快照')
    recorded_hash = audit_rec.get('split_hash')
    require(isinstance(recorded_hash, str) and recorded_hash, '状态中缺少已锁定的 split_hash')

    audit_path = safe_path(audit_rec['path'])
    require(audit_path.is_file(), f'split_hash 校验失败：划分审计证据文件缺失 ({audit_path})')
    audit_data = read_json(audit_path)
    _, audit_file_split_hash, train_val_split_sha256, _ = _parse_and_validate_split_audit(audit_data, cfg)
    audit_file_sha256 = sha256_file(audit_path)
    require(
        audit_file_split_hash == recorded_hash,
        f'split_hash 漂移/篡改：审计文件 {audit_path} 的重算 split_hash ({audit_file_split_hash[:12]}) '
        f'与已锁定值 ({recorded_hash[:12]}) 不一致',
    )

    split_ref_cand = _resolve_split_reference_path(cfg, state)
    split_ref_path = safe_path(split_ref_cand) if split_ref_cand is not None else None
    split_ref_sha256 = None
    if split_ref_cand is not None and split_ref_path is not None:
        ref_item = _hash_single_path_item(split_ref_cand, 'data.split_reference')
        split_ref_sha256 = digest_json(ref_item)
        # If split_reference itself is a split JSON file, validate its live split_hash in-memory (zero writes).
        if split_ref_path.suffix.lower() == '.json':
            try:
                ref_doc = read_json(split_ref_path)
            except Exception:
                ref_doc = None
            if isinstance(ref_doc, dict) and isinstance(ref_doc.get('splits'), dict) and 'group_unit' in ref_doc:
                _, ref_live_hash, _, _ = _parse_and_validate_split_audit(ref_doc, cfg)
                require(
                    ref_live_hash == recorded_hash,
                    f'split_hash 漂移/篡改：split_reference 文件 {split_ref_path} 的 split_hash ({ref_live_hash[:12]}) '
                    f'与审计锁定值 ({recorded_hash[:12]}) 不一致',
                )

    if run_live_audit:
        # Re-run split_audit.command freshly into an external temp directory to detect live split/artifact drift.
        py = str(safe_path(cfg['environment']['python']))
        with _create_external_temp_dir(root, cfg, state) as tmp_dir:
            tmp_out = Path(tmp_dir) / 'split-audit-live.json'
            tmp_log = Path(tmp_dir) / 'split-audit-live.log'
            argv = _expand_argv(cfg['split_audit']['command'], {'{python}': py, '{output}': str(tmp_out)})
            env = _build_env(cfg, {
                'ME_PHASE': 'audit_verify',
                'ME_STUDY_ROOT': str(root),
                'PYTHONDONTWRITEBYTECODE': '1',
                'TMP': str(tmp_dir),
                'TEMP': str(tmp_dir),
                'TMPDIR': str(tmp_dir),
            })
            proc = OwnedProcess(argv, str(safe_path(cfg['code_dir'])), env, str(tmp_log))
            try:
                code = proc.wait(timeout=float(cfg['split_audit'].get('timeout_seconds', 120)))
            except subprocess.TimeoutExpired:
                proc.terminate()
                raise GateError('实时校验 split_hash 时划分审计脚本超时')
            finally:
                proc.close()
            if code != 0:
                detail = ''
                try:
                    detail = tmp_log.read_text(encoding='utf-8', errors='replace').strip()[-500:]
                except OSError:
                    pass
                msg = f'实时校验 split_hash 失败：划分审计脚本退出码 {code}'
                if detail:
                    msg = f'{msg}：{detail}'
                raise GateError(msg)
            require(tmp_out.is_file(), '实时校验 split_hash 失败：划分审计脚本未生成输出 JSON')
            live_data = read_json(tmp_out)
            _, live_split_hash, live_tv_sha, _ = _parse_and_validate_split_audit(live_data, cfg)
            require(
                live_split_hash == recorded_hash,
                f'split_hash 漂移/篡改：磁盘实时划分 split_hash ({live_split_hash[:12]}) '
                f'与审计锁定值 ({recorded_hash[:12]}) 不一致',
            )
            train_val_split_sha256 = live_tv_sha
    else:
        live_split_hash = audit_file_split_hash

    payload = {
        'split_hash': live_split_hash,
        'train_val_split_sha256': train_val_split_sha256,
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


def _hash_single_run_dir(root: Path, rid: str) -> dict:
    rdir = root / 'runs' / rid
    require(rdir.is_dir(), f'运行目录缺失（fail-closed）: {rdir}')
    rec_path = rdir / 'record.json'
    require(rec_path.is_file(), f'运行记录 record.json 缺失（fail-closed）: {rec_path}')
    rrec = read_json(rec_path)

    # Recursively hash EVERY file and symlink at EVERY nesting depth under runs/<rid>/**.
    tree_entries = _hash_tree_entries(
        rdir,
        ignored_dirs=_IGNORED_CODE_DIRS,
        ignored_suffixes=_IGNORED_CODE_SUFFIXES,
        exclude_resolved=set(),
        label=f'runs/{rid}',
    )

    # Also validate declared artifacts in record.json against relative '..' escapes & broken symlinks.
    artifacts_digests = []
    for art in rrec.get('artifacts') or []:
        art_str = str(art)
        cand = _check_relative_not_escaping(art_str, rdir, [rdir], f'runs/{rid}.artifacts')
        art_item = _hash_single_path_item(cand, f'runs/{rid}.artifact:{art_str}')
        artifacts_digests.append([art_str, art_item])

    return {
        'run_id': rid,
        'record_sha256': digest_json(rrec),
        'tree_sha256': digest_json(tree_entries),
        'file_count': len(tree_entries),
        'artifacts': artifacts_digests,
    }


def _collect_active_route_run_ids(root: Path, route_revision: int) -> list[str]:
    run_ids: set[str] = set()
    runs_dir = root / 'runs'
    if runs_dir.is_dir():
        for rec_path in sorted(runs_dir.glob('*/record.json')):
            try:
                rec = read_json(rec_path)
            except Exception as exc:
                raise GateError(f'无法解析运行记录 {rec_path}: {exc}') from exc
            if rec.get('route_revision') == route_revision and rec.get('run_id'):
                run_ids.add(str(rec['run_id']))
    return sorted(run_ids)


def _compute_runs_spec_digest(root: Path, cfg: dict, entry_ids: list[str],
                              run_ids_by_entry: dict[str, list[str]],
                              extra_route_run_ids: list[str] | None = None) -> str:
    entry_map = {e['id']: e for e in cfg.get('entries', [])}
    items = []
    hashed_cache: dict[str, dict] = {}

    def _get_run_hash(rid: str) -> dict:
        if rid not in hashed_cache:
            hashed_cache[rid] = _hash_single_run_dir(root, rid)
        return hashed_cache[rid]

    for eid in entry_ids:
        rids = list(run_ids_by_entry.get(eid) or [])
        items.append({
            'entry_id': eid,
            'entry_config': entry_map.get(eid),
            'runs': [_get_run_hash(rid) for rid in rids],
        })

    extra_runs = []
    for rid in sorted(set(extra_route_run_ids or [])):
        if rid not in hashed_cache:
            extra_runs.append(_get_run_hash(rid))

    return digest_json({'entries': items, 'route_runs': extra_runs})


def _compute_execution_snapshot(root: Path, cfg: dict, state: dict,
                                frozen_entries: list[str] | None = None,
                                frozen_runs: dict[str, list[str]] | None = None,
                                *, run_live_audit: bool = True) -> dict:
    validate_config(cfg)
    config_sha256 = digest_json(cfg)
    route_revision = int(state['route_revision'])
    route_id = f'v{route_revision}'
    code_identity = _compute_code_identity(safe_path(cfg['code_dir']), cfg=cfg, state=state, study_root=root)
    split_identity = _compute_split_identity(root, cfg, state, run_live_audit=run_live_audit)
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
    val_run_ids = sorted({rid for rids in valid_runs.values() for rid in rids})
    route_run_ids = _collect_active_route_run_ids(root, route_revision)
    valid_entries_sha256 = _compute_runs_spec_digest(
        root, cfg, valid_ids, valid_runs, extra_route_run_ids=route_run_ids,
    )

    frozen_entries_spec_sha256 = None
    if frozen_entries is not None and frozen_runs is not None:
        frozen_entries_spec_sha256 = _compute_runs_spec_digest(
            root, cfg, list(frozen_entries),
            {eid: list(frozen_runs.get(eid) or []) for eid in frozen_entries},
        )

    core = {
        'route_id': route_id,
        'route_revision': route_revision,
        'test_policy': cfg['test']['policy'],
        'code_identity_digest': code_identity['digest'],
        'config_sha256': config_sha256,
        'split_hash': split_identity['split_hash'],
        'train_val_split_sha256': split_identity['train_val_split_sha256'],
        'split_identity_digest': split_identity['digest'],
        'entries_spec_sha256': entries_spec_sha256,
        'val_run_ids': val_run_ids,
        'valid_entries_sha256': valid_entries_sha256,
        'frozen_entries_spec_sha256': frozen_entries_spec_sha256,
    }
    return {
        'captured_at': timestamp(),
        'route_id': route_id,
        'route_revision': route_revision,
        'test_policy': cfg['test']['policy'],
        'code_identity': code_identity,
        'code_sha256': code_identity['digest'],
        'config_sha256': config_sha256,
        'split_hash': split_identity['split_hash'],
        'train_val_split_sha256': split_identity['train_val_split_sha256'],
        'split_identity': split_identity,
        'entries_spec_sha256': entries_spec_sha256,
        'val_run_ids': val_run_ids,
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
        for field in ('is_git_repo', 'git_head', 'git_dirty', 'git_status_sha256',
                      'git_diff_sha256', 'tree_sha256', 'extra_trees_sha256'):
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


def _inspect_test_evidence(test_dir: Path | None, expected_paths: list[str] | None = None) -> dict:
    """Detect all post-spawn evidence in test_dir (outputs, subdirs, non-empty logs, remote handles)."""
    dir_exists = bool(test_dir is not None and test_dir.is_dir())
    landed_outputs: set[str] = set()
    child_subdirs: set[str] = set()
    nonempty_logs: set[str] = set()
    any_child_files: set[str] = set()
    remote_exec_files: set[str] = set()

    if dir_exists and test_dir is not None:
        td_res = test_dir.resolve()
        summary_path = (td_res / 'summary.json').resolve()
        for dirpath, dirnames, filenames in os.walk(td_res):
            cur = Path(dirpath)
            for d in dirnames:
                child_subdirs.add(str((cur / d).resolve()))
            for fname in filenames:
                fpath = (cur / fname).resolve()
                if fpath == summary_path:
                    continue
                any_child_files.add(str(fpath))
                if fname == 'remote_execution.json' or (fname.startswith('remote_execution_') and fname.endswith('.json')):
                    remote_exec_files.add(str(fpath))
                    landed_outputs.add(str(fpath))
                elif fname == 'test.log':
                    try:
                        if fpath.stat().st_size > 0:
                            nonempty_logs.add(str(fpath))
                    except OSError:
                        nonempty_logs.add(str(fpath))
                else:
                    landed_outputs.add(str(fpath))

    for p_str in expected_paths or []:
        if not p_str:
            continue
        try:
            p = Path(p_str)
            if p.is_file():
                rp = str(p.resolve())
                landed_outputs.add(rp)
                any_child_files.add(rp)
        except OSError:
            continue

    has_post_spawn_evidence = bool(
        landed_outputs or child_subdirs or nonempty_logs or any_child_files or remote_exec_files
    )
    return {
        'test_dir_exists': dir_exists,
        'landed_outputs': sorted(landed_outputs),
        'child_subdirs': sorted(child_subdirs),
        'nonempty_logs': sorted(nonempty_logs),
        'any_child_files': sorted(any_child_files),
        'remote_execution_files': sorted(remote_exec_files),
        'has_post_spawn_evidence': has_post_spawn_evidence,
    }


def _read_remote_handles(remote_exec_files: list[str]) -> list[dict]:
    handles = []
    for path_str in remote_exec_files:
        p = Path(path_str)
        try:
            doc = read_json(p)
        except Exception as exc:
            raise GateError(f'无法解析远端执行句柄 {p}（fail-closed）: {exc}') from exc
        require(isinstance(doc, dict), f'远端执行句柄必须为 JSON 对象: {p}')
        seed_val = doc.get('seed')
        if seed_val is None and p.name.startswith('remote_execution_') and p.name.endswith('.json'):
            suffix_seed = p.name[len('remote_execution_'):-len('.json')]
            seed_val = int(suffix_seed) if suffix_seed.lstrip('-').isdigit() else suffix_seed
        seed_key = str(seed_val) if seed_val is not None else 'default'
        handles.append({
            'path': str(p),
            'provider': doc.get('provider'),
            'remote_run_id': doc.get('remote_run_id'),
            'run_id': doc.get('run_id'),
            'seed': seed_val,
            'seed_key': seed_key,
            'state': str(doc.get('state') or 'unknown').strip().lower(),
            'raw': doc,
        })
    return handles


def _remote_runs_by_seed(handles: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for h in handles:
        out[h['seed_key']] = {
            'provider': h.get('provider'),
            'remote_run_id': h.get('remote_run_id'),
            'run_id': h.get('run_id'),
            'seed': h.get('seed'),
            'state': h.get('state'),
            'path': h.get('path'),
        }
    return out


def _should_sync_parent(cfg: dict, state: dict, no_project_sync: bool = False) -> bool:
    return (not no_project_sync) and bool(cfg.get('sync_parent_project', True)) and bool(state.get('sync_parent_project', True))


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
        'subgroups': medai_gates.summarize_subgroup_runs(ordered, pm, higher),
        'primary_metric': pm,
        'updated_at': timestamp(),
    }


# ---------------------------------------------------------------------------
# 1. init
# ---------------------------------------------------------------------------

def init(root: Path, config_path: Path, authorization: str | None = None,
         *, no_project_sync: bool = False) -> dict:
    root = safe_path(root)
    require(not root.exists(), f'实验输出目录已存在，请使用全新目录: {root}')
    cfg = validate_config(read_json(config_path))
    for data_p in cfg['data']['paths']:
        require(not root.is_relative_to(safe_path(data_p)), '实验输出目录不能位于原始数据目录内')

    env_info = _check_environment(cfg)
    proj_root = find_project_root(root, cfg.get('project_root'))
    sync_parent = (not no_project_sync) and bool(cfg.get('sync_parent_project', True))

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
        'sync_parent_project': sync_parent,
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
    sync_project_index(root, proj_root, state, cfg, '初始化实验课题（v1），待执行划分防泄漏审计',
                       sync_parent_project=sync_parent)
    return state


# ---------------------------------------------------------------------------
# 2. audit
# ---------------------------------------------------------------------------

def audit(root: Path, *, no_project_sync: bool = False) -> dict:
    root = safe_path(root)
    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        _require_not_finalized(state, 'audit')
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
        summary, split_hash, train_val_split_sha256, _ = _parse_and_validate_split_audit(data, cfg)

        audit_rec = {
            'passed': True,
            'time': timestamp(),
            'path': str(out_path),
            'group_unit': data['group_unit'],
            'split_hash': split_hash,
            'train_val_split_sha256': train_val_split_sha256,
            'summary': summary,
        }
        state['audit'] = audit_rec
        state['status'] = 'exploring'
        save_state(root, state, 'split_audit_passed')
        proj_root = find_project_root(root, state.get('project_root'))
        sync_project_index(root, proj_root, state, cfg, '划分防泄漏审计通过，已锁定 split_hash，进入探索实验',
                           sync_parent_project=_should_sync_parent(cfg, state, no_project_sync))
        return audit_rec


# ---------------------------------------------------------------------------
# 3. run
# ---------------------------------------------------------------------------

def run_entry(root: Path, entry_id: str, seed: int, phase: str = 'formal',
              command_json: Path | None = None, *, no_project_sync: bool = False) -> dict:
    root = safe_path(root)
    require(phase in ('screening', 'formal'), 'phase 必须为 screening 或 formal')
    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        _require_not_finalized(state, 'run')
        require(state.get('audit') and state['audit'].get('passed'), '请先运行 audit 通过划分防泄漏检查，再开始训练')
        require(state.get('frozen') is None,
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
            'ME_ENTRY_ID': entry_id,
            'ME_PHASE': phase,
            'ME_SEED': str(seed),
            'ME_OUTPUT_DIR': str(run_dir),
            'ME_STUDY_ROOT': str(root),
            'ME_DEVICE': cfg['environment']['device'],
            'ME_SPLIT_HASH': state['audit']['split_hash'],
            'ME_TRAIN_VAL_SPLIT_SHA256': state['audit'].get('train_val_split_sha256') or '',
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
    timed_out = False
    proc = OwnedProcess(argv, str(safe_path(cfg['code_dir'])), env, str(log_path))
    try:
        exit_code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.terminate()
        timed_out = True
        error_msg = f'训练超时（>{timeout:.1f}s），已终止进程树并保留日志'
    except Exception as exc:
        proc.terminate()
        error_msg = f'进程执行异常: {type(exc).__name__}: {exc}'
    finally:
        proc.close()
    elapsed = time.monotonic() - t0

    # Parse result.json cleanly; never hard-crash the study on a failed run!
    metrics = {}
    subgroup_metrics = {}
    primary_val = None
    artifacts = []
    notes = None
    cases_file = None
    remote_run_id = None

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
                subgroup_metrics = medai_gates.extract_subgroup_metrics(res, pm_name)
                if isinstance(res.get('artifacts'), list):
                    artifacts = [str(x) for x in res['artifacts']]
                if isinstance(res.get('notes'), str):
                    notes = res['notes']
                if isinstance(res.get('remote_run_id'), str) and res['remote_run_id'].strip():
                    remote_run_id = res['remote_run_id'].strip()
                # Optional cases.jsonl presence check (never mandatory for multi-class/global metrics)
                cpath = res.get('cases_path')
                cand_cases = inside(run_dir, cpath) if isinstance(cpath, str) and cpath else (run_dir / 'cases.jsonl')
                if cand_cases.is_file():
                    cases_file = str(cand_cases)
            except Exception as exc:
                error_msg = f'解析 result.json 失败: {exc}'

    status_val = 'completed' if error_msg is None else ('timed_out' if timed_out else 'failed')
    record.update(
        status=status_val,
        finished_at=timestamp(),
        elapsed_seconds=round(elapsed, 3),
        exit_code=exit_code,
        primary_value=primary_val,
        metrics=metrics,
        subgroup_metrics=subgroup_metrics,
        artifacts=artifacts,
        notes=notes,
        cases_file=cases_file,
        remote_run_id=remote_run_id,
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
        sync_project_index(root, proj_root, state, cfg, note,
                           sync_parent_project=_should_sync_parent(cfg, state, no_project_sync))
    return record


# ---------------------------------------------------------------------------
# 4. revise (Plan <-> Experiment co-evolution)
# ---------------------------------------------------------------------------

def _verified_completed_val_runs(root: Path, state: dict, ref_id: str) -> tuple[list[str], set[str]]:
    """Return (completed formal baseline run_ids, all completed validation run_ids) reconciled on disk."""
    completed_val: set[str] = set()
    runs_dir = root / 'runs'
    if runs_dir.is_dir():
        for rec_path in sorted(runs_dir.glob('*/record.json')):
            try:
                rec = read_json(rec_path)
            except Exception:
                continue
            if rec.get('status') == 'completed' and not rec.get('invalidated') and rec.get('run_id'):
                completed_val.add(str(rec['run_id']))

    baseline_rids: list[str] = []
    ref_info = (state.get('valid_entries') or {}).get(ref_id)
    for rid in list((ref_info or {}).get('run_ids') or []):
        rpath = runs_dir / rid / 'record.json'
        if not rpath.is_file():
            continue
        try:
            rrec = read_json(rpath)
        except Exception:
            continue
        if (
            rrec.get('entry') == ref_id
            and rrec.get('phase') == 'formal'
            and rrec.get('status') == 'completed'
            and not rrec.get('invalidated')
        ):
            baseline_rids.append(rid)
    return baseline_rids, completed_val


def revise_route(root: Path, summary: str, entries_json: Path | None = None,
                 reference: str | None = None, hypothesis: str | None = None,
                 plan_file: Path | None = None,
                 reusable_entries: list[str] | None = None,
                 invalidate_entries: list[str] | None = None,
                 *,
                 autopsy_file: Path | None = None,
                 change_bindings: list[dict] | None = None,
                 require_autopsy: bool = False,
                 require_revise_binding: bool = False,
                 no_project_sync: bool = False) -> dict:
    root = safe_path(root)
    require(isinstance(summary, str) and summary.strip(), '必须写明本次修订路线的诊断原因与变动摘要')
    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        _require_not_finalized(state, 'revise')
        require(state.get('frozen') is None,
                '当前方案已冻结或定稿，禁止自动修订路线')
        max_routes = int(cfg['budgets']['max_routes'])
        next_rev = int(state['route_revision']) + 1
        require(next_rev <= max_routes, f'已达到授权路线修订上限（{max_routes} 轮）；请向作者汇报当前结果')

        gates = medai_gates.validate_medai_gates_config(cfg)
        need_autopsy = bool(require_autopsy or gates['require_val_error_autopsy'])
        need_bindings = bool(require_revise_binding or gates['require_revise_binding'])

        # Validate ALL preconditions strictly in memory BEFORE writing ANY file (zero side effects on rejection).
        ref_id = cfg['reference']
        baseline_rids, completed_val_rids = _verified_completed_val_runs(root, state, ref_id)
        known_test_ids = {str(t['test_id']) for t in (state.get('tests') or []) if t.get('test_id')}

        study_autopsy = root / 'val_error_autopsy.md'
        autopsy_to_copy: tuple[Path, str] | None = None
        if need_autopsy:
            require(
                bool(baseline_rids),
                f'Step 1.5 基线失效解剖前置拦截：请先完成首轮基线 {ref_id} 的正式验证，'
                f'并仅基于验证集（零触碰锁定测试集）产出 {study_autopsy.name}，再调用 revise',
            )
        if autopsy_file is not None:
            src_autopsy = safe_path(autopsy_file)
            autopsy_res = medai_gates.validate_val_error_autopsy(
                src_autopsy,
                valid_run_ids=completed_val_rids,
                known_test_ids=known_test_ids,
                baseline_run_ids=baseline_rids if need_autopsy else None,
            )
            if src_autopsy != study_autopsy:
                autopsy_to_copy = (src_autopsy, src_autopsy.read_text(encoding='utf-8-sig'))
        elif study_autopsy.is_file():
            autopsy_res = medai_gates.validate_val_error_autopsy(
                study_autopsy,
                valid_run_ids=completed_val_rids,
                known_test_ids=known_test_ids,
                baseline_run_ids=baseline_rids if need_autopsy else None,
            )
        else:
            if need_autopsy:
                raise GateError(
                    f'Step 1.5 基线失效解剖缺失：调用 revise 前须先在探索目录产出仅基于验证集（零触碰锁定测试集）的 '
                    f'{study_autopsy.name}（或通过 --autopsy-file 传入）'
                )
            autopsy_res = {'path': str(study_autopsy), 'present': False, 'valid': None, 'sha256': None}

        normalized_bindings = medai_gates.validate_change_bindings(change_bindings, required=need_bindings)

        old_entries = {e['id']: e for e in cfg['entries']}
        new_cfg = copy.deepcopy(cfg)
        if entries_json is not None:
            new_entries = read_json(entries_json)
            new_ref = reference or new_cfg['reference']
            validate_entries(new_entries, new_ref, require_ablation_binding=gates['require_ablation_binding'])
            new_cfg['entries'] = new_entries
            new_cfg['reference'] = new_ref
        elif reference is not None:
            validate_entries(new_cfg['entries'], reference, require_ablation_binding=gates['require_ablation_binding'])
            new_cfg['reference'] = reference

        if hypothesis and hypothesis.strip():
            new_cfg['hypothesis'] = hypothesis.strip()

        medai_gates.validate_revise_bindings_against_entries(new_cfg['entries'], normalized_bindings)

        if plan_file is not None:
            src_plan = safe_path(plan_file)
            require(src_plan.is_file(), f'新计划书文件不存在: {src_plan}')
            require(src_plan.read_text(encoding='utf-8-sig').strip(), '新计划书内容不能为空')

        # All validations passed; now commit disk mutations cleanly.
        if autopsy_to_copy is not None:
            atomic_text(study_autopsy, autopsy_to_copy[1])
            autopsy_res = {
                **autopsy_res,
                'path': str(study_autopsy),
                'sha256': sha256_file(study_autopsy),
            }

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
        if autopsy_res.get('present'):
            state['val_error_autopsy'] = autopsy_res
        write_json(root / 'config.json', new_cfg)

        proj_root = find_project_root(root, state.get('project_root'))
        sync_parent = _should_sync_parent(new_cfg, state, no_project_sync)
        plan_sync_res = None
        if plan_file is not None:
            plan_sync_res = archive_and_update_plan(root, proj_root, plan_file, next_rev,
                                                    sync_parent_project=sync_parent)

        route_rec = {
            'route_revision': next_rev,
            'time': timestamp(),
            'summary': summary.strip(),
            'hypothesis': new_cfg['hypothesis'],
            'entries': [e['id'] for e in new_cfg['entries']],
            'reused_entries': reused,
            'invalidated_entries': sorted(inv_set),
            'val_error_autopsy': autopsy_res,
            'change_bindings': normalized_bindings,
            'code_commit': _git_head(safe_path(new_cfg['code_dir'])),
            'plan_sync': plan_sync_res,
        }
        _append_route(root, route_rec)
        save_state(root, state, f'route_revised_v{next_rev}')
        sync_project_index(root, proj_root, state, new_cfg,
                           f'修订至路线 v{next_rev}：{summary.strip()}（复用：{", ".join(reused) or "无"}）',
                           sync_parent_project=sync_parent)
        return {'state': state, 'route': route_rec}


# ---------------------------------------------------------------------------
# 5. status & read-only snapshot
# ---------------------------------------------------------------------------

def status(root: Path) -> dict:
    root = safe_path(root)
    state = load_state(root)
    cfg = read_json(root / 'config.json')
    rem_train, rem_deadline = _remaining_budget(cfg, state)
    in_flight = []
    for t in state.get('tests', []):
        if _effective_test_status(t) == 'in_flight':
            live_info = _check_record_liveness(t)
            in_flight.append({
                'test_id': t.get('test_id'),
                'attempt_id': t.get('attempt_id'),
                'entry': t.get('entry'),
                'route_revision': t.get('route_revision'),
                'freeze_id': t.get('freeze_id'),
                'phase': t.get('phase'),
                'spawned': t.get('spawned'),
                'pid': t.get('pid'),
                'child_pid': t.get('child_pid'),
                'host': t.get('host'),
                'started_at': t.get('started_at') or t.get('time'),
                'pid_liveness': live_info['state'],
                'liveness_reason': live_info['reason'],
            })
    legacy_frozen = _is_legacy_frozen(state.get('frozen'))
    legacy_guidance = None
    if legacy_frozen:
        if int(state.get('test_looks', 0)) == 0 and not (state.get('tests') or []):
            legacy_guidance = (
                '检测到缺少 freeze_id/snapshot 的历史冻结状态（test_looks=0, tests=[]）：'
                '请先运行 `controller.py snapshot`，再执行绑定快照的 `pretest-check --verdict pass`，'
                '随后运行 `controller.py freeze --rebind-legacy` 安全迁移。'
            )
        else:
            legacy_guidance = (
                '检测到缺少 freeze_id/snapshot 的历史冻结状态且已有锁定测试使用记录（test_looks>0 或 tests 非空）：'
                '按防配额洗白原则禁止 --rebind-legacy，且禁止继续运行锁定测试。'
            )
    return {
        'study_id': state['study_id'],
        'status': state['status'],
        'route_revision': state['route_revision'],
        'max_routes': cfg['budgets']['max_routes'],
        'audit_passed': bool((state.get('audit') or {}).get('passed')),
        'split_hash': (state.get('audit') or {}).get('split_hash'),
        'train_val_split_sha256': (state.get('audit') or {}).get('train_val_split_sha256'),
        'primary_metric': cfg['primary_metric'],
        'training_spent_seconds': state['training_spent_seconds'],
        'training_remaining_seconds': round(max(0.0, rem_train), 2),
        'deadline_remaining_seconds': round(rem_deadline, 2) if rem_deadline is not None else None,
        'entries': [e['id'] for e in cfg['entries']],
        'valid_entries': state.get('valid_entries', {}),
        'pretest_check': state.get('pretest_check'),
        'frozen': state.get('frozen'),
        'legacy_frozen_missing_snapshot': legacy_frozen,
        'legacy_frozen_guidance': legacy_guidance,
        'test_looks': state.get('test_looks', 0),
        'tests': state.get('tests', []),
        'in_flight_tests': in_flight,
        'needs_reconciliation': any(item['pid_liveness'] != 'alive' for item in in_flight),
        'finalization_exception': state.get('finalization_exception'),
    }


def snapshot(root: Path) -> dict:
    """Read-only execution identity snapshot with ZERO writes inside study/project tree (no lock/temp files in study; optional verify_on_snapshot uses external temp dir)."""
    root = safe_path(root)
    state = load_state(root)
    cfg = read_json(root / 'config.json')
    require(state.get('audit') and state['audit'].get('passed'), '划分审计尚未通过，无法生成执行身份快照')
    audit_cfg = cfg.get('split_audit') if isinstance(cfg, dict) else None
    verify_on_snapshot = bool(audit_cfg.get('verify_on_snapshot', False)) if isinstance(audit_cfg, dict) else False
    snap = _compute_execution_snapshot(root, cfg, state, run_live_audit=verify_on_snapshot)
    return {
        'study_id': state['study_id'],
        'route_id': snap['route_id'],
        'route_revision': snap['route_revision'],
        'snapshot_digest': snap['snapshot_digest'],
        'code_sha256': snap['code_sha256'],
        'config_sha256': snap['config_sha256'],
        'split_hash': snap['split_hash'],
        'train_val_split_sha256': snap['train_val_split_sha256'],
        'val_run_ids': snap['val_run_ids'],
        'entries_spec_sha256': snap['entries_spec_sha256'],
        'valid_entries_sha256': snap['valid_entries_sha256'],
        'code_identity': snap['code_identity'],
        'split_identity': snap['split_identity'],
    }


# ---------------------------------------------------------------------------
# 6. pretest-check (Single independent read-only check before freezing/testing)
# ---------------------------------------------------------------------------

def _merge_expected_field(name: str, cli_val, tok_val):
    if cli_val is not None and tok_val is not None:
        if name == 'val_run_ids':
            require(sorted(cli_val) == sorted(tok_val),
                    f'CLI 参数 --expect-val-run-ids 与 verdict-token-file 中的 val_run_ids 冲突')
        else:
            require(cli_val == tok_val,
                    f'CLI 参数与 verdict-token-file 中的 {name} 冲突 (cli={cli_val}, token={tok_val})')
    return cli_val if cli_val is not None else tok_val


def pretest_check(
    root: Path,
    reviewer: str,
    verdict: str,
    summary: str,
    checked_files: list[str] | None = None,
    *,
    expect_snapshot_digest: str | None = None,
    expect_route_id: str | None = None,
    expect_route_revision: int | None = None,
    expect_split_hash: str | None = None,
    expect_code_sha256: str | None = None,
    expect_config_sha256: str | None = None,
    expect_val_run_ids: list[str] | None = None,
    qa_message_id: str | None = None,
    verdict_token_file: Path | None = None,
    legacy_unverified: bool = False,
) -> dict:
    root = safe_path(root)
    require(isinstance(reviewer, str) and reviewer.strip(), '请提供核查者标识（如独立子代理/审阅者名）')
    require(verdict in ('pass', 'block'), 'verdict 必须为 pass 或 block')
    require(isinstance(summary, str) and summary.strip(), '请写明核查结论与依据')

    tok_data: dict = {}
    if verdict_token_file is not None:
        tp = safe_path(verdict_token_file)
        require(tp.is_file(), f'verdict-token-file 不存在: {tp}')
        tok_data = read_json(tp)
        require(isinstance(tok_data, dict), 'verdict-token-file 必须为 JSON 对象')
        tok_decision = tok_data.get('decision') if tok_data.get('decision') is not None else tok_data.get('verdict')
        if tok_decision is not None:
            require(tok_decision == verdict,
                    f'CLI --verdict ({verdict}) 与 verdict-token-file ({tok_decision}) 冲突')

    exp_snap = _merge_expected_field('snapshot_digest', expect_snapshot_digest, tok_data.get('snapshot_digest'))
    exp_rid = _merge_expected_field('route_id', expect_route_id, tok_data.get('route_id'))
    exp_rrev = _merge_expected_field(
        'route_revision',
        expect_route_revision,
        int(tok_data['route_revision']) if tok_data.get('route_revision') is not None else None,
    )
    exp_split = _merge_expected_field('split_hash', expect_split_hash, tok_data.get('split_hash'))
    exp_code = _merge_expected_field('code_sha256', expect_code_sha256, tok_data.get('code_sha256'))
    exp_cfg = _merge_expected_field('config_sha256', expect_config_sha256, tok_data.get('config_sha256'))
    tok_runs = tok_data.get('val_run_ids')
    if tok_runs is not None:
        require(isinstance(tok_runs, list) and all(isinstance(x, str) and x for x in tok_runs),
                'verdict-token-file 中的 val_run_ids 必须为非空字符串列表')
    exp_runs = _merge_expected_field('val_run_ids', expect_val_run_ids, tok_runs)
    merged_qa_msg_id = _merge_expected_field('qa_message_id', qa_message_id, tok_data.get('qa_message_id'))
    qa_id_clean = merged_qa_msg_id.strip() if isinstance(merged_qa_msg_id, str) and merged_qa_msg_id.strip() else None

    if verdict == 'pass' and not legacy_unverified:
        if verdict_token_file is not None and expect_snapshot_digest is None:
            req_tok_fields = (
                'snapshot_digest', 'route_id', 'route_revision', 'code_sha256',
                'config_sha256', 'split_hash', 'val_run_ids', 'qa_message_id',
            )
            missing_tok = [k for k in req_tok_fields if tok_data.get(k) in (None, '')]
            require(not missing_tok,
                    f'verdict-token-file 缺少完整绑定字段: {", ".join(missing_tok)}')
            tok_dec = tok_data.get('decision') if tok_data.get('decision') is not None else tok_data.get('verdict')
            require(tok_dec == 'pass', 'verdict-token-file 必须包含 decision="pass"')
        require(
            bool(exp_snap and str(exp_snap).strip()),
            'pretest-check --verdict pass 必须绑定完整快照摘要 --expect-snapshot-digest（或完整 verdict-token-file），拒绝部分绑定',
        )
        require(
            bool(qa_id_clean),
            'pretest-check --verdict pass 必须提供非空 --qa-message-id（或 verdict-token-file 中的 qa_message_id）',
        )

    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        _require_not_finalized(state, 'pretest-check')
        frozen = state.get('frozen')
        if frozen is not None:
            require(
                _is_legacy_frozen(frozen) and int(state.get('test_looks', 0)) == 0 and not (state.get('tests') or []),
                '当前课题已冻结，禁止重新执行 pretest-check',
            )
        require(state.get('audit') and state['audit'].get('passed'), '划分审计尚未通过，不能执行测试前核查')

        live_snap = _compute_execution_snapshot(root, cfg, state, run_live_audit=True)

        mismatches: list[str] = []
        verified_expected: dict = {}
        if exp_snap is not None:
            verified_expected['snapshot_digest'] = exp_snap
            if live_snap['snapshot_digest'] != exp_snap:
                mismatches.append(f'snapshot_digest (expected={exp_snap[:12]}, live={live_snap["snapshot_digest"][:12]})')
        if exp_rid is not None:
            verified_expected['route_id'] = exp_rid
            if live_snap['route_id'] != exp_rid:
                mismatches.append(f'route_id (expected={exp_rid}, live={live_snap["route_id"]})')
        if exp_rrev is not None:
            verified_expected['route_revision'] = exp_rrev
            if live_snap['route_revision'] != exp_rrev:
                mismatches.append(f'route_revision (expected={exp_rrev}, live={live_snap["route_revision"]})')
        if exp_split is not None:
            verified_expected['split_hash'] = exp_split
            if live_snap['split_hash'] != exp_split:
                mismatches.append(f'split_hash (expected={exp_split[:12]}, live={live_snap["split_hash"][:12]})')
        if exp_code is not None:
            verified_expected['code_sha256'] = exp_code
            if live_snap['code_sha256'] != exp_code:
                mismatches.append(f'code_sha256 (expected={exp_code[:12]}, live={live_snap["code_sha256"][:12]})')
        if exp_cfg is not None:
            verified_expected['config_sha256'] = exp_cfg
            if live_snap['config_sha256'] != exp_cfg:
                mismatches.append(f'config_sha256 (expected={exp_cfg[:12]}, live={live_snap["config_sha256"][:12]})')
        if exp_runs is not None:
            sorted_exp = sorted(exp_runs)
            verified_expected['val_run_ids'] = sorted_exp
            if live_snap['val_run_ids'] != sorted_exp:
                mismatches.append(f'val_run_ids (expected={sorted_exp}, live={live_snap["val_run_ids"]})')

        if mismatches:
            raise GateError(
                f'pretest-check 预期身份与实时快照不一致（检测到检查与落盘间篡改/漂移），已拒绝登记：{"; ".join(mismatches)}'
            )

        verified_full = bool(
            verdict == 'pass'
            and not legacy_unverified
            and exp_snap
            and qa_id_clean
            and live_snap['snapshot_digest'] == exp_snap
        )
        rec = {
            'reviewer': reviewer.strip(),
            'verdict': verdict,
            'status': 'passed' if verdict == 'pass' else 'blocked',
            'summary': summary.strip(),
            'checked_files': list(checked_files or []),
            'qa_message_id': qa_id_clean,
            'verified_expected': verified_expected,
            'verified_full_snapshot': verified_full,
            'legacy_unverified': bool(legacy_unverified),
            'route_revision': state['route_revision'],
            'route_id': live_snap['route_id'],
            'code_commit': live_snap['code_identity']['git_short'],
            'code_sha256': live_snap['code_sha256'],
            'split_hash': live_snap['split_hash'],
            'train_val_split_sha256': live_snap['train_val_split_sha256'],
            'config_sha256': live_snap['config_sha256'],
            'val_run_ids': live_snap['val_run_ids'],
            'snapshot': live_snap,
            'time': timestamp(),
        }
        write_json(root / 'evidence' / f'pretest-check-v{state["route_revision"]:02d}-{uuid.uuid4().hex[:6]}.json', rec)
        state['pretest_check'] = rec
        state.setdefault('pretest_checks', []).append(rec)
        save_state(root, state, f'pretest_check_{verdict}')
        return rec


# ---------------------------------------------------------------------------
# 7. freeze (Author selects winning route & entries before locked test)
# ---------------------------------------------------------------------------

def freeze(root: Path, entry_ids: list[str] | None, statement: str | None,
           *, rebind_legacy: bool = False,
           e15_message_id: str | None = None,
           e15_summary: str | None = None,
           no_project_sync: bool = False) -> dict:
    root = safe_path(root)
    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        _require_not_finalized(state, 'freeze')

        existing_frozen = state.get('frozen')
        rebound_from_legacy = None
        if existing_frozen is not None:
            require(rebind_legacy, '当前课题已经冻结')
            require(_is_legacy_frozen(existing_frozen),
                    '当前冻结状态已包含完整 freeze_id 与 snapshot，无需也不允许 --rebind-legacy')
            require(
                int(state.get('test_looks', 0)) == 0 and len(state.get('tests') or []) == 0,
                '历史冻结状态已消耗锁定测试次数或存在测试记录（test_looks>0 或 tests 非空），'
                '严禁通过 --rebind-legacy 重绑以避免洗白锁定测试配额',
            )
            rebound_from_legacy = copy.deepcopy(existing_frozen)
            if not entry_ids:
                entry_ids = list(existing_frozen.get('entries') or [])
            if not (isinstance(statement, str) and statement.strip()):
                statement = str(existing_frozen.get('statement') or 'rebind legacy frozen state')

        require(bool(entry_ids), '请至少指定一个要冻结的条目 id')
        require(isinstance(statement, str) and statement.strip(), '必须记录作者选定最终路线的确认语句')

        check = state.get('pretest_check')
        require(check and check.get('verdict') == 'pass' and check.get('route_revision') == state['route_revision'],
                '冻结前必须完成当前路线的独立测试前核查（pretest-check --verdict pass）')
        require(
            check.get('legacy_unverified') is False
            and check.get('verified_full_snapshot') is True
            and isinstance(check.get('qa_message_id'), str)
            and bool(check['qa_message_id'].strip()),
            'freeze 要求当前路线的 pretest-check 必须为完整快照绑定且非 --legacy-unverified（需 verified_full_snapshot=True 与非空 qa_message_id）',
        )

        valid = state.get('valid_entries', {})
        frozen_runs = {}
        for eid in entry_ids:
            require(eid in valid and valid[eid].get('run_ids'), f'条目 {eid} 尚无有效的正式验证运行，不能冻结')
            frozen_runs[eid] = list(valid[eid]['run_ids'])

        medai_gates.check_ablation_runs_for_freeze(
            cfg, valid, list(entry_ids), routes=_load_routes(root),
        )

        e15_check = None
        e15_id_clean = e15_message_id.strip() if isinstance(e15_message_id, str) and e15_message_id.strip() else None
        e15_sum_clean = e15_summary.strip() if isinstance(e15_summary, str) and e15_summary.strip() else None
        if e15_id_clean or e15_sum_clean:
            e15_check = {
                'message_id': e15_id_clean,
                'summary': e15_sum_clean,
                'recorded_at': timestamp(),
            }

        current_snapshot = _compute_execution_snapshot(
            root, cfg, state,
            frozen_entries=list(entry_ids),
            frozen_runs=frozen_runs,
            run_live_audit=True,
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
            'test_policy': cfg['test']['policy'],
            'entries': list(entry_ids),
            'run_ids_by_entry': frozen_runs,
            'statement': statement.strip(),
            'pretest_check': check,
            'e15_check': e15_check,
            'code_commit': current_snapshot['code_identity']['git_short'],
            'code_sha256': current_snapshot['code_sha256'],
            'split_hash': current_snapshot['split_hash'],
            'train_val_split_sha256': current_snapshot['train_val_split_sha256'],
            'config_sha256': current_snapshot['config_sha256'],
            'snapshot': current_snapshot,
            'rebound_from_legacy': rebound_from_legacy,
            'time': timestamp(),
        }
        state['frozen'] = frozen_info
        state['status'] = 'frozen'
        save_state(root, state, 'route_rebound_legacy_for_test' if rebind_legacy else 'route_frozen_for_test')
        proj_root = find_project_root(root, state.get('project_root'))
        sync_project_index(
            root, proj_root, state, cfg,
            f'{"重绑历史冻结" if rebind_legacy else "已冻结"}最终路线 v{state["route_revision"]}（条目：{", ".join(entry_ids)}），待锁定测试',
            sync_parent_project=_should_sync_parent(cfg, state, no_project_sync),
        )
        return frozen_info


# ---------------------------------------------------------------------------
# 8. test (Locked test set — report only, never feeds back into search)
# ---------------------------------------------------------------------------

def _transition_test_record(root: Path, test_id: str, attempt_id: str, updates: dict, event: str,
                            cfg: dict, note: str, *, no_project_sync: bool = False) -> dict:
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
        sync_project_index(root, proj_root, state, cfg, note,
                           sync_parent_project=_should_sync_parent(cfg, state, no_project_sync))
        return copy.deepcopy(target)


def run_test(root: Path, entry_id: str, rationale: str = '冻结最终路线后统一评估锁定测试集',
             *, no_project_sync: bool = False) -> dict:
    root = safe_path(root)
    first_proc: OwnedProcess | None = None
    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        _require_not_finalized(state, 'test')
        require(cfg['test']['policy'] == 'locked', '当前配置未设锁定测试集（test.policy=none）')
        frozen = state.get('frozen')
        require(frozen is not None, '必须先通过 pretest-check 并 freeze 最终路线后，才允许运行锁定测试集')
        require(
            not _is_legacy_frozen(frozen),
            '检测到缺少 freeze_id/snapshot 的历史冻结状态（legacy_frozen_missing_snapshot），'
            '按 fail-closed 原则拒绝运行锁定测试；若 test_looks==0 且 tests 为空，请先完成绑定 pretest-check 后执行 freeze --rebind-legacy',
        )
        require(entry_id in frozen['entries'], f'条目 {entry_id} 不在已冻结清单中: {frozen["entries"]}')

        freeze_id = frozen.get('freeze_id')
        frozen_rev = int(frozen['route_revision'])
        for rec in state.get('tests', []):
            if not _test_matches_freeze(rec, freeze_id, frozen_rev, entry_id):
                continue
            st = _effective_test_status(rec)
            if st == 'in_flight':
                live_info = _check_record_liveness(rec)
                if live_info['state'] == 'alive':
                    raise GateError(
                        f'条目 {entry_id} 的锁定测试 ({rec.get("test_id")}) 正在执行中'
                        f'（status=in_flight, pid={rec.get("pid")}, child_pid={rec.get("child_pid")}, '
                        f'started_at={rec.get("started_at")}），严禁并发重复评估锁定测试集'
                    )
                if live_info['state'] == 'dead':
                    raise GateError(
                        f'条目 {entry_id} 存在异常中断的 in_flight 锁定测试记录 ({rec.get("test_id")}, '
                        f'pid={rec.get("pid")}, reason={live_info["reason"]})，需先通过 reconcile-test 显式和解后再决定后续操作'
                    )
                raise GateError(
                    f'条目 {entry_id} 存在存活状态不可确认的 in_flight 锁定测试记录 ({rec.get("test_id")}, '
                    f'pid={rec.get("pid")}, reason={live_info["reason"]})，按 fail-closed 原则阻断重复测试'
                )
            if st in ('completed', 'passed'):
                raise GateError(f'条目 {entry_id} 在当前冻结路线已完成锁定测试 ({rec.get("test_id")})，不重复消耗查看次数')
            if st == 'reconciled_consumed':
                raise GateError(
                    f'条目 {entry_id} 的锁定测试 ({rec.get("test_id")}) 此前已触发执行或产生输出并经和解消费'
                    f'（status=reconciled_consumed, quota_consumed=True），禁止静默重跑'
                )
            if rec.get('quota_consumed') is True:
                raise GateError(
                    f'条目 {entry_id} 的锁定测试配额已永久消费 ({rec.get("test_id")}, status={st}, '
                    f'quota_consumed=True），严禁重复评估锁定测试集'
                )
            if st in ('failed', 'timed_out'):
                # Fail-closed: any post-spawn failure, timeout, indeterminate spawned flag, or test_dir evidence
                # permanently consumes the locked-test quota.
                insp = _inspect_test_evidence(
                    Path(rec['test_dir']) if rec.get('test_dir') else None,
                    list(rec.get('expected_output_paths') or []) + list(rec.get('expected_cases_paths') or []),
                )
                if rec.get('spawned') is not False or rec.get('quota_consumed') is not False or insp['has_post_spawn_evidence']:
                    raise GateError(
                        f'条目 {entry_id} 先前启动后的锁定测试 ({rec.get("test_id")}, status={st}, '
                        f'spawned={rec.get("spawned")}) 已永久消费锁定测试配额（quota_consumed=True），禁止重跑'
                    )
            if st == 'reconciled_aborted':
                if rec.get('quota_consumed') is not False or rec.get('spawned') is not False:
                    raise GateError(
                        f'条目 {entry_id} 的历史和解记录 ({rec.get("test_id")}) 无法证明零启动中止，按 fail-closed 原则禁止重跑'
                    )

        # Verify FULL recursive cryptographic snapshot parity inside THIS SAME locked(root) critical section
        # right before transitioning to spawned=True and launching the first child process (zero check-to-spawn gap).
        current_snapshot = _compute_execution_snapshot(
            root, cfg, state,
            frozen_entries=list(frozen['entries']),
            frozen_runs=frozen['run_ids_by_entry'],
            run_live_audit=True,
        )
        _assert_snapshot_parity(
            frozen.get('snapshot'),
            current_snapshot,
            stage_from='freeze',
            stage_to='test',
            check_frozen_entries=True,
        )

        run_ids = list(frozen['run_ids_by_entry'][entry_id])
        require(bool(run_ids), f'冻结条目 {entry_id} 缺少有效的 run_ids')
        audit_path = safe_path(state['audit']['path'])
        audit_data = read_json(audit_path)
        expected_test_ids = set(audit_data['splits']['test']['group_ids'])
        locked_split_hash = state['audit']['split_hash']
        locked_tv_sha = state['audit'].get('train_val_split_sha256') or ''
        py = str(safe_path(cfg['environment']['python']))
        code_dir_str = str(safe_path(cfg['code_dir']))

        # Validate all run records and prepare command plan BEFORE persisting reservation.
        run_plan = []
        for rid in run_ids:
            rdir = root / 'runs' / rid
            rrec = read_json(rdir / 'record.json')
            run_plan.append((rid, rdir, rrec['seed']))

        state['test_looks'] = int(state.get('test_looks', 0)) + 1
        look_num = state['test_looks']
        test_id = f't-{uuid.uuid4().hex[:8]}'
        attempt_id = f'att-{uuid.uuid4().hex[:10]}'
        test_dir = root / 'tests' / test_id
        test_dir.mkdir(parents=True)
        started_at = timestamp()
        expected_outputs = [str(test_dir / rid / 'result.json') for rid in run_ids]
        expected_cases = [str(test_dir / rid / 'cases.jsonl') for rid in run_ids]
        ctrl_pid = os.getpid()
        ctrl_token = get_process_create_token(ctrl_pid)

        # Phase 1: Durable pre_spawn reservation (NO child subdirs, NO logs, NO remote_execution.json yet).
        reservation = {
            'test_id': test_id,
            'attempt_id': attempt_id,
            'freeze_id': freeze_id,
            'entry': entry_id,
            'route_revision': frozen_rev,
            'look_number': look_num,
            'status': 'in_flight',
            'phase': 'pre_spawn',
            'spawned': False,
            'quota_consumed': False,
            'pid': ctrl_pid,
            'proc_create_token': ctrl_token,
            'child_pid': None,
            'child_proc_create_token': None,
            'host': socket.gethostname(),
            'remote_run_id': None,
            'started_at': started_at,
            'spawned_at': None,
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
        save_state(root, state, f'locked_test_pre_spawn:{entry_id}:{test_id}')

        def _seed_argv_env(rid: str, rdir: Path, rseed: int, out_dir: Path) -> tuple[list[str], dict[str, str]]:
            argv = _expand_argv(cfg['test']['command'], {
                '{python}': py, '{run_dir}': str(rdir), '{output}': str(out_dir),
                '{entry}': entry_id, '{seed}': str(rseed),
            })
            env = _build_env(cfg, {
                'ME_PHASE': 'test', 'ME_ENTRY': entry_id, 'ME_ENTRY_ID': entry_id,
                'ME_SEED': str(rseed), 'ME_RUN_ID': rid, 'ME_RUN_DIR': str(rdir),
                'ME_OUTPUT_DIR': str(out_dir), 'ME_STUDY_ROOT': str(root),
                'ME_DEVICE': cfg['environment']['device'],
                'ME_SPLIT_HASH': locked_split_hash, 'ME_TRAIN_VAL_SPLIT_SHA256': locked_tv_sha,
            })
            return argv, env

        # Phase 2: Transition durably to spawned=True, quota_consumed=True and launch first child
        # inside the SAME locked(root) critical section (zero check-to-spawn gap).
        first_rid, first_rdir, first_seed = run_plan[0]
        first_out_dir = test_dir / first_rid
        first_out_dir.mkdir(parents=True)
        first_argv, first_env = _seed_argv_env(first_rid, first_rdir, first_seed, first_out_dir)

        reservation.update({
            'phase': 'spawned', 'spawned': True, 'quota_consumed': True,
            'spawned_at': timestamp(), 'remote_runs': {},
        })
        write_json(test_dir / 'summary.json', reservation)
        save_state(root, state, f'locked_test_spawned:{entry_id}:{test_id}')

        def _on_first_spawn(cpid: int, ctok: str | None) -> None:
            reservation['child_pid'] = cpid
            reservation['child_proc_create_token'] = ctok
            write_json(test_dir / 'summary.json', reservation)
            save_state(root, state, f'locked_test_child_spawned:{entry_id}:{test_id}:pid={cpid}')

        spawn_exc: Exception | None = None
        try:
            first_proc = OwnedProcess(
                first_argv, code_dir_str, first_env, str(first_out_dir / 'test.log'),
                on_spawn=_on_first_spawn,
            )
        except Exception as exc:
            spawn_exc = exc

    pm_name = cfg['primary_metric']['name']
    higher = cfg['primary_metric']['direction'] == 'higher'

    per_run = []
    exit_codes: dict[str, int | None] = {}
    error_msg = None
    timed_out = False
    interrupted_exc: BaseException | None = None

    try:
        if spawn_exc is not None:
            error_msg = f'启动测试子进程失败（run={run_plan[0][0]}）: {type(spawn_exc).__name__}: {spawn_exc}'
        else:
            for idx, (rid, rdir, rseed) in enumerate(run_plan):
                out_dir = test_dir / rid
                if idx == 0:
                    proc = first_proc
                    first_proc = None
                else:
                    # [R3-BLOCKER 2] Re-verify live snapshot inside locked(root) before spawning EACH seed.
                    with locked(root):
                        cur_state = load_state(root)
                        cur_cfg = read_json(root / 'config.json')
                        try:
                            cur_snap = _compute_execution_snapshot(
                                root, cur_cfg, cur_state,
                                frozen_entries=list(frozen['entries']),
                                frozen_runs=frozen['run_ids_by_entry'],
                                run_live_audit=True,
                            )
                            _assert_snapshot_parity(
                                frozen.get('snapshot'), cur_snap,
                                stage_from='freeze', stage_to=f'test(seed={rseed})',
                                check_frozen_entries=True,
                            )
                        except GateError as exc:
                            error_msg = f'drift_detected_before_seed (seed={rseed}, run={rid}): {exc}'
                            break

                        out_dir.mkdir(parents=True)
                        argv, env = _seed_argv_env(rid, rdir, rseed, out_dir)

                        def _on_seed_spawn(cpid: int, ctok: str | None) -> None:
                            for r_item in cur_state.get('tests', []):
                                if r_item.get('test_id') == test_id and r_item.get('attempt_id') == attempt_id:
                                    r_item['child_pid'], r_item['child_proc_create_token'] = cpid, ctok
                                    write_json(test_dir / 'summary.json', r_item)
                                    save_state(root, cur_state, f'locked_test_child_spawned:{entry_id}:{test_id}:pid={cpid}')
                                    break

                        proc = OwnedProcess(
                            argv, code_dir_str, env, str(out_dir / 'test.log'),
                            on_spawn=_on_seed_spawn,
                        )
                assert proc is not None
                try:
                    code = proc.wait(timeout=float(cfg['test'].get('timeout_seconds', 600)))
                    exit_codes[rid] = code
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    exit_codes[rid] = None
                    timed_out = True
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
                        seen_ids = set()
                        for line in cases_p.read_text(encoding='utf-8').splitlines():
                            if line.strip():
                                seen_ids.add(json.loads(line)['case_id'])
                        require(seen_ids == expected_test_ids, '测试 cases.jsonl 的 case_id 与划分审计 test 分组不一致')
                    per_run.append({
                        'run_id': rid,
                        'seed': rseed,
                        'primary_value': pval,
                        'metrics': {k: float(v) for k, v in raw_metrics.items() if isinstance(v, (int, float)) and not isinstance(v, bool)},
                        'subgroup_metrics': medai_gates.extract_subgroup_metrics(res, pm_name),
                        'cases_file': str(cases_p) if cases_p.is_file() else None,
                        'remote_run_id': res.get('remote_run_id'),
                    })
                except Exception as exc:
                    error_msg = f'测试结果校验失败（run={rid}）: {exc}'
                    break
    except Exception as exc:
        error_msg = f'测试执行异常: {type(exc).__name__}: {exc}'
    except BaseException as exc:
        interrupted_exc = exc
        error_msg = f'测试执行被中断: {type(exc).__name__}'
    finally:
        if first_proc is not None:
            try:
                first_proc.terminate()
            finally:
                first_proc.close()

    summary = None
    if error_msg is None and per_run:
        vals = [r['primary_value'] for r in per_run]
        summary = {
            'n_seeds': len(vals),
            'values': vals,
            'mean': stats.aggregate(vals, 'mean', higher),
            'median': stats.aggregate(vals, 'median', higher),
            'sd': stats.seed_sd(vals),
            'subgroups': medai_gates.summarize_subgroup_runs(per_run, pm_name, higher),
            'per_run': per_run,
        }

    insp = _inspect_test_evidence(test_dir, expected_outputs + expected_cases)
    remote_run_id = None
    remote_runs: dict[str, dict] = {}
    if insp['remote_execution_files']:
        try:
            handles = _read_remote_handles(insp['remote_execution_files'])
            remote_runs = _remote_runs_by_seed(handles)
            for h in handles:
                if h.get('remote_run_id'):
                    remote_run_id = h['remote_run_id']
                    break
        except GateError:
            pass
    if remote_run_id is None:
        for pr in per_run:
            if pr.get('remote_run_id'):
                remote_run_id = pr['remote_run_id']
                break

    finished_at = timestamp()
    if error_msg is None and summary is not None:
        terminal_status = 'completed'
    elif timed_out:
        terminal_status = 'timed_out'
    else:
        terminal_status = 'failed'

    note = (f'锁定测试 `{entry_id}`：{pm_name}={summary["mean"]:.4g} ± {summary["sd"]:.4g}（仅报告）'
            if summary else f'锁定测试 `{entry_id}` {terminal_status}（配额已永久消费）：{error_msg}')
    final_rec = _transition_test_record(
        root, test_id, attempt_id,
        updates={
            'status': terminal_status,
            'phase': 'spawned',
            'spawned': True,
            'quota_consumed': True,
            'remote_run_id': remote_run_id,
            'remote_runs': remote_runs,
            'finished_at': finished_at,
            'time': finished_at,
            'exit_codes': exit_codes,
            'landed_outputs': insp['landed_outputs'],
            'nonempty_logs': insp['nonempty_logs'],
            'summary': summary,
            'error': error_msg,
        },
        event=f'locked_test_{terminal_status}:{entry_id}:{test_id}',
        cfg=cfg,
        note=note,
        no_project_sync=no_project_sync,
    )
    if interrupted_exc is not None:
        raise interrupted_exc
    return final_rec


def _load_receipt_entries(receipt_arg: Path | list[Path] | None) -> list[tuple[Path, dict]]:
    if receipt_arg is None:
        return []
    paths = receipt_arg if isinstance(receipt_arg, list) else [receipt_arg]
    loaded: list[tuple[Path, dict]] = []
    for p_in in paths:
        rp = safe_path(p_in)
        require(rp.is_file(), f'远端终止回执文件不存在: {rp}')
        try:
            doc = read_json(rp)
        except Exception as exc:
            raise GateError(f'无法解析远端终止回执 JSON ({rp}): {exc}') from exc
        if isinstance(doc, list):
            for item in doc:
                require(isinstance(item, dict), f'远端终止回执列表元素必须为对象: {rp}')
                loaded.append((rp, item))
        elif isinstance(doc, dict) and isinstance(doc.get('receipts'), list):
            for item in doc['receipts']:
                require(isinstance(item, dict), f'远端终止回执 receipts 元素必须为对象: {rp}')
                loaded.append((rp, item))
        else:
            require(isinstance(doc, dict), f'远端终止回执必须为 JSON 对象或对象列表: {rp}')
            loaded.append((rp, doc))
    return loaded


def reconcile_test(
    root: Path,
    entry_id: str | None = None,
    test_id: str | None = None,
    reason: str = '',
    *,
    confirm_remote_terminated: bool = False,
    remote_terminal_receipt: Path | list[Path] | None = None,
    no_project_sync: bool = False,
) -> dict:
    """Explicit, fail-closed reconciliation for an orphaned in_flight locked-test record."""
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
        live_info = _check_record_liveness(rec)
        if live_info['state'] == 'alive':
            raise GateError(
                f'锁定测试记录 {rec.get("test_id")} (entry={rec.get("entry")}, pid={rec.get("pid")}, '
                f'child_pid={rec.get("child_pid")}) 所属进程仍在运行（{live_info["reason"]}），'
                f'按 fail-closed 原则拒绝和解'
            )
        if live_info['state'] != 'dead':
            raise GateError(
                f'锁定测试记录 {rec.get("test_id")} (entry={rec.get("entry")}, pid={rec.get("pid")}, '
                f'host={rec.get("host")}) 进程存活状态不可确认（{live_info["reason"]}），'
                f'按 fail-closed 原则拒绝和解'
            )

        test_dir = Path(rec['test_dir']) if rec.get('test_dir') else None
        expected = list(rec.get('expected_output_paths') or []) + list(rec.get('expected_cases_paths') or [])
        insp = _inspect_test_evidence(test_dir, expected)
        dir_exists = insp['test_dir_exists']
        remote_handles = _read_remote_handles(insp['remote_execution_files']) if insp['remote_execution_files'] else []
        remote_runs = _remote_runs_by_seed(remote_handles)

        discovered_remote_ids = [h['remote_run_id'] for h in remote_handles if h.get('remote_run_id')]
        remote_run_id = rec.get('remote_run_id') or (discovered_remote_ids[0] if discovered_remote_ids else None)
        if remote_run_id and not rec.get('remote_run_id'):
            rec['remote_run_id'] = remote_run_id

        # Check ALL launched seeds' remote handles before permitting reconciliation.
        receipt_records: dict[str, dict] = {}
        overall_receipt_kind: str | None = None
        active_remote = [h for h in remote_handles if h['state'] not in _REMOTE_TERMINAL_STATES]
        if active_remote:
            require(
                confirm_remote_terminated and remote_terminal_receipt is not None,
                f'检测到远端执行句柄仍处于未终结状态 ({[(h["seed_key"], h["remote_run_id"], h["state"]) for h in active_remote]})，'
                f'必须同时提供 --confirm-remote-terminated 与覆盖全部未终结 seed 的 --remote-terminal-receipt <json>',
            )
            loaded_receipts = _load_receipt_entries(remote_terminal_receipt)
            require(bool(loaded_receipts), '远端终止回执为空')
            for h in active_remote:
                matched_pair = None
                for rp, rdoc in loaded_receipts:
                    r_state = str(rdoc.get('state') or '').strip().lower()
                    if r_state not in _REMOTE_TERMINAL_STATES:
                        continue
                    if h.get('remote_run_id') and rdoc.get('remote_run_id') != h['remote_run_id']:
                        continue
                    if h.get('seed') is not None and rdoc.get('seed') is not None and int(rdoc['seed']) != int(h['seed']):
                        continue
                    if h.get('run_id') and rdoc.get('run_id') and str(rdoc['run_id']) != str(h['run_id']):
                        continue
                    matched_pair = (rp, rdoc)
                    break
                require(
                    matched_pair is not None,
                    f'缺少与未终结远端 seed={h["seed_key"]} (remote_run_id={h["remote_run_id"]}) 匹配的终结回执',
                )
                rp, rdoc = matched_pair
                # No live remote provider cryptographic verifier exists locally: always label as operator_local_attestation.
                rkind = 'operator_local_attestation'
                receipt_records[h['seed_key']] = {
                    'path': str(rp),
                    'sha256': sha256_file(rp),
                    'remote_run_id': rdoc.get('remote_run_id'),
                    'seed': h.get('seed'),
                    'state': str(rdoc.get('state')).strip().lower(),
                    'receipt_kind': rkind,
                    'provider_verified': False,
                }
                if h['seed_key'] in remote_runs:
                    remote_runs[h['seed_key']]['receipt_kind'] = rkind
                    remote_runs[h['seed_key']]['provider_verified'] = False
            overall_receipt_kind = 'operator_local_attestation'

        spawned_flag = rec.get('spawned')
        provable_pre_spawn_abort = (
            spawned_flag is False
            and remote_run_id is None
            and not remote_handles
            and dir_exists
            and not insp['has_post_spawn_evidence']
        )

        reconciled_at = timestamp()
        if provable_pre_spawn_abort:
            new_status = 'reconciled_aborted'
            outcome = 'aborted_pre_spawn_no_output'
            allows_rerun = True
            quota_consumed = False
            default_reason = '已确认进程在 pre_spawn 阶段终止（spawned=False）且无任何子目录/日志/输出/远端句柄，归档并允许显式重跑'
            err_msg = '锁定测试在启动子进程前中断（spawned=False, 零产物），经 reconcile-test 归档（reconciled_aborted）'
        else:
            new_status = 'reconciled_consumed'
            if remote_handles or remote_run_id:
                outcome = 'consumed_remote_launched'
            elif not dir_exists:
                outcome = 'consumed_missing_test_dir'
            elif spawned_flag is True:
                outcome = 'consumed_post_spawn'
            elif spawned_flag is not False:
                outcome = 'consumed_indeterminate_spawn_state'
            else:
                outcome = 'consumed_test_dir_evidence'
            allows_rerun = False
            quota_consumed = True
            default_reason = (
                f'中断的锁定测试无法证明零启动（spawned={spawned_flag}, remote_run_id={remote_run_id}, '
                f'evidence={insp["has_post_spawn_evidence"]}, dir_exists={dir_exists}），按一次性锁定原则永久消费配额（禁止重跑）'
            )
            err_msg = f'锁定测试已触发启动或存在执行痕迹（outcome={outcome}），经 reconcile-test 标记为已消费（reconciled_consumed）'

        reconcile_info = {
            'reconciled_at': reconciled_at,
            'outcome': outcome,
            'pid_checked': rec.get('pid'),
            'child_pid_checked': rec.get('child_pid'),
            'host_checked': rec.get('host'),
            'pid_liveness': live_info['state'],
            'liveness_reason': live_info['reason'],
            'spawned': spawned_flag,
            'remote_run_id': remote_run_id,
            'remote_runs': remote_runs,
            'remote_terminal_receipts': receipt_records,
            'receipt_kind': overall_receipt_kind,
            'test_dir_exists': dir_exists,
            'landed_outputs': insp['landed_outputs'],
            'nonempty_logs': insp['nonempty_logs'],
            'child_subdirs': insp['child_subdirs'],
            'quota_consumed': quota_consumed,
            'allows_rerun': allows_rerun,
            'reason': reason.strip() if isinstance(reason, str) and reason.strip() else default_reason,
        }
        rec.update({
            'status': new_status,
            'quota_consumed': quota_consumed,
            'remote_run_id': remote_run_id,
            'remote_runs': remote_runs,
            'receipt_kind': overall_receipt_kind,
            'finished_at': reconciled_at,
            'time': reconciled_at,
            'landed_outputs': insp['landed_outputs'],
            'nonempty_logs': insp['nonempty_logs'],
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
            'quota_consumed': quota_consumed,
            'receipt_kind': overall_receipt_kind,
            'reconciliation': reconcile_info,
        })
        save_state(root, state, f'locked_test_reconciled:{rec.get("entry")}:{rec["test_id"]}:{new_status}')
        proj_root = find_project_root(root, state.get('project_root'))
        sync_project_index(
            root, proj_root, state, cfg,
            f'和解中断的锁定测试 `{rec.get("entry")}` ({rec["test_id"]}) -> `{new_status}`（quota_consumed={quota_consumed}, allows_rerun={allows_rerun}）',
            sync_parent_project=_should_sync_parent(cfg, state, no_project_sync),
        )
        return {
            'ok': True,
            'test_record': copy.deepcopy(rec),
            'audit_path': str(audit_file),
            'quota_consumed': quota_consumed,
            'allows_rerun': allows_rerun,
            'receipt_kind': overall_receipt_kind,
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


def _norm_canonical_path(path: Path) -> str:
    return os.path.normcase(os.path.abspath(os.path.realpath(os.fspath(path))))


_E15_RESERVED_ROOT_FILES = frozenset({
    'report.md',
    'report.json',
    'summary.json',
    'state.json',
    'config.json',
    'study-config.json',
    'routes.jsonl',
    'val_error_autopsy.md',
    'audit.json',
    'pretest_check.json',
    'freeze.json',
    'snapshot.json',
})
_E15_RESERVED_SUBDIRS = frozenset({
    'tests',
    'runs',
    'evidence',
    'plans',
    'snapshots',
    '_archive',
})
_E15_RESERVED_STUDY_SUFFIXES = frozenset({'.json', '.jsonl', '.lock'})


def _validate_e15_brief_target(root: Path, brief_target: Path) -> None:
    """Block --e15-brief from overwriting or writing into controller-managed study files/dirs."""
    norm_root = _norm_canonical_path(root)
    norm_target = _norm_canonical_path(brief_target)

    if norm_target == norm_root or brief_target.is_dir():
        raise GateError(
            f'--e15-brief 必须指向独立 Markdown 简报文件路径，禁止指向目录: {brief_target}'
        )

    try:
        in_study_root = os.path.commonpath([norm_root, norm_target]) == norm_root
    except ValueError:
        in_study_root = False

    if not in_study_root:
        return

    rel_parts = tuple(p.lower() for p in Path(os.path.relpath(norm_target, norm_root)).parts)
    if not rel_parts:
        raise GateError(
            f'--e15-brief 必须指向独立 Markdown 简报文件路径，禁止指向研究根目录: {brief_target}'
        )

    if rel_parts[0] in _E15_RESERVED_SUBDIRS:
        raise GateError(
            f'--e15-brief 必须指向独立简报路径，禁止写入研究受管子目录 {rel_parts[0]}/: {brief_target}'
        )

    if len(rel_parts) == 1 and rel_parts[0] in _E15_RESERVED_ROOT_FILES:
        raise GateError(
            f'--e15-brief 必须指向独立简报路径，禁止覆盖研究目录保留文件 {rel_parts[0]}: {brief_target}'
        )

    suffix = Path(rel_parts[-1]).suffix.lower()
    if suffix in _E15_RESERVED_STUDY_SUFFIXES:
        raise GateError(
            f'--e15-brief 产出 Markdown 简报，禁止写入研究目录受管数据/锁文件 ({suffix}): {brief_target}'
        )


def export_report(root: Path, *, e15_brief_path: Path | None = None) -> dict:
    root = safe_path(root)
    state = load_state(root)
    cfg = read_json(root / 'config.json')
    routes = _load_routes(root)
    pm = cfg['primary_metric']['name']
    ref_id = cfg['reference']
    valid = state.get('valid_entries', {})

    # Dedicated physically-isolated E1.5 validation-only export path:
    # NEVER reads/computes locked test scores, NEVER writes/modifies report.json, report.md,
    # or any controller-managed receipt/state/subdir path under the study root,
    # and returns ONLY validation-only metadata.
    if e15_brief_path is not None:
        brief_target = safe_path(e15_brief_path)
        _validate_e15_brief_target(root, brief_target)
        ablation_audit = medai_gates.check_ablation_runs_for_freeze(
            cfg, valid, list((state.get('frozen') or {}).get('entries') or []),
            routes=routes, enforce=False,
        )
        contrib_map_val = medai_gates.build_contribution_evidence_map(
            cfg, state, routes, include_locked_test=False,
        )
        e15_brief = medai_gates.build_e15_prefreeze_brief(
            root, cfg, state, routes, contrib_map_val, ablation_audit,
        )
        brief_md = [
            f'# 冻结前 Editorial-QA E1.5 预检简报：{cfg["study_id"]}',
            '',
            *medai_gates.render_e15_prefreeze_markdown(e15_brief),
        ]
        atomic_text(brief_target, '\n'.join(brief_md) + '\n')
        return {
            'study_id': cfg['study_id'],
            'status': state['status'],
            'route_revision': state['route_revision'],
            'e15_brief_md': str(brief_target),
            'zero_touch_locked_test': True,
            'locked_test_untouched_in_state': e15_brief['locked_test_untouched_in_state'],
        }

    all_runs = [read_json(p) for p in sorted((root / 'runs').glob('*/record.json'))]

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

    ablation_audit = medai_gates.check_ablation_runs_for_freeze(
        cfg, valid, list((state.get('frozen') or {}).get('entries') or []),
        routes=routes, enforce=False,
    )
    contrib_map = medai_gates.build_contribution_evidence_map(
        cfg, state, routes, include_locked_test=True,
    )
    contrib_map_val = medai_gates.build_contribution_evidence_map(
        cfg, state, routes, include_locked_test=False,
    )
    e15_brief = medai_gates.build_e15_prefreeze_brief(root, cfg, state, routes, contrib_map_val, ablation_audit)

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
        'ablation_binding_audit': ablation_audit,
        'contribution_evidence_map': contrib_map,
        'e15_prefreeze_brief': e15_brief,
        'pretest_check': state.get('pretest_check'),
        'frozen': state.get('frozen'),
        'test_looks': state.get('test_looks', 0),
        'tests': state.get('tests', []),
        'finalization_exception': state.get('finalization_exception'),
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

    binding_rows = [
        (rt['route_revision'], b)
        for rt in routes
        for b in (rt.get('change_bindings') or [])
    ]
    if binding_rows:
        md += [
            '',
            '### 路线修订四元组绑定（改动项 → 基线失效模式 → 目标受益验证子集 → 所属单一创新轴）',
            '',
            '| 路线 | 改动项 | 针对的基线失效模式 | 目标受益验证子集 | 所属单一创新轴 |',
            '|---|---|---|---|---|',
        ]
        for rev_no, b in binding_rows:
            md.append(
                f'| v{rev_no} | {b["change"]} | {b["target_failure_mode"]} | '
                f'`{b["target_val_subgroup"]}` | {medai_gates.axis_display_label(b["innovation_axis"])} |'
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
    fin_exc = state.get('finalization_exception')
    if fin_exc:
        md += [
            f'- **例外定稿审批**：approved_by=`{fin_exc.get("approved_by")}` ｜ reason=`{fin_exc.get("allow_incomplete_test_reason")}` ｜ incomplete_entries=`{", ".join(fin_exc.get("incomplete_entries") or [])}`',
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
            elif eff == 'timed_out':
                st_s = f'超时（配额已消费）: {t.get("error")}'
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

    md += [
        '',
        '## 5. 贡献-证据闭环摘要（Contribution-to-Evidence Map）',
        '',
        *medai_gates.render_contribution_evidence_markdown(contrib_map, pm, include_locked_test=True),
        '',
        '## 6. 冻结前 E1.5 审稿完备度预检简报（仅验证集，零触碰锁定测试集）',
        '',
        *medai_gates.render_e15_prefreeze_markdown(e15_brief),
    ]

    atomic_text(root / 'report.md', '\n'.join(md) + '\n')

    return {
        'report_json': str(root / 'report.json'),
        'report_md': str(root / 'report.md'),
        'status': state['status'],
    }


def finalize_study(
    root: Path,
    plan_file: Path | None = None,
    mark_rework: bool = True,
    *,
    allow_incomplete_test_reason: str | None = None,
    approved_by: str | None = None,
    no_project_sync: bool = False,
) -> dict:
    root = safe_path(root)
    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        _require_not_finalized(state, 'finalize')
        frozen = state.get('frozen')
        require(frozen is not None, '请先执行 freeze 冻结最终路线后再定稿收口')
        require(
            not _is_legacy_frozen(frozen),
            '历史冻结状态缺少 freeze_id/snapshot（legacy_frozen_missing_snapshot），禁止直接定稿',
        )
        require(
            int(frozen['route_revision']) == int(state['route_revision']),
            f'冻结路线版本 (v{frozen["route_revision"]}) 与当前路线版本 (v{state["route_revision"]}) 不一致，禁止定稿',
        )
        in_flight = [t for t in state.get('tests', []) if _effective_test_status(t) == 'in_flight']
        require(not in_flight, f'存在未完成或待和解的 in_flight 锁定测试 ({[t.get("test_id") for t in in_flight]})，不能定稿收口')

        # [R3-BLOCKER 3] Enforce frozen snapshot's immutable config_sha256 & test.policy (never allow live downgrade).
        frozen_snap = frozen.get('snapshot') or {}
        frozen_cfg_sha = frozen.get('config_sha256') or frozen_snap.get('config_sha256')
        live_cfg_sha = digest_json(cfg)
        frozen_policy = frozen.get('test_policy') or frozen_snap.get('test_policy') or 'locked'
        live_policy = (cfg.get('test') or {}).get('policy')
        require(
            live_cfg_sha == frozen_cfg_sha and live_policy == frozen_policy,
            f'config.json 在 freeze 后发生漂移/篡改（test.policy: frozen={frozen_policy}, live={live_policy}; '
            f'config_sha256: frozen={str(frozen_cfg_sha)[:12]}, live={live_cfg_sha[:12]}），拒绝定稿；请通过 revise + pretest-check + freeze 重新确认',
        )

        fin_exception = None
        if frozen_policy == 'locked':
            freeze_id = frozen['freeze_id']
            frozen_rev = int(frozen['route_revision'])
            incomplete = []
            for eid in frozen['entries']:
                completed_match = [
                    t for t in state.get('tests', [])
                    if _test_matches_freeze(t, freeze_id, frozen_rev, eid)
                    and _effective_test_status(t) == 'completed'
                    and not t.get('error')
                    and t.get('freeze_id') == freeze_id
                ]
                if not completed_match:
                    incomplete.append(eid)
            if incomplete:
                reason_str = (allow_incomplete_test_reason or '').strip()
                approver_str = (approved_by or '').strip()
                require(
                    bool(reason_str) and bool(approver_str),
                    f'锁定测试集尚未全部完成，拒绝定稿（未完成条目: {", ".join(incomplete)}）；'
                    f'如确需例外定稿，须同时提供非空的 --allow-incomplete-test-reason 与 --approved-by',
                )
                fin_exception = {
                    'allow_incomplete_test_reason': reason_str,
                    'approved_by': approver_str,
                    'incomplete_entries': incomplete,
                    'freeze_id': freeze_id,
                    'recorded_at': timestamp(),
                }

        proj_root = find_project_root(root, state.get('project_root'))
        sync_parent = _should_sync_parent(cfg, state, no_project_sync)
        plan_res = None
        if plan_file is not None:
            plan_res = archive_and_update_plan(root, proj_root, plan_file, state['route_revision'],
                                               sync_parent_project=sync_parent)
        state['status'] = 'finalized'
        state['finalized_at'] = timestamp()
        state['finalization_exception'] = fin_exception
        save_state(root, state, 'study_finalized')
        sync_res = sync_project_index(
            root, proj_root, state, cfg,
            f'实验定稿收口（最终路线 v{state["route_revision"]}，条目：{", ".join(state["frozen"]["entries"])}）',
            mark_rework=mark_rework,
            sync_parent_project=sync_parent,
        )
    rep = export_report(root)
    return {
        'status': 'finalized',
        'finalization_exception': fin_exception,
        'plan_sync': plan_res,
        'project_sync': sync_res,
        'report': rep,
    }


def sync_project(root: Path, note: str = '显式同步课题状态至项目总索引', mark_rework: bool = False) -> dict:
    """Explicitly sync a study (including --no-project-sync multimodal studies) to parent project files."""
    root = safe_path(root)
    with locked(root):
        state = load_state(root)
        cfg = read_json(root / 'config.json')
        proj_root = find_project_root(root, state.get('project_root'))
        return sync_project_index(
            root, proj_root, state, cfg, note.strip() or '显式同步课题状态至项目总索引',
            mark_rework=mark_rework, sync_parent_project=True,
        )
