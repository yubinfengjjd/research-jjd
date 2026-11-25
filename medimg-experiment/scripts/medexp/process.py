"""Managed process runner with Windows Job Object cleanup, POSIX process-group cleanup,
and OS process creation identity tokens for anti-PID-reuse liveness verification."""
from __future__ import annotations

import ctypes
import math
import os
from pathlib import Path
import signal
import socket
import subprocess
import time
from typing import Callable

if os.name == 'nt':
    from ctypes import wintypes
    import _winapi
    import msvcrt

    _kernel = ctypes.WinDLL('kernel32', use_last_error=True)

    class _FileTime(ctypes.Structure):
        _fields_ = [
            ('dwLowDateTime', wintypes.DWORD),
            ('dwHighDateTime', wintypes.DWORD),
        ]

    class _JobBasicLimits(ctypes.Structure):
        _fields_ = [
            ('PerProcessUserTimeLimit', ctypes.c_longlong),
            ('PerJobUserTimeLimit', ctypes.c_longlong),
            ('LimitFlags', wintypes.DWORD),
            ('MinimumWorkingSetSize', ctypes.c_size_t),
            ('MaximumWorkingSetSize', ctypes.c_size_t),
            ('ActiveProcessLimit', wintypes.DWORD),
            ('Affinity', ctypes.c_size_t),
            ('PriorityClass', wintypes.DWORD),
            ('SchedulingClass', wintypes.DWORD),
        ]

    class _IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            'ReadOperationCount', 'WriteOperationCount', 'OtherOperationCount',
            'ReadTransferCount', 'WriteTransferCount', 'OtherTransferCount',
        )]

    class _JobExtendedLimits(ctypes.Structure):
        _fields_ = [
            ('BasicLimitInformation', _JobBasicLimits),
            ('IoInfo', _IoCounters),
            ('ProcessMemoryLimit', ctypes.c_size_t),
            ('JobMemoryLimit', ctypes.c_size_t),
            ('PeakProcessMemoryUsed', ctypes.c_size_t),
            ('PeakJobMemoryUsed', ctypes.c_size_t),
        ]

    _kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel.SetInformationJobObject.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    ]
    _kernel.SetInformationJobObject.restype = wintypes.BOOL
    _kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    _kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel.TerminateJobObject.restype = wintypes.BOOL
    _kernel.ResumeThread.argtypes = [wintypes.HANDLE]
    _kernel.ResumeThread.restype = wintypes.DWORD
    _kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel.OpenProcess.restype = wintypes.HANDLE
    _kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _kernel.GetExitCodeProcess.restype = wintypes.BOOL
    _kernel.GetProcessTimes.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
        ctypes.POINTER(_FileTime),
    ]
    _kernel.GetProcessTimes.restype = wintypes.BOOL
    _kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel.WaitForSingleObject.restype = wintypes.DWORD
    _kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel.CloseHandle.restype = wintypes.BOOL

    def _checked(result):
        if not result:
            raise ctypes.WinError(ctypes.get_last_error())
        return result

    def _start_suspended(argv: list[str], cwd: str, env: dict[str, str], log_path: str):
        with open(log_path, 'ab', buffering=0) as log, open(os.devnull, 'rb', buffering=0) as null:
            log_handle = msvcrt.get_osfhandle(log.fileno())
            null_handle = msvcrt.get_osfhandle(null.fileno())
            handles = [log_handle, null_handle]
            for handle in handles:
                os.set_handle_inheritable(handle, True)
            startup = subprocess.STARTUPINFO()
            startup.dwFlags = subprocess.STARTF_USESTDHANDLES | subprocess.STARTF_USESHOWWINDOW
            startup.wShowWindow = subprocess.SW_HIDE
            startup.hStdInput = null_handle
            startup.hStdOutput = startup.hStdError = log_handle
            startup.lpAttributeList = {'handle_list': handles}
            process, thread, pid, _ = _winapi.CreateProcess(
                None, subprocess.list2cmdline(argv), None, None, True,
                0x00000004 | 0x08000000 | 0x00000400,
                env, cwd, startup,
            )
        return process, thread, pid


def get_process_create_token(pid: int) -> str | None:
    """Return a deterministic OS process creation token for anti-PID-reuse verification."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return None
    if os.name == 'nt':
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = _kernel.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            creation = _FileTime()
            exit_t = _FileTime()
            kernel_t = _FileTime()
            user_t = _FileTime()
            if not _kernel.GetProcessTimes(
                handle,
                ctypes.byref(creation),
                ctypes.byref(exit_t),
                ctypes.byref(kernel_t),
                ctypes.byref(user_t),
            ):
                return None
            ft64 = (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
            if ft64 <= 0:
                return None
            return f'win-ft:{ft64}'
        finally:
            _kernel.CloseHandle(handle)

    proc_stat = Path(f'/proc/{pid}/stat')
    if proc_stat.is_file():
        try:
            raw = proc_stat.read_text(encoding='utf-8', errors='replace')
            rparen = raw.rfind(')')
            if rparen != -1:
                fields = raw[rparen + 1:].split()
                # Field 3 (state) is fields[0], so field 22 (starttime) is fields[19].
                if len(fields) > 19 and fields[19].isdigit():
                    return f'proc-stat:{fields[19]}'
        except OSError:
            pass
    try:
        r = subprocess.run(
            ['ps', '-p', str(pid), '-o', 'lstart='],
            capture_output=True, text=True, timeout=5,
        )
        if r.returncode == 0 and r.stdout.strip():
            return f'ps-lstart:{r.stdout.strip()}'
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _probe_raw_pid_state(pid: int) -> str:
    """Return raw OS process state: 'alive', 'dead', or 'unknown' (without PID-reuse check)."""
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
        handle = _kernel.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, False, pid)
        if not handle:
            err = ctypes.get_last_error()
            if err == ERROR_INVALID_PARAMETER:
                return 'dead'
            if err == ERROR_ACCESS_DENIED:
                has_sync = False
                handle = _kernel.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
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
            exit_code = wintypes.DWORD(0)
            if not _kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return 'unknown'
            if exit_code.value != STILL_ACTIVE:
                return 'dead'
            if has_sync:
                wait_res = _kernel.WaitForSingleObject(handle, 0)
                if wait_res == WAIT_OBJECT_0:
                    return 'dead'
                if wait_res == WAIT_TIMEOUT:
                    return 'alive'
                return 'unknown'
            return 'alive'
        finally:
            _kernel.CloseHandle(handle)

    try:
        os.kill(pid, 0)
        return 'alive'
    except ProcessLookupError:
        return 'dead'
    except PermissionError:
        return 'alive'
    except OSError:
        return 'unknown'


def check_process_liveness(pid, host: str | None = None,
                           expected_create_token: str | None = None) -> dict:
    """Verify process liveness with anti-PID-reuse creation token validation.

    Returns dict: {'state': 'alive'|'dead'|'unknown', 'reason': str, 'live_create_token': str|None}.
    """
    if host and isinstance(host, str) and host.strip() and host.strip() != socket.gethostname():
        return {
            'state': 'unknown',
            'reason': 'liveness_indeterminate:host_mismatch',
            'live_create_token': None,
        }
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return {
            'state': 'unknown',
            'reason': 'liveness_indeterminate:invalid_pid',
            'live_create_token': None,
        }

    raw = _probe_raw_pid_state(pid)
    if raw == 'dead':
        return {'state': 'dead', 'reason': 'pid_not_found', 'live_create_token': None}
    if raw != 'alive':
        return {'state': 'unknown', 'reason': 'liveness_indeterminate:os_probe_failed', 'live_create_token': None}

    live_token = get_process_create_token(pid)
    if not expected_create_token:
        return {
            'state': 'unknown',
            'reason': 'liveness_indeterminate:missing_recorded_create_token',
            'live_create_token': live_token,
        }
    if live_token is None:
        return {
            'state': 'unknown',
            'reason': 'liveness_indeterminate:cannot_query_live_create_token',
            'live_create_token': None,
        }
    if live_token != expected_create_token:
        return {
            'state': 'dead',
            'reason': 'pid_reused_create_token_mismatch',
            'live_create_token': live_token,
        }
    return {
        'state': 'alive',
        'reason': 'in_flight_still_running',
        'live_create_token': live_token,
    }


def _normalize_python_argv(argv: list[str]) -> list[str]:
    if argv and Path(argv[0]).stem.lower() in ('python', 'python3', 'pythonw') and len(argv) > 1 and argv[1] != '-X':
        return [argv[0], '-X', 'utf8', *argv[1:]]
    return list(argv)


class OwnedProcess:
    """Run one child process (and its descendants) with guaranteed cleanup on timeout/close."""

    def __init__(self, argv: list[str], cwd: str, env: dict[str, str], log_path: str,
                 on_spawn: Callable[[int, str | None], None] | None = None):
        if not argv or any(not isinstance(arg, str) or '\0' in arg for arg in argv):
            raise ValueError('argv must be a nonempty list of strings without NUL characters')
        self._argv = _normalize_python_argv(argv)
        self._returncode: int | None = None
        self._process = None
        self._job = None
        self._popen = None
        self._log_fh = None
        self._create_token: str | None = None

        if os.name == 'nt':
            thread = None
            try:
                self._job = _checked(_kernel.CreateJobObjectW(None, None))
                limits = _JobExtendedLimits()
                limits.BasicLimitInformation.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
                _checked(_kernel.SetInformationJobObject(
                    self._job, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
                self._process, thread, self._pid = _start_suspended(self._argv, cwd, env, log_path)
                _checked(_kernel.AssignProcessToJobObject(self._job, self._process))
                self._create_token = get_process_create_token(self._pid)
                if on_spawn is not None:
                    on_spawn(self._pid, self._create_token)
                if _kernel.ResumeThread(thread) == 0xFFFFFFFF:
                    raise ctypes.WinError(ctypes.get_last_error())
            except BaseException:
                if self._process is not None:
                    _winapi.TerminateProcess(self._process, 1)
                    _winapi.WaitForSingleObject(self._process, 5000)
                    _winapi.CloseHandle(self._process)
                    self._process = None
                if self._job is not None:
                    _winapi.CloseHandle(self._job)
                    self._job = None
                raise
            finally:
                if thread is not None:
                    _winapi.CloseHandle(thread)
        else:
            self._log_fh = open(log_path, 'ab')
            try:
                self._popen = subprocess.Popen(
                    self._argv, cwd=cwd, env=env,
                    stdin=subprocess.DEVNULL, stdout=self._log_fh, stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                self._pid = self._popen.pid
                self._create_token = get_process_create_token(self._pid)
                if on_spawn is not None:
                    on_spawn(self._pid, self._create_token)
            except BaseException:
                if self._popen is not None and self._popen.poll() is None:
                    self.terminate()
                if self._log_fh is not None:
                    self._log_fh.close()
                    self._log_fh = None
                raise

    @property
    def pid(self) -> int:
        return self._pid

    @property
    def create_token(self) -> str | None:
        return self._create_token

    def poll(self) -> int | None:
        if self._returncode is not None:
            return self._returncode
        if os.name == 'nt':
            if self._process is not None and _winapi.WaitForSingleObject(self._process, 0) == _winapi.WAIT_OBJECT_0:
                self._returncode = _winapi.GetExitCodeProcess(self._process)
        else:
            if self._popen is not None:
                self._returncode = self._popen.poll()
        return self._returncode

    def terminate(self) -> None:
        if os.name == 'nt':
            if self._job is not None:
                _kernel.TerminateJobObject(self._job, 1)
            if self.poll() is None and self._pid:
                try:
                    subprocess.run(
                        ['taskkill', '/T', '/F', '/PID', str(self._pid)],
                        capture_output=True, timeout=10,
                        creationflags=0x08000000,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    if self._process is not None:
                        try:
                            _winapi.TerminateProcess(self._process, 1)
                        except OSError:
                            pass
        elif self._popen is not None and self._popen.poll() is None:
            try:
                pgid = os.getpgid(self._popen.pid)
                os.killpg(pgid, signal.SIGTERM)
            except OSError:
                try:
                    os.killpg(self._popen.pid, signal.SIGTERM)
                except OSError:
                    self._popen.terminate()

    def wait(self, timeout: float | None = None) -> int:
        if self.poll() is not None:
            return self._returncode
        if timeout is not None and not math.isfinite(timeout):
            raise ValueError('timeout must be finite or None')
        if os.name == 'nt':
            deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
            while True:
                remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                ms = _winapi.INFINITE if remaining is None else min(math.ceil(remaining * 1000), 0xFFFFFFFE)
                res = _winapi.WaitForSingleObject(self._process, ms)
                if res == _winapi.WAIT_OBJECT_0:
                    self._returncode = _winapi.GetExitCodeProcess(self._process)
                    return self._returncode
                if res != _winapi.WAIT_TIMEOUT:
                    raise OSError(f'unexpected Windows wait result: {res}')
                if deadline is not None and time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(self._argv, timeout)
        else:
            self._returncode = self._popen.wait(timeout=timeout)
            return self._returncode

    def close(self) -> None:
        if os.name == 'nt':
            if self._job is not None:
                job, self._job = self._job, None
                _winapi.CloseHandle(job)
            if self._process is not None:
                try:
                    self.wait(timeout=5)
                except Exception:
                    pass
                finally:
                    proc, self._process = self._process, None
                    _winapi.CloseHandle(proc)
        else:
            if self._popen is not None and self._popen.poll() is None:
                self.terminate()
                try:
                    self._popen.wait(timeout=5)
                except Exception:
                    try:
                        pgid = os.getpgid(self._popen.pid)
                        os.killpg(pgid, signal.SIGKILL)
                    except OSError:
                        try:
                            os.killpg(self._popen.pid, signal.SIGKILL)
                        except OSError:
                            self._popen.kill()
            if self._log_fh is not None:
                fh, self._log_fh = self._log_fh, None
                fh.close()

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
