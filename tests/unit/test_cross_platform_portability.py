"""Cross-platform portability tests for locking, crash recovery, and path safety (TASK-011A).

Imports frozen TASK-010 ``scripts/skill_evolution.py`` and ``scripts/engineering_memory.py``
strictly read-only (never edits them). Uses ``PATCHPROOF_CI_STRICT_PLATFORM_TESTS=1`` on
CI runners so unexpected platform skips fail closed instead of passing silently.
"""

from __future__ import annotations

import importlib.util
import multiprocessing
import os
import pathlib
import sys
import time
from typing import Any

import pytest

_SCRIPTS_DIR = pathlib.Path(__file__).resolve().parents[2] / "scripts"


def _load_script(module_name: str, filename: str) -> Any:
    existing = sys.modules.get(module_name)
    if existing is not None:
        return existing
    path = _SCRIPTS_DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


se = _load_script("patchproof_skill_evolution_portability", "skill_evolution.py")
em = _load_script("patchproof_engineering_memory_portability", "engineering_memory.py")


def _strict_ci() -> bool:
    return os.environ.get("PATCHPROOF_CI_STRICT_PLATFORM_TESTS") == "1"


def _hold_lock_and_signal(store_dir_str: str, ready_q: Any, release_ev: Any) -> None:
    mod = _load_script("patchproof_skill_evolution_portability", "skill_evolution.py")
    fd = mod._acquire_named_lock(pathlib.Path(store_dir_str), "portability.lock", timeout_s=5.0)
    try:
        ready_q.put("locked")
        release_ev.wait(timeout=10.0)
    finally:
        mod._release_named_lock(fd)


def _hold_lock_and_abort(store_dir_str: str, ready_conn: Any) -> None:
    mod = _load_script("patchproof_skill_evolution_portability", "skill_evolution.py")
    _ = mod._acquire_named_lock(pathlib.Path(store_dir_str), "crash.lock", timeout_s=5.0)
    ready_conn.send("locked")
    ready_conn.close()
    # Simulate abrupt crash without running finally / unlock.
    os._exit(42)


def test_cross_platform_os_file_lock_mutual_exclusion(tmp_path: pathlib.Path) -> None:
    """OS lock (LockFileEx on win32, fcntl.flock on Linux/macOS) enforces mutual exclusion."""
    store = tmp_path / "lock_store"
    store.mkdir()
    ctx = multiprocessing.get_context("spawn")
    ready_q: Any = ctx.Queue()
    release_ev: Any = ctx.Event()

    proc = ctx.Process(target=_hold_lock_and_signal, args=(str(store), ready_q, release_ev))
    proc.start()
    try:
        assert ready_q.get(timeout=10.0) == "locked"
        t0 = time.monotonic()
        with pytest.raises(RuntimeError, match="Timed out waiting for lock"):
            se._acquire_named_lock(store, "portability.lock", timeout_s=0.35)
        assert (time.monotonic() - t0) >= 0.25
    finally:
        release_ev.set()
        proc.join(timeout=10.0)
    assert proc.exitcode == 0

    fd = se._acquire_named_lock(store, "portability.lock", timeout_s=2.0)
    se._release_named_lock(fd)


def test_cross_platform_os_file_lock_released_on_abrupt_crash(tmp_path: pathlib.Path) -> None:
    """OS-level lock must automatically release when the owning process crashes via os._exit."""
    store = tmp_path / "crash_store"
    store.mkdir()
    ctx = multiprocessing.get_context("spawn")
    parent_conn, child_conn = ctx.Pipe(duplex=False)

    proc = ctx.Process(target=_hold_lock_and_abort, args=(str(store), child_conn))
    proc.start()
    child_conn.close()
    assert parent_conn.poll(10.0), "Child did not signal lock acquisition"
    assert parent_conn.recv() == "locked"
    parent_conn.close()
    proc.join(timeout=10.0)
    assert proc.exitcode == 42

    # Must reacquire cleanly without manual stale-lock deletion.
    fd = se._acquire_named_lock(store, "crash.lock", timeout_s=2.0)
    se._release_named_lock(fd)


def test_cross_platform_jsonl_trailing_newline_and_read_recovery(tmp_path: pathlib.Path) -> None:
    """Partial write lacking trailing newline is preserved while subsequent writes succeed."""
    store = tmp_path / "jsonl_store"
    store.mkdir()
    ledger = store / "cell_results.jsonl"
    ledger.write_bytes(b'{"task_id":"truncated')

    rec = se.append_cell_result_jsonl(
        store,
        {"task_id": "recovered-task", "exit_code": 0},
        allowed_root=tmp_path,
    )
    assert rec["task_id"] == "recovered-task"

    loaded = se.read_cell_results_jsonl(store, allowed_root=tmp_path)
    assert len(loaded["corrupted_lines"]) == 1
    assert len(loaded["records"]) == 1
    assert loaded["records"][0]["task_id"] == "recovered-task"


def test_cross_platform_real_dangling_symlink_rejected(tmp_path: pathlib.Path) -> None:
    """Real dangling symlink at .agents/skills must raise UnsafeInventoryPathError."""
    repo = tmp_path / "repo"
    agents = repo / ".agents"
    agents.mkdir(parents=True)
    missing_target = tmp_path / "does_not_exist"
    dangling = agents / "skills"

    try:
        dangling.symlink_to(missing_target, target_is_directory=True)
    except OSError as exc:
        if _strict_ci():
            pytest.fail(f"Symlink creation failed on strict CI runner ({sys.platform}): {exc}")
        pytest.skip(f"Symlink creation denied in this environment ({sys.platform}): {exc}")

    assert not dangling.exists()
    with pytest.raises(se.UnsafeInventoryPathError, match="Symlink/junction forbidden"):
        se.snapshot_active_inventory(repo)


def test_cross_platform_canonical_store_escape_rejected(tmp_path: pathlib.Path) -> None:
    """Canonical path validation must reject escapes across POSIX/macOS /private/var and Windows."""
    allowed = (tmp_path / "allowed").resolve()
    allowed.mkdir()
    outside = (tmp_path / "outside").resolve()
    outside.mkdir()

    with pytest.raises(ValueError, match="Storage path escape"):
        em.validate_store_dir(outside, allowed_root=allowed)
