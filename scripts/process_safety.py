#!/usr/bin/env python3
"""Process-tree lifecycle safety, temp-dir isolation, and artifact provenance.

NOTE — Monitoring vs. Write Prevention:
  - Windows Job Objects and POSIX process groups isolate **process lifetime**
    (atomic tree termination and automatic cleanup on abrupt close). They do
    NOT restrict filesystem writes, network access, or credential reads.
  - Per-attempt TMP/TEMP directories steer well-behaved tools away from the
    repository root; they do NOT enforce write boundaries.
  - SHA-256 allowlist / artifact provenance records are **post-hoc detection
    only**, never write prevention or a security sandbox.
  - True write prevention requires an isolated container (e.g. Docker with
    --network none, unprivileged UID, read-only host mounts, and resource caps).
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import IO, Any

DEFAULT_CLEANUP_TIMEOUT_S = 5.0
MIN_CLEANUP_TIMEOUT_S = 1.0
MAX_CLEANUP_TIMEOUT_S = 15.0

MODE_WIN_JOB_OBJECT = "windows_job_object"
MODE_WIN_TASKKILL_FALLBACK = "windows_taskkill_fallback"
MODE_POSIX_PROCESS_GROUP = "posix_process_group"
MODE_UNCONTAINED_FALLBACK = "uncontained_fallback"

CLEANUP_CLEAN = "clean"
CLEANUP_FORCED_KILL = "forced_kill"
CLEANUP_TIMEOUT = "cleanup_timeout"

GUARANTEE_KERNEL_TREE = "kernel_process_tree"
GUARANTEE_KERNEL_GROUP = "kernel_process_group"
GUARANTEE_DEGRADED_BEST_EFFORT = "degraded_best_effort"
GUARANTEE_UNCONTAINED = "uncontained"

CONTAINMENT_GUARANTEES: dict[str, str] = {
    MODE_WIN_JOB_OBJECT: GUARANTEE_KERNEL_TREE,
    MODE_POSIX_PROCESS_GROUP: GUARANTEE_KERNEL_GROUP,
    MODE_WIN_TASKKILL_FALLBACK: GUARANTEE_DEGRADED_BEST_EFFORT,
    MODE_UNCONTAINED_FALLBACK: GUARANTEE_UNCONTAINED,
}


class ContainmentRequiredError(RuntimeError):
    """Raised when require_containment=True and kernel containment is unavailable."""

    def __init__(self, message: str, *, containment_mode: str, containment_error: str) -> None:
        super().__init__(message)
        self.containment_mode = containment_mode
        self.containment_error = containment_error


@dataclass(frozen=True)
class ProcessRunResult:
    """Structured result of running a subprocess under bounded tree containment."""

    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool
    containment_mode: str
    containment_guarantee: str
    is_degraded: bool
    containment_error: str | None
    cleanup_status: str
    cleanup_duration_s: float
    temp_dir: str


def _clamp_cleanup_timeout(value: float) -> float:
    return max(MIN_CLEANUP_TIMEOUT_S, min(float(value), MAX_CLEANUP_TIMEOUT_S))


def create_attempt_temp_dir(
    *,
    run_id: str,
    attempt: int,
    base_dir: pathlib.Path | None = None,
) -> pathlib.Path:
    """Create a unique per-run, per-attempt temp directory outside the repo root.

    Directories are intentionally NOT auto-deleted on failure so logs and
    partial evidence remain inspectable.
    """
    root = base_dir if base_dir is not None else pathlib.Path(tempfile.gettempdir())
    safe_run_id = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in run_id)
    unique = uuid.uuid4().hex[:8]
    attempt_dir = root / "patchproof-runs" / safe_run_id / f"attempt_{attempt}_{unique}"
    attempt_dir.mkdir(parents=True, exist_ok=True)
    return attempt_dir


def build_child_env(
    temp_dir: pathlib.Path,
    base_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Return a child environment dict with TMP/TEMP/TMPDIR directed to temp_dir."""
    env = dict(os.environ if base_env is None else base_env)
    temp_str = str(temp_dir)
    env["TMP"] = temp_str
    env["TEMP"] = temp_str
    env["TMPDIR"] = temp_str
    return env


def build_artifact_provenance(
    *,
    repo_root: pathlib.Path,
    before_snap: dict[str, str | None],
    after_snap: dict[str, str | None],
    allowed_files: set[str],
    task_id: str,
    run_id: str,
    attempt: int,
    model_used: str | None,
) -> list[dict[str, Any]]:
    """Build strictly read-only post-hoc provenance records for changed files.

    Never creates, modifies, moves, or deletes any repository file.
    """
    timestamp = datetime.now(UTC).isoformat()
    records: list[dict[str, Any]] = []
    all_paths = sorted(set(before_snap.keys()) | set(after_snap.keys()))
    for rel_path in all_paths:
        in_before = rel_path in before_snap
        in_after = rel_path in after_snap
        sha_before = before_snap.get(rel_path)
        sha_after = after_snap.get(rel_path)
        if in_before == in_after and sha_before == sha_after:
            continue

        if not in_before and in_after:
            change_type = "added"
        elif in_before and not in_after:
            change_type = "deleted"
        else:
            change_type = "modified"

        full_path = repo_root / rel_path
        size_bytes: int | None = full_path.stat().st_size if full_path.is_file() else None
        records.append(
            {
                "path": rel_path,
                "change_type": change_type,
                "in_allowlist": rel_path in allowed_files,
                "sha256_before": sha_before,
                "sha256_after": sha_after,
                "size_bytes": size_bytes,
                "task_id": task_id,
                "run_id": run_id,
                "attempt": attempt,
                "model_used": model_used,
                "recorded_at_utc": timestamp,
            }
        )
    return records


def _drain_stream(stream: IO[bytes] | None, sink: list[bytes]) -> None:
    """Read raw bytes from a pipe until EOF or forced close."""
    if stream is None:
        return
    try:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
            sink.append(chunk)
    except (OSError, ValueError):
        pass


def _close_quietly(stream: IO[bytes] | None) -> None:
    if stream is None:
        return
    try:
        stream.close()
    except OSError:
        pass


def _decode_chunks(chunks: list[bytes]) -> str:
    return b"".join(chunks).decode("utf-8", errors="replace")


def _taskkill_tree(pid: int, timeout_s: float) -> str | None:
    """Fallback Windows process-tree termination using taskkill /T /F."""
    try:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            shell=False,
            timeout=max(1.0, timeout_s),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"taskkill failed for pid={pid}: {exc}"
    return None


# ---------------------------------------------------------------------------
# Windows Job Object implementation (kernel32 via ctypes, use_last_error=True)
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    import ctypes
    import ctypes.wintypes as _wt
    import msvcrt as _msvcrt

    _HANDLE_FLAG_INHERIT = 0x00000001
    _CREATE_SUSPENDED = 0x00000004
    _CREATE_UNICODE_ENVIRONMENT = 0x00000400
    _EXTENDED_STARTUPINFO_PRESENT = 0x00080000
    _PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    _STARTF_USESTDHANDLES = 0x00000100
    _WAIT_OBJECT_0 = 0x00000000
    _WAIT_TIMEOUT = 0x00000102
    _INFINITE = 0xFFFFFFFF

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", _wt.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", _wt.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", _wt.DWORD),
            ("SchedulingClass", _wt.DWORD),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION_STRUCT(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class _STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", _wt.DWORD),
            ("lpReserved", _wt.LPWSTR),
            ("lpDesktop", _wt.LPWSTR),
            ("lpTitle", _wt.LPWSTR),
            ("dwX", _wt.DWORD),
            ("dwY", _wt.DWORD),
            ("dwXSize", _wt.DWORD),
            ("dwYSize", _wt.DWORD),
            ("dwXCountChars", _wt.DWORD),
            ("dwYCountChars", _wt.DWORD),
            ("dwFillAttribute", _wt.DWORD),
            ("dwFlags", _wt.DWORD),
            ("wShowWindow", _wt.WORD),
            ("cbReserved2", _wt.WORD),
            ("lpReserved2", ctypes.c_void_p),
            ("hStdInput", _wt.HANDLE),
            ("hStdOutput", _wt.HANDLE),
            ("hStdError", _wt.HANDLE),
        ]

    class _STARTUPINFOEXW(ctypes.Structure):
        _fields_ = [
            ("StartupInfo", _STARTUPINFOW),
            ("lpAttributeList", ctypes.c_void_p),
        ]

    class _PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("hProcess", _wt.HANDLE),
            ("hThread", _wt.HANDLE),
            ("dwProcessId", _wt.DWORD),
            ("dwThreadId", _wt.DWORD),
        ]

    _KERNEL32_CACHE: Any = None

    def _win_kernel32() -> Any:
        """Return kernel32 WinDLL with explicit 64-bit-safe argtypes and restype."""
        global _KERNEL32_CACHE
        if _KERNEL32_CACHE is not None:
            return _KERNEL32_CACHE

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, _wt.LPCWSTR]
        k32.CreateJobObjectW.restype = _wt.HANDLE

        k32.SetHandleInformation.argtypes = [_wt.HANDLE, _wt.DWORD, _wt.DWORD]
        k32.SetHandleInformation.restype = _wt.BOOL

        k32.SetInformationJobObject.argtypes = [
            _wt.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            _wt.DWORD,
        ]
        k32.SetInformationJobObject.restype = _wt.BOOL

        k32.AssignProcessToJobObject.argtypes = [_wt.HANDLE, _wt.HANDLE]
        k32.AssignProcessToJobObject.restype = _wt.BOOL

        k32.TerminateJobObject.argtypes = [_wt.HANDLE, _wt.UINT]
        k32.TerminateJobObject.restype = _wt.BOOL

        k32.TerminateProcess.argtypes = [_wt.HANDLE, _wt.UINT]
        k32.TerminateProcess.restype = _wt.BOOL

        k32.CloseHandle.argtypes = [_wt.HANDLE]
        k32.CloseHandle.restype = _wt.BOOL

        k32.ResumeThread.argtypes = [_wt.HANDLE]
        k32.ResumeThread.restype = _wt.DWORD

        k32.WaitForSingleObject.argtypes = [_wt.HANDLE, _wt.DWORD]
        k32.WaitForSingleObject.restype = _wt.DWORD

        k32.GetExitCodeProcess.argtypes = [_wt.HANDLE, ctypes.POINTER(_wt.DWORD)]
        k32.GetExitCodeProcess.restype = _wt.BOOL

        k32.InitializeProcThreadAttributeList.argtypes = [
            ctypes.c_void_p,
            _wt.DWORD,
            _wt.DWORD,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        k32.InitializeProcThreadAttributeList.restype = _wt.BOOL

        k32.UpdateProcThreadAttribute.argtypes = [
            ctypes.c_void_p,
            _wt.DWORD,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        k32.UpdateProcThreadAttribute.restype = _wt.BOOL

        k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
        k32.DeleteProcThreadAttributeList.restype = None

        k32.CreateProcessW.argtypes = [
            _wt.LPCWSTR,
            _wt.LPWSTR,
            ctypes.c_void_p,
            ctypes.c_void_p,
            _wt.BOOL,
            _wt.DWORD,
            ctypes.c_void_p,
            _wt.LPCWSTR,
            ctypes.c_void_p,
            ctypes.POINTER(_PROCESS_INFORMATION),
        ]
        k32.CreateProcessW.restype = _wt.BOOL

        _KERNEL32_CACHE = k32
        return k32

    def create_kill_on_close_job() -> tuple[int, str | None]:
        """Create a non-inheritable Job Object with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE.

        Returns (job_handle_int, error_or_none). On failure job_handle_int is 0.
        """
        k32 = _win_kernel32()
        job = k32.CreateJobObjectW(None, None)
        if not job:
            err = ctypes.get_last_error()
            return 0, f"CreateJobObjectW failed (winerr={err})"

        if not k32.SetHandleInformation(
            _wt.HANDLE(job), _HANDLE_FLAG_INHERIT, 0
        ):
            err = ctypes.get_last_error()
            k32.CloseHandle(_wt.HANDLE(job))
            return 0, f"SetHandleInformation(job, non-inherit) failed (winerr={err})"

        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION_STRUCT()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = k32.SetInformationJobObject(
            _wt.HANDLE(job),
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            err = ctypes.get_last_error()
            k32.CloseHandle(_wt.HANDLE(job))
            return 0, f"SetInformationJobObject(KILL_ON_JOB_CLOSE) failed (winerr={err})"

        return int(job), None

    def assign_process_to_job(job_handle: int, process_handle: int) -> str | None:
        """Assign a Windows process handle to a Job Object. Returns error or None."""
        k32 = _win_kernel32()
        if not k32.AssignProcessToJobObject(_wt.HANDLE(job_handle), _wt.HANDLE(process_handle)):
            err = ctypes.get_last_error()
            return f"AssignProcessToJobObject failed (winerr={err})"
        return None

    def terminate_and_close_job(job_handle: int, exit_code: int = 1) -> None:
        """Terminate all processes in the Job Object and close its handle."""
        k32 = _win_kernel32()
        if job_handle:
            k32.TerminateJobObject(_wt.HANDLE(job_handle), exit_code)
            k32.CloseHandle(_wt.HANDLE(job_handle))

    def _build_env_block(env: dict[str, str]) -> ctypes.Array[ctypes.c_wchar]:
        items = [f"{k}={v}" for k, v in sorted(env.items())]
        return ctypes.create_unicode_buffer("\0".join(items) + "\0\0")

    def _run_windows(
        cmd: list[str],
        *,
        cwd: pathlib.Path,
        env: dict[str, str],
        timeout_s: float,
        cleanup_timeout_s: float,
        temp_dir: pathlib.Path,
        require_containment: bool,
    ) -> ProcessRunResult:
        k32 = _win_kernel32()
        job_handle, job_err = create_kill_on_close_job()
        containment_mode = MODE_WIN_JOB_OBJECT if job_handle else MODE_WIN_TASKKILL_FALLBACK
        containment_error = job_err

        if not job_handle and require_containment:
            raise ContainmentRequiredError(
                f"Strict containment required but Job Object creation failed: {job_err}",
                containment_mode=MODE_WIN_TASKKILL_FALLBACK,
                containment_error=job_err or "CreateJobObjectW failed",
            )

        out_r, out_w = os.pipe()
        err_r, err_w = os.pipe()
        nul_fd = os.open(os.devnull, os.O_RDONLY)

        h_out_r = _wt.HANDLE(_msvcrt.get_osfhandle(out_r))
        h_err_r = _wt.HANDLE(_msvcrt.get_osfhandle(err_r))
        h_out_w = _wt.HANDLE(_msvcrt.get_osfhandle(out_w))
        h_err_w = _wt.HANDLE(_msvcrt.get_osfhandle(err_w))
        h_nul = _wt.HANDLE(_msvcrt.get_osfhandle(nul_fd))

        k32.SetHandleInformation(h_out_r, _HANDLE_FLAG_INHERIT, 0)
        k32.SetHandleInformation(h_err_r, _HANDLE_FLAG_INHERIT, 0)
        k32.SetHandleInformation(h_out_w, _HANDLE_FLAG_INHERIT, _HANDLE_FLAG_INHERIT)
        k32.SetHandleInformation(h_err_w, _HANDLE_FLAG_INHERIT, _HANDLE_FLAG_INHERIT)
        k32.SetHandleInformation(h_nul, _HANDLE_FLAG_INHERIT, _HANDLE_FLAG_INHERIT)

        # Explicitly whitelist ONLY the 3 stdio handles via PROC_THREAD_ATTRIBUTE_HANDLE_LIST.
        inherit_list = (_wt.HANDLE * 3)(h_nul, h_out_w, h_err_w)
        attr_size = ctypes.c_size_t(0)
        k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(attr_size))
        attr_buf = ctypes.create_string_buffer(attr_size.value)
        attr_initialized = False

        proc_info = _PROCESS_INFORMATION()
        created = 0
        create_err = 0
        try:
            if not k32.InitializeProcThreadAttributeList(
                attr_buf, 1, 0, ctypes.byref(attr_size)
            ):
                raise OSError(
                    f"InitializeProcThreadAttributeList failed (winerr={ctypes.get_last_error()})"
                )
            attr_initialized = True
            if not k32.UpdateProcThreadAttribute(
                attr_buf,
                0,
                _PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                inherit_list,
                ctypes.sizeof(inherit_list),
                None,
                None,
            ):
                raise OSError(
                    f"UpdateProcThreadAttribute failed (winerr={ctypes.get_last_error()})"
                )

            startup_ex = _STARTUPINFOEXW()
            startup_ex.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
            startup_ex.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
            startup_ex.StartupInfo.hStdInput = h_nul
            startup_ex.StartupInfo.hStdOutput = h_out_w
            startup_ex.StartupInfo.hStdError = h_err_w
            startup_ex.lpAttributeList = ctypes.cast(attr_buf, ctypes.c_void_p)

            cmd_line = subprocess.list2cmdline(cmd)
            env_block = _build_env_block(env)

            created = int(
                k32.CreateProcessW(
                    None,
                    ctypes.create_unicode_buffer(cmd_line),
                    None,
                    None,
                    True,  # Strictly limited to inherit_list via PROC_THREAD_ATTRIBUTE_HANDLE_LIST.
                    _CREATE_SUSPENDED
                    | _CREATE_UNICODE_ENVIRONMENT
                    | _EXTENDED_STARTUPINFO_PRESENT,
                    env_block,
                    str(cwd),
                    ctypes.byref(startup_ex),
                    ctypes.byref(proc_info),
                )
            )
            if not created:
                create_err = ctypes.get_last_error()
        except Exception:
            os.close(out_r)
            os.close(err_r)
            if job_handle:
                k32.CloseHandle(_wt.HANDLE(job_handle))
            raise
        finally:
            if attr_initialized:
                k32.DeleteProcThreadAttributeList(attr_buf)
            os.close(out_w)
            os.close(err_w)
            os.close(nul_fd)

        if not created:
            os.close(out_r)
            os.close(err_r)
            if job_handle:
                k32.CloseHandle(_wt.HANDLE(job_handle))
            raise OSError(f"CreateProcessW failed (winerr={create_err})")

        h_process = int(proc_info.hProcess)
        h_thread = int(proc_info.hThread)
        pid = int(proc_info.dwProcessId)

        out_stream = os.fdopen(out_r, "rb")
        err_stream = os.fdopen(err_r, "rb")
        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []
        t_out = threading.Thread(target=_drain_stream, args=(out_stream, out_chunks), daemon=True)
        t_err = threading.Thread(target=_drain_stream, args=(err_stream, err_chunks), daemon=True)

        timed_out = False
        cleanup_status = CLEANUP_CLEAN
        cleanup_start = 0.0
        cleanup_duration = 0.0
        returncode: int | None = None

        try:
            # Assign BEFORE resuming the primary thread to eliminate spawn races.
            if job_handle:
                assign_err = assign_process_to_job(job_handle, h_process)
                if assign_err is not None:
                    k32.CloseHandle(_wt.HANDLE(job_handle))
                    job_handle = 0
                    if require_containment:
                        # Kill the still-suspended process so it never executes uncontained.
                        k32.TerminateProcess(_wt.HANDLE(h_process), 1)
                        _close_quietly(out_stream)
                        _close_quietly(err_stream)
                        k32.CloseHandle(_wt.HANDLE(h_process))
                        raise ContainmentRequiredError(
                            f"Strict containment required but Job Object assignment failed: "
                            f"{assign_err}",
                            containment_mode=MODE_WIN_TASKKILL_FALLBACK,
                            containment_error=assign_err,
                        )
                    containment_mode = MODE_WIN_TASKKILL_FALLBACK
                    containment_error = assign_err

            # Start pipe readers and resume primary thread.
            t_out.start()
            t_err.start()
            k32.ResumeThread(_wt.HANDLE(h_thread))
        finally:
            # Always release primary thread handle once resumed/assigned.
            k32.CloseHandle(_wt.HANDLE(h_thread))

        try:
            timeout_ms = int(max(1.0, timeout_s) * 1000)
            wait_res = k32.WaitForSingleObject(_wt.HANDLE(h_process), timeout_ms)
            if wait_res == _WAIT_TIMEOUT:
                timed_out = True
                cleanup_start = time.monotonic()
                if job_handle:
                    k32.TerminateJobObject(_wt.HANDLE(job_handle), 1)
                else:
                    _taskkill_tree(pid, cleanup_timeout_s)
                cleanup_ms = int(cleanup_timeout_s * 1000)
                post_wait = k32.WaitForSingleObject(_wt.HANDLE(h_process), cleanup_ms)
                cleanup_status = (
                    CLEANUP_FORCED_KILL if post_wait == _WAIT_OBJECT_0 else CLEANUP_TIMEOUT
                )
            elif wait_res == _WAIT_OBJECT_0:
                exit_code = _wt.DWORD(0)
                if k32.GetExitCodeProcess(_wt.HANDLE(h_process), ctypes.byref(exit_code)):
                    returncode = int(exit_code.value)

            # Bounded pipe drain so lingering descendants cannot hang forever.
            join_budget = cleanup_timeout_s if timed_out else min(cleanup_timeout_s, 2.0)
            deadline = time.monotonic() + join_budget
            for reader in (t_out, t_err):
                remaining = max(0.0, deadline - time.monotonic())
                reader.join(timeout=remaining)
            if t_out.is_alive() or t_err.is_alive():
                _close_quietly(out_stream)
                _close_quietly(err_stream)
                if not timed_out:
                    cleanup_status = CLEANUP_TIMEOUT
            if timed_out:
                cleanup_duration = time.monotonic() - cleanup_start
        finally:
            _close_quietly(out_stream)
            _close_quietly(err_stream)
            k32.CloseHandle(_wt.HANDLE(h_process))
            if job_handle:
                k32.CloseHandle(_wt.HANDLE(job_handle))

        guarantee = CONTAINMENT_GUARANTEES[containment_mode]
        is_degraded = containment_mode not in {MODE_WIN_JOB_OBJECT, MODE_POSIX_PROCESS_GROUP}
        return ProcessRunResult(
            returncode=returncode,
            stdout=_decode_chunks(out_chunks),
            stderr=_decode_chunks(err_chunks),
            timed_out=timed_out,
            containment_mode=containment_mode,
            containment_guarantee=guarantee,
            is_degraded=is_degraded,
            containment_error=containment_error,
            cleanup_status=cleanup_status,
            cleanup_duration_s=cleanup_duration,
            temp_dir=str(temp_dir),
        )


def _run_posix(
    cmd: list[str],
    *,
    cwd: pathlib.Path,
    env: dict[str, str],
    timeout_s: float,
    cleanup_timeout_s: float,
    temp_dir: pathlib.Path,
) -> ProcessRunResult:
    """POSIX process-group runner using start_new_session=True + os.killpg."""
    import signal

    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        shell=False,
        start_new_session=True,
    )
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    t_out = threading.Thread(target=_drain_stream, args=(proc.stdout, out_chunks), daemon=True)
    t_err = threading.Thread(target=_drain_stream, args=(proc.stderr, err_chunks), daemon=True)
    t_out.start()
    t_err.start()

    timed_out = False
    cleanup_status = CLEANUP_CLEAN
    cleanup_start = 0.0
    cleanup_duration = 0.0
    returncode: int | None = None

    try:
        returncode = proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        cleanup_start = time.monotonic()
        try:
            if sys.platform != "win32":
                pgid = os.getpgid(proc.pid)
                os.killpg(pgid, signal.SIGKILL)
            else:
                proc.kill()
        except OSError:
            proc.kill()
        try:
            proc.wait(timeout=cleanup_timeout_s)
            cleanup_status = CLEANUP_FORCED_KILL
        except subprocess.TimeoutExpired:
            cleanup_status = CLEANUP_TIMEOUT
    finally:
        join_budget = cleanup_timeout_s if timed_out else min(cleanup_timeout_s, 2.0)
        deadline = time.monotonic() + join_budget
        for reader in (t_out, t_err):
            remaining = max(0.0, deadline - time.monotonic())
            reader.join(timeout=remaining)
        if t_out.is_alive() or t_err.is_alive():
            _close_quietly(proc.stdout)
            _close_quietly(proc.stderr)
            if not timed_out:
                cleanup_status = CLEANUP_TIMEOUT
        _close_quietly(proc.stdout)
        _close_quietly(proc.stderr)
        if timed_out:
            cleanup_duration = time.monotonic() - cleanup_start

    return ProcessRunResult(
        returncode=returncode,
        stdout=_decode_chunks(out_chunks),
        stderr=_decode_chunks(err_chunks),
        timed_out=timed_out,
        containment_mode=MODE_POSIX_PROCESS_GROUP,
        containment_guarantee=GUARANTEE_KERNEL_GROUP,
        is_degraded=False,
        containment_error=None,
        cleanup_status=cleanup_status,
        cleanup_duration_s=cleanup_duration,
        temp_dir=str(temp_dir),
    )


def run_contained_process(
    cmd: list[str],
    *,
    cwd: pathlib.Path,
    timeout_s: float,
    cleanup_timeout_s: float = DEFAULT_CLEANUP_TIMEOUT_S,
    run_id: str | None = None,
    attempt: int = 0,
    temp_base_dir: pathlib.Path | None = None,
    base_env: dict[str, str] | None = None,
    require_containment: bool = True,
) -> ProcessRunResult:
    """Execute cmd with bounded process-tree containment and isolated temp dir.

    With require_containment=True (default), refuses degraded best-effort or
    uncontained fallback modes by raising ContainmentRequiredError.
    """
    clamped_cleanup = _clamp_cleanup_timeout(cleanup_timeout_s)
    rid = run_id if run_id is not None else f"run-{uuid.uuid4().hex[:8]}"
    temp_dir = create_attempt_temp_dir(run_id=rid, attempt=attempt, base_dir=temp_base_dir)
    env = build_child_env(temp_dir, base_env=base_env)

    if sys.platform == "win32":
        return _run_windows(
            cmd,
            cwd=cwd,
            env=env,
            timeout_s=timeout_s,
            cleanup_timeout_s=clamped_cleanup,
            temp_dir=temp_dir,
            require_containment=require_containment,
        )
    return _run_posix(
        cmd,
        cwd=cwd,
        env=env,
        timeout_s=timeout_s,
        cleanup_timeout_s=clamped_cleanup,
        temp_dir=temp_dir,
    )
