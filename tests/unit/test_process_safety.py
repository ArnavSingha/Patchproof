"""Integration and unit tests for scripts/process_safety.py."""

from __future__ import annotations

import importlib.util
import os
import pathlib
import sys
import time
from types import ModuleType
from typing import Any

import pytest

SCRIPT_PATH = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "process_safety.py"


def _load_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("process_safety", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["process_safety"] = mod
    spec.loader.exec_module(mod)
    return mod


ps = _load_module()


def _pid_alive(pid: int) -> bool:
    """Return True if a process with the given PID is currently running."""
    if sys.platform == "win32":
        import ctypes
        import ctypes.wintypes as wt

        process_query_limited_info = 0x1000
        still_active = 259
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k32.OpenProcess.restype = wt.HANDLE
        k32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
        k32.GetExitCodeProcess.restype = wt.BOOL
        k32.CloseHandle.argtypes = [wt.HANDLE]
        k32.CloseHandle.restype = wt.BOOL
        handle = k32.OpenProcess(process_query_limited_info, False, pid)
        if not handle:
            return False
        try:
            code = wt.DWORD(0)
            if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return int(code.value) == still_active
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    if sys.platform.startswith("linux"):
        try:
            raw = pathlib.Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        except (FileNotFoundError, ProcessLookupError):
            return False
        except PermissionError:
            return True
        except OSError:
            return True
        rparen = raw.rfind(")")
        if rparen != -1:
            fields = raw[rparen + 1 :].split()
            if fields and fields[0] in {"Z", "X"}:
                return False
    return True


def _wait_pid_dead(pid: int, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.05)
    return not _pid_alive(pid)


def test_clean_exit_records_output_and_temp_dir(tmp_path: pathlib.Path) -> None:
    """Normal execution captures stdout/stderr, exits cleanly, and isolates TMP/TEMP."""
    cmd = [
        sys.executable,
        "-c",
        "import os; print('TMP=' + os.environ['TMP']); print('ok')",
    ]
    res = ps.run_contained_process(
        cmd,
        cwd=tmp_path,
        timeout_s=10.0,
        run_id="clean-run",
        attempt=0,
        temp_base_dir=tmp_path,
    )

    assert res.returncode == 0
    assert res.timed_out is False
    assert res.cleanup_status == ps.CLEANUP_CLEAN
    assert "ok" in res.stdout
    assert res.temp_dir in res.stdout
    assert pathlib.Path(res.temp_dir).is_dir()


def test_unique_temp_dirs_per_run_and_attempt(tmp_path: pathlib.Path) -> None:
    """Each run/attempt gets a distinct directory and is preserved after completion."""
    d1 = ps.create_attempt_temp_dir(run_id="r1", attempt=0, base_dir=tmp_path)
    d2 = ps.create_attempt_temp_dir(run_id="r1", attempt=0, base_dir=tmp_path)
    d3 = ps.create_attempt_temp_dir(run_id="r1", attempt=1, base_dir=tmp_path)

    assert len({d1, d2, d3}) == 3
    assert all(p.is_dir() for p in (d1, d2, d3))


def test_artifact_provenance_read_only_and_preserves_files(tmp_path: pathlib.Path) -> None:
    """Provenance records added/modified/deleted files without touching disk."""
    added = tmp_path / "unexpected.py"
    added.write_text("print('hi')\n", encoding="utf-8")
    existing = tmp_path / "existing.txt"
    existing.write_text("keep me\n", encoding="utf-8")

    before: dict[str, str | None] = {"mod.py": "aaa", "gone.py": "bbb", "existing.txt": "same"}
    after: dict[str, str | None] = {
        "mod.py": "ccc",
        "unexpected.py": "ddd",
        "existing.txt": "same",
    }

    records = ps.build_artifact_provenance(
        repo_root=tmp_path,
        before_snap=before,
        after_snap=after,
        allowed_files={"mod.py"},
        task_id="TASK-004",
        run_id="r-prov",
        attempt=1,
        model_used="test-model",
    )

    by_path = {r["path"]: r for r in records}
    assert set(by_path.keys()) == {"mod.py", "gone.py", "unexpected.py"}
    assert by_path["mod.py"]["change_type"] == "modified"
    assert by_path["mod.py"]["in_allowlist"] is True
    assert by_path["gone.py"]["change_type"] == "deleted"
    assert by_path["unexpected.py"]["change_type"] == "added"
    assert by_path["unexpected.py"]["in_allowlist"] is False
    assert by_path["unexpected.py"]["size_bytes"] == added.stat().st_size
    # Files untouched on disk.
    assert added.read_text(encoding="utf-8") == "print('hi')\n"
    assert existing.read_text(encoding="utf-8") == "keep me\n"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object integration test")
def test_windows_parent_and_grandchild_killed_within_bounded_timeout(
    tmp_path: pathlib.Path,
) -> None:
    """Real Windows test: parent spawns sleeping grandchild holding stdout open."""
    pid_file = tmp_path / "grandchild.pid"
    child_code = (
        f"import pathlib, subprocess, sys, time; "
        f"gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(gc.pid)); "
        f"print('SPAWNED', flush=True); "
        f"time.sleep(60)"
    )

    start = time.monotonic()
    res = ps.run_contained_process(
        [sys.executable, "-c", child_code],
        cwd=tmp_path,
        timeout_s=1.0,
        cleanup_timeout_s=3.0,
        run_id="win-tree",
        attempt=0,
        temp_base_dir=tmp_path,
    )
    elapsed = time.monotonic() - start

    assert res.timed_out is True
    assert res.cleanup_status == ps.CLEANUP_FORCED_KILL
    assert res.containment_mode in {ps.MODE_WIN_JOB_OBJECT, ps.MODE_WIN_TASKKILL_FALLBACK}
    if res.containment_mode != ps.MODE_WIN_JOB_OBJECT:
        assert res.containment_error is not None
    # Must complete well before the 60s child sleep (bounded cleanup!).
    assert elapsed < 10.0
    assert res.cleanup_duration_s < 5.0
    assert pid_file.is_file()
    gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
    assert _wait_pid_dead(gc_pid, timeout_s=5.0), f"Grandchild {gc_pid} survived termination!"
    # Temp directory must be preserved after timeout/failure.
    assert pathlib.Path(res.temp_dir).is_dir()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object kill-on-close test")
def test_windows_job_object_kill_on_close(tmp_path: pathlib.Path) -> None:
    """Closing a KILL_ON_JOB_CLOSE Job Object handle terminates its assigned child."""
    if sys.platform != "win32":
        raise AssertionError("Windows-only test executed on non-Windows platform")
    import ctypes
    import ctypes.wintypes as wt

    job_handle, err = ps.create_kill_on_close_job()
    if not job_handle:
        if os.environ.get("PATCHPROOF_CI_STRICT_PLATFORM_TESTS") == "1":
            pytest.fail(f"Job Object unavailable on strict CI runner: {err}")
        pytest.skip(f"Job Object unavailable in this environment: {err}")

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    proc_sleep = [sys.executable, "-c", "import time; time.sleep(60)"]
    import subprocess

    child = subprocess.Popen(proc_sleep, stdin=subprocess.DEVNULL)
    open_handle = k32.OpenProcess(0x00100101, False, child.pid)  # TERMINATE|SET_QUOTA|SYNCHRONIZE
    assert open_handle
    try:
        assign_err = ps.assign_process_to_job(job_handle, open_handle)
        if assign_err is not None:
            child.kill()
            child.wait(timeout=5)
            if os.environ.get("PATCHPROOF_CI_STRICT_PLATFORM_TESTS") == "1":
                pytest.fail(f"Nested Job Object assignment unavailable on strict CI: {assign_err}")
            pytest.skip(f"Nested Job Object assignment unavailable: {assign_err}")
    finally:
        k32.CloseHandle(wt.HANDLE(open_handle))

    # Verify child is alive while job handle is open.
    assert _pid_alive(child.pid)
    # Close job handle WITHOUT calling TerminateJobObject -> kernel kills child.
    k32.CloseHandle(wt.HANDLE(job_handle))
    assert _wait_pid_dead(child.pid, timeout_s=5.0), "Child survived job handle close!"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object fallback test")
def test_strict_mode_rejects_uncontained_fallback_on_assign_failure(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default require_containment=True must raise and never execute child uncontained."""
    marker = tmp_path / "should_not_exist.txt"

    def _fail_assign(_job: int, _proc: int) -> str:
        return "AssignProcessToJobObject failed (winerr=5)"

    monkeypatch.setattr(ps, "assign_process_to_job", _fail_assign)

    with pytest.raises(ps.ContainmentRequiredError, match="winerr=5"):
        ps.run_contained_process(
            [
                sys.executable,
                "-c",
                f"import pathlib; pathlib.Path({str(marker)!r}).write_text('ran')",
            ],
            cwd=tmp_path,
            timeout_s=5.0,
            cleanup_timeout_s=3.0,
            run_id="win-strict-assign",
            attempt=0,
            temp_base_dir=tmp_path,
        )

    assert not marker.exists(), "Suspended child must be terminated, never resumed uncontained!"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object fallback test")
def test_strict_mode_rejects_uncontained_fallback_on_job_create_failure(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default require_containment=True must raise when Job Object creation fails."""
    monkeypatch.setattr(
        ps,
        "create_kill_on_close_job",
        lambda: (0, "CreateJobObjectW failed (winerr=5)"),
    )

    with pytest.raises(ps.ContainmentRequiredError, match="winerr=5"):
        ps.run_contained_process(
            [sys.executable, "-c", "print('should-not-run')"],
            cwd=tmp_path,
            timeout_s=5.0,
            cleanup_timeout_s=3.0,
            run_id="win-strict-create",
            attempt=0,
            temp_base_dir=tmp_path,
        )


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Job Object fallback test")
def test_explicit_opt_out_permits_degraded_fallback_and_reports_accurately(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """require_containment=False allows degraded fallback and marks is_degraded=True."""

    def _fail_assign(_job: int, _proc: int) -> str:
        return "AssignProcessToJobObject failed (winerr=5)"

    monkeypatch.setattr(ps, "assign_process_to_job", _fail_assign)

    res = ps.run_contained_process(
        [sys.executable, "-c", "print('fallback-ok')"],
        cwd=tmp_path,
        timeout_s=5.0,
        cleanup_timeout_s=3.0,
        run_id="win-fallback",
        attempt=0,
        temp_base_dir=tmp_path,
        require_containment=False,
    )

    assert res.returncode == 0
    assert res.containment_mode == ps.MODE_WIN_TASKKILL_FALLBACK
    assert res.containment_guarantee == ps.GUARANTEE_DEGRADED_BEST_EFFORT
    assert res.is_degraded is True
    assert res.containment_error is not None
    assert "winerr=5" in res.containment_error


@pytest.mark.skipif(sys.platform != "win32", reason="Windows handle-whitelist test")
def test_windows_handle_list_prevents_unlisted_handle_leak(tmp_path: pathlib.Path) -> None:
    """An inheritable handle NOT in PROC_THREAD_ATTRIBUTE_HANDLE_LIST must not leak."""
    if sys.platform != "win32":
        raise AssertionError("Windows-only test executed on non-Windows platform")
    import ctypes.wintypes as wt
    import msvcrt
    import os

    secret_path = tmp_path / "secret.txt"
    secret_path.write_text("do-not-inherit\n", encoding="utf-8")
    fd = os.open(str(secret_path), os.O_RDONLY)
    try:
        raw_handle = int(msvcrt.get_osfhandle(fd))
        k32 = ps._win_kernel32()
        # Explicitly mark secret handle inheritable to prove HANDLE_LIST blocks it.
        assert k32.SetHandleInformation(wt.HANDLE(raw_handle), 1, 1)

        probe_code = (
            "import ctypes, ctypes.wintypes as wt\n"
            "INVALID = (-1073741816, 6)\n"  # STATUS_INVALID_HANDLE, ERROR_INVALID_HANDLE
            "k32 = ctypes.WinDLL('kernel32', use_last_error=True)\n"
            "k32.GetFinalPathNameByHandleW.argtypes = "
            "[wt.HANDLE, wt.LPWSTR, wt.DWORD, wt.DWORD]\n"
            "k32.GetFinalPathNameByHandleW.restype = wt.DWORD\n"
            "buf = ctypes.create_unicode_buffer(512)\n"
            "try:\n"
            f"    n = k32.GetFinalPathNameByHandleW(wt.HANDLE({raw_handle}), buf, 512, 0)\n"
            "except OSError as exc:\n"
            "    if getattr(exc, 'winerror', None) in INVALID:\n"
            "        print('BLOCKED')\n"
            "    else:\n"
            "        raise\n"
            "else:\n"
            "    print('LEAKED' if (n > 0 and 'secret.txt' in buf.value.lower()) else 'BLOCKED')\n"
        )
        res = ps.run_contained_process(
            [sys.executable, "-c", probe_code],
            cwd=tmp_path,
            timeout_s=10.0,
            run_id="win-handle-list",
            attempt=0,
            temp_base_dir=tmp_path,
        )
        assert res.returncode == 0
        assert res.stdout.strip() == "BLOCKED"
    finally:
        os.close(fd)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows kernel32 type-safety test")
def test_windows_kernel32_explicit_argtypes_and_restype() -> None:
    """Every kernel32 API used by process_safety must declare argtypes and restype."""
    k32 = ps._win_kernel32()
    required = [
        "CreateJobObjectW",
        "SetHandleInformation",
        "SetInformationJobObject",
        "AssignProcessToJobObject",
        "TerminateJobObject",
        "TerminateProcess",
        "CloseHandle",
        "ResumeThread",
        "WaitForSingleObject",
        "GetExitCodeProcess",
        "InitializeProcThreadAttributeList",
        "UpdateProcThreadAttribute",
        "DeleteProcThreadAttributeList",
        "CreateProcessW",
    ]
    for name in required:
        fn = getattr(k32, name)
        assert fn.argtypes is not None, f"{name} missing argtypes"
        if name != "DeleteProcThreadAttributeList":
            assert fn.restype is not None, f"{name} missing restype"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process-group test")
def test_posix_process_group_timeout_kills_tree(tmp_path: pathlib.Path) -> None:
    """Real POSIX test: timeout kills parent + grandchild via os.killpg."""
    pid_file = tmp_path / "grandchild.pid"
    child_code = (
        f"import pathlib, subprocess, sys, time; "
        f"gc = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(gc.pid)); "
        f"print('SPAWNED', flush=True); "
        f"time.sleep(60)"
    )

    res: Any = ps.run_contained_process(
        [sys.executable, "-c", child_code],
        cwd=tmp_path,
        timeout_s=1.0,
        cleanup_timeout_s=3.0,
        run_id="posix-tree",
        attempt=0,
        temp_base_dir=tmp_path,
    )

    assert res.timed_out is True
    assert res.containment_mode == ps.MODE_POSIX_PROCESS_GROUP
    assert res.cleanup_status == ps.CLEANUP_FORCED_KILL
    gc_pid = int(pid_file.read_text(encoding="utf-8").strip())
    assert _wait_pid_dead(gc_pid, timeout_s=5.0)
