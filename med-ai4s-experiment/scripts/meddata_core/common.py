"""Core utilities for med-ai4s-experiment controller (stdlib only)."""
from __future__ import annotations

from contextlib import contextmanager
import csv
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import threading
import time
import uuid


class GateError(ValueError):
    """Raised when a scientific, provenance, license, or state-machine guardrail fails."""


def require(condition, message: str) -> None:
    if not condition:
        raise GateError(message)


def timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def safe_path(value) -> Path:
    return Path(value).expanduser().resolve()


def inside(root: Path, relative: str) -> Path:
    require(isinstance(relative, str) and relative.strip() and not Path(relative).is_absolute(),
            "Path must be a non-empty relative path")
    r = safe_path(root)
    p = (r / relative).resolve()
    require(p.is_relative_to(r) and p != r, f"Path escapes managed study root: {relative}")
    return p


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with safe_path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def digest_json(data) -> str:
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
    return sha256_bytes(raw)


def read_json(path: Path):
    return json.loads(safe_path(path).read_text(encoding="utf-8-sig"))


def _atomic_replace(tmp: Path, target: Path) -> None:
    deadline = time.monotonic() + 2.0
    delay = 0.01
    while True:
        try:
            os.replace(tmp, target)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32, 33):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(delay, remaining))
            delay = min(0.2, delay * 2)


def write_json(path: Path, data) -> None:
    target = safe_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False, allow_nan=False, indent=2)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    _atomic_replace(tmp, target)


def atomic_text(path: Path, body: str) -> None:
    target = safe_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(body)
        fh.flush()
        os.fsync(fh.fileno())
    _atomic_replace(tmp, target)


def read_records(path: Path) -> list[dict]:
    """Read CSV, TSV, JSON array, or JSONL records into a list of dicts."""
    p = safe_path(path)
    require(p.is_file(), f"Record file not found: {p}")
    suf = p.suffix.lower()
    if suf == ".jsonl":
        out = []
        for idx, line in enumerate(p.read_text(encoding="utf-8-sig").splitlines(), 1):
            s = line.strip()
            if not s:
                continue
            obj = json.loads(s)
            require(isinstance(obj, dict), f"JSONL line {idx} must be an object")
            out.append(obj)
        return out
    if suf == ".json":
        data = json.loads(p.read_text(encoding="utf-8-sig"))
        require(isinstance(data, list) and all(isinstance(x, dict) for x in data),
                "JSON record file must be a list of objects")
        return data
    delim = "\t" if suf == ".tsv" else ","
    with p.open("r", encoding="utf-8-sig", newline="") as fh:
        return [dict(row) for row in csv.DictReader(fh, delimiter=delim)]


def finite_float(value, label: str, allow_zero: bool = True) -> float:
    require(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value),
            f"{label} must be a finite number")
    if not allow_zero:
        require(float(value) > 0.0, f"{label} must be > 0")
    return float(value)


def to_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y"}
    return bool(value)


_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[str, threading.Lock] = {}


@contextmanager
def study_lock(root: Path, timeout_sec: float = 10.0):
    """Advisory write lock for stateful commands only (NEVER called by read-only snapshot/status)."""
    r = safe_path(root)
    r.mkdir(parents=True, exist_ok=True)
    key = str(r).replace("\\", "/").lower() if os.name == "nt" else str(r)
    with _THREAD_LOCKS_GUARD:
        tlock = _THREAD_LOCKS.setdefault(key, threading.Lock())
    require(tlock.acquire(timeout=timeout_sec), f"Timed out waiting for study lock: {r}")
    lock_file = r / ".meddata.lock"
    fd = None
    deadline = time.monotonic() + timeout_sec
    try:
        while True:
            try:
                fd = os.open(str(lock_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, f"pid={os.getpid()} ts={timestamp()}\n".encode("utf-8"))
                os.close(fd)
                fd = None
                break
            except FileExistsError:
                if time.monotonic() > deadline:
                    raise GateError(f"Study directory is locked by another process: {lock_file}")
                time.sleep(0.05)
        yield
    finally:
        try:
            if lock_file.exists():
                lock_file.unlink()
        except OSError:
            pass
        tlock.release()
