"""Unit and concurrency tests for scripts/engineering_memory.py (TASK-007 Phase 1)."""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import subprocess
import sys
from types import ModuleType

import pytest

SCRIPT_PATH = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "engineering_memory.py"


def _load_mod() -> ModuleType:
    spec = importlib.util.spec_from_file_location("engineering_memory", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["engineering_memory"] = mod
    spec.loader.exec_module(mod)
    return mod


em = _load_mod()
_VALID_SHA = "a" * 64


def _add_verified(
    store: em.EngineeringMemoryStore,  # type: ignore[name-defined]
    *,
    summary: str = "Use Job Object with HANDLE_LIST",
    task_id: str = "TASK-004",
    run_id: str = "run-1",
    ts: str = "2026-01-01T00:00:00+00:00",
) -> dict[str, object]:
    res: dict[str, object] = store.add_entry(
        entry_type="verified_pattern",
        task_id=task_id,
        task_category="security_or_infra",
        complexity_tier="L",
        summary=summary,
        source_run_ids=[run_id],
        source_sha256s=[_VALID_SHA],
        independent_verification=True,
        invalid_self_review=False,
        evaluator_version="1.1.0",
        metric_definition_version="1.1.0",
        ingested_at_utc=ts,
    )
    return res


def test_canonical_hash_determinism_and_duplicate_ingestion(tmp_path: pathlib.Path) -> None:
    store = em.EngineeringMemoryStore(tmp_path / "mem")
    r1 = _add_verified(store, ts="2026-01-01T00:00:00+00:00")
    r2 = _add_verified(store, ts="2026-12-31T23:59:59+00:00")

    assert r1["status"] == "appended"
    assert r2["status"] == "duplicate"
    assert r1["entry_id"] == r2["entry_id"]


def test_invalid_evidence_and_self_review_rejected(tmp_path: pathlib.Path) -> None:
    store = em.EngineeringMemoryStore(tmp_path / "mem")
    prose = store.add_entry(
        entry_type="verified_pattern",
        task_id="t1",
        task_category="docs",
        complexity_tier="S",
        summary="Trust me it passed",
        source_run_ids=["r1"],
        source_sha256s=[_VALID_SHA],
        independent_verification=True,
        evaluator_version="1.1.0",
        metric_definition_version="1.1.0",
        is_agent_prose_claim=True,
    )
    assert prose["knowledge_tier"] == "rejected_claim"

    self_rev = store.add_entry(
        entry_type="verified_pattern",
        task_id="t2",
        task_category="docs",
        complexity_tier="S",
        summary="Approved my own patch",
        source_run_ids=["r2"],
        source_sha256s=[_VALID_SHA],
        independent_verification=True,
        invalid_self_review=True,
        evaluator_version="1.1.0",
        metric_definition_version="1.1.0",
    )
    assert self_rev["knowledge_tier"] == "rejected_claim"

    missing_ev = store.add_entry(
        entry_type="verified_pattern",
        task_id="t3",
        task_category="code",
        complexity_tier="M",
        summary="Observed without evaluator",
        source_run_ids=["r3"],
        source_sha256s=[],
        independent_verification=False,
    )
    assert missing_ev["knowledge_tier"] == "unverified_observation"


def test_append_only_supersession_and_retraction_preserve_history(tmp_path: pathlib.Path) -> None:
    store = em.EngineeringMemoryStore(tmp_path / "mem")
    v1 = _add_verified(store, summary="Pattern v1")
    v2 = _add_verified(store, summary="Pattern v2")
    assert v1["entry_id"] != v2["entry_id"]

    store.supersede_entry(
        target_entry_id=str(v1["entry_id"]),
        new_entry_id=str(v2["entry_id"]),
        reason="improved pattern",
    )
    store.retract_entry(
        target_entry_id=str(v2["entry_id"]),
        reason="found edge case",
    )

    # All 4 immutable events remain in JSONL.
    events, corrupted = store.read_events()
    assert len(events) == 4
    assert corrupted == []

    all_entries = store.query_entries(include_historical=True)
    by_id = {e["entry_id"]: e for e in all_entries}
    assert by_id[v1["entry_id"]]["status"] == "superseded"
    assert by_id[v1["entry_id"]]["superseded_by"] == v2["entry_id"]
    assert by_id[v2["entry_id"]]["status"] == "retracted"
    assert by_id[v2["entry_id"]]["retraction_reason"] == "found edge case"
    assert store.query_entries(include_historical=False) == []


def test_corrupted_jsonl_lines_reported_without_discarding_valid(tmp_path: pathlib.Path) -> None:
    store = em.EngineeringMemoryStore(tmp_path / "mem")
    _add_verified(store, summary="valid first entry")
    # Simulate truncated/interrupted write appended to JSONL.
    with store.events_path.open("a", encoding="utf-8") as fh:
        fh.write('{"event_type": "entry_added", "broken\n')

    snap = store.replay()
    assert len(snap.entries) == 1
    assert len(snap.corrupted_lines) == 1


def test_concurrent_writer_blocked_and_recovers_after_kill(tmp_path: pathlib.Path) -> None:
    store_dir = tmp_path / "mem_lock"
    store_dir.mkdir()
    holder_code = (
        f"import importlib.util, sys, time\n"
        f"spec = importlib.util.spec_from_file_location('em', {str(SCRIPT_PATH)!r})\n"
        f"m = importlib.util.module_from_spec(spec)\n"
        f"sys.modules['em'] = m\n"
        f"spec.loader.exec_module(m)\n"
        f"fd = m._acquire_store_lock(m.pathlib.Path({str(store_dir)!r}))\n"
        f"print('LOCKED', flush=True)\n"
        f"time.sleep(30)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_code],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == "LOCKED"
        store = em.EngineeringMemoryStore(store_dir)
        with pytest.raises(ValueError, match="Concurrent memory store lock held"):
            _add_verified(store, summary="should block")
    finally:
        proc.kill()
        proc.wait(timeout=5)

    # After abrupt termination, lock is released by OS kernel and write succeeds.
    store = em.EngineeringMemoryStore(store_dir)
    res = _add_verified(store, summary="recovered after kill")
    assert res["status"] == "appended"


def test_storage_path_validation_and_secret_redaction(tmp_path: pathlib.Path) -> None:
    with pytest.raises(ValueError, match="Path traversal"):
        em.validate_store_dir(str(tmp_path / ".." / "escape"))
    with pytest.raises(ValueError, match="forbidden directory"):
        em.validate_store_dir(tmp_path / "scripts")
    with pytest.raises(ValueError, match="forbidden directory"):
        em.validate_store_dir(tmp_path / ".agents")

    redacted = em.redact_secrets("API_KEY=supersecret123 sk-1234567890abcdef Bearer abcdefghijkl12")
    assert "supersecret123" not in redacted
    assert "sk-1234567890abcdef" not in redacted
    assert "abcdefghijkl12" not in redacted


def test_deterministic_retrieval_and_read_only_behavior(tmp_path: pathlib.Path) -> None:
    store = em.EngineeringMemoryStore(tmp_path / "mem_ro")
    _add_verified(store, summary="Entry B", run_id="r2")
    _add_verified(store, summary="Entry A", run_id="r1")
    before_bytes = store.events_path.read_bytes()

    q1 = store.query_entries()
    q2 = store.query_entries()
    assert q1 == q2
    assert [e["entry_id"] for e in q1] == sorted(e["entry_id"] for e in q1)
    assert store.events_path.read_bytes() == before_bytes


def test_failure_intelligence_separates_infra_from_model_and_clusters() -> None:
    records = [
        {"run_id": "r1", "exit_code": 6, "failure_reason": "containment_unavailable",
         "error_tail": "winerr=5", "task_category": "infra"},
        {"run_id": "r2", "exit_code": 6, "failure_reason": "containment_unavailable",
         "error_tail": "winerr=5", "task_category": "infra"},
        {"run_id": "r3", "exit_code": 3, "failure_reason": "quota_exhausted",
         "error_tail": "HTTP 429", "task_category": "code"},
        {"run_id": "r4", "exit_code": 5, "failure_reason": "allowlist_violation",
         "error_tail": "", "task_category": "code"},
        {"run_id": "r5", "exit_code": 1, "failure_reason": "verification_failed",
         "error_tail": "pytest failed", "task_category": "code"},
    ]
    clusters = em.cluster_failures(records)
    assert clusters[0]["failure_class"] == "infrastructure_error"
    assert clusters[0]["occurrence_count"] == 2
    classes = {c["failure_class"] for c in clusters}
    assert {"infrastructure_error", "quota_or_rate_limit", "boundary_violation",
            "verification_failure"}.issubset(classes)


def test_cluster_train_holdout_split_no_leakage_and_advisory_governance() -> None:
    split = em.split_train_holdout_by_cluster(["c1", "c2", "c3", "c4", "c1", "c2"])
    assert set(split["train_clusters"]).isdisjoint(set(split["holdout_clusters"]))
    assert set(split["train_clusters"]) | set(split["holdout_clusters"]) == {"c1", "c2", "c3", "c4"}

    insufficient = em.advise_delegation(
        [{"task_category": "docs", "complexity_tier": "S", "unique_clusters": 2,
          "final_verified_success_rate": 1.0, "model_used": "m1"}],
        target_category="docs",
        target_complexity="S",
    )
    assert insufficient["recommendation"] == "insufficient_evidence"
    assert insufficient["causal_claim"] is False

    prop = em.create_proposal(
        proposal_kind="skill_revision",
        target_artifact="prepare-opencode-task",
        rationale="Add timeout guidance",
        evidence_entry_ids=["abc"],
    )
    assert prop["status"] == "DRAFT_PROPOSAL"
    assert prop["auto_promoted"] is False
    with pytest.raises(ValueError, match="cannot self-approve"):
        em.create_proposal(
            proposal_kind="skill_revision",
            target_artifact="x",
            rationale="cheat",
            evidence_entry_ids=["abc"],
            status="APPROVED",
        )


def test_conflicting_event_replay_safety(tmp_path: pathlib.Path) -> None:
    """Verify conflicting entry_id payload is rejected safely."""
    store = em.EngineeringMemoryStore(tmp_path / "mem_conflict")
    # Manually write an event with a mismatched entry_id to test conflict guard.
    bad_event = {
        "event_type": "entry_added",
        "entry_id": em.compute_content_id(
            {
                "schema_version": em.STORE_SCHEMA_VERSION,
                "entry_type": "verified_pattern",
                "task_id": "TASK-X",
                "task_category": "security_or_infra",
                "complexity_tier": "L",
                "summary": "original",
                "root_cause": None,
                "source_run_ids": ["r1"],
                "source_sha256s": [_VALID_SHA],
                "knowledge_tier": "verified_knowledge",
                "validation_reasons": [],
                "evaluator_version": "1.1.0",
                "metric_definition_version": "1.1.0",
            }
        ),
        "ingested_at_utc": "2026-01-01T00:00:00+00:00",
        "payload": {"summary": "tampered"},
    }
    store.store_dir.mkdir(parents=True, exist_ok=True)
    store.events_path.write_text(json.dumps(bad_event) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="Conflicting memory record"):
        _add_verified(store, summary="original", task_id="TASK-X", run_id="r1")


def test_interrupted_append_preserves_prior_and_allows_subsequent_append(
    tmp_path: pathlib.Path,
) -> None:
    """Check A: Truncated JSONL line without trailing newline never fuses with next append."""
    store = em.EngineeringMemoryStore(tmp_path / "mem_trunc")
    first = _add_verified(store, summary="first valid")
    # Simulate process crashing halfway through writing line 2 (NO trailing newline!).
    with store.events_path.open("ab") as fh:
        fh.write(b'{"event_type":"entry_added","truncated')

    mid_snap = store.replay()
    assert first["entry_id"] in mid_snap.entries
    assert len(mid_snap.corrupted_lines) == 1

    # Subsequent valid append must start cleanly on a new line and remain readable.
    second = _add_verified(store, summary="second valid")
    after_snap = store.replay()
    assert first["entry_id"] in after_snap.entries
    assert second["entry_id"] in after_snap.entries
    assert len(after_snap.corrupted_lines) == 1
    assert after_snap.chain_integrity_ok is True


def test_default_store_outside_repo_and_escape_rejection(tmp_path: pathlib.Path) -> None:
    """Check B: Default store lives outside repo; symlink/junction escapes rejected."""
    repo_root = pathlib.Path(__file__).resolve().parents[2]
    default_dir = em.default_store_dir()
    assert not default_dir.is_relative_to(repo_root)

    allowed_root = tmp_path / "allowed"
    allowed_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    with pytest.raises(ValueError, match="Storage path escape"):
        em.validate_store_dir(outside, allowed_root=allowed_root)

    # Create a junction on Windows (or symlink on POSIX) pointing outside allowed_root.
    link = allowed_root / "escape_link"
    if sys.platform == "win32":
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
        if proc.returncode != 0:
            if os.environ.get("PATCHPROOF_CI_STRICT_PLATFORM_TESTS") == "1":
                pytest.fail("Windows junction creation denied on strict CI runner")
            pytest.skip("Windows junction creation denied in this environment")
    else:
        link.symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="Storage path escape"):
        em.validate_store_dir(link, allowed_root=allowed_root)


def test_event_chain_detects_modification_deletion_and_reordering(
    tmp_path: pathlib.Path,
) -> None:
    """Check C: Hash chain detects tampering, deletion, and reordering of historical events."""
    store = em.EngineeringMemoryStore(tmp_path / "mem_chain")
    _add_verified(store, summary="event 1", run_id="r1")
    _add_verified(store, summary="event 2", run_id="r2")
    _add_verified(store, summary="event 3", run_id="r3")
    assert store.replay().chain_integrity_ok is True

    lines = store.events_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 3

    # 1. Modification detection.
    tampered = json.loads(lines[1])
    tampered["payload"]["summary"] = "TAMPERED"
    mod_dir = tmp_path / "mem_mod"
    mod_dir.mkdir()
    (mod_dir / "events.jsonl").write_text(
        "\n".join([lines[0], json.dumps(tampered), lines[2]]) + "\n", encoding="utf-8"
    )
    mod_snap = em.EngineeringMemoryStore(mod_dir).replay()
    assert mod_snap.chain_integrity_ok is False
    assert any(e["reason"] == "event_hash_tampered" for e in mod_snap.chain_errors)

    # 2. Deletion detection.
    del_dir = tmp_path / "mem_del"
    del_dir.mkdir()
    (del_dir / "events.jsonl").write_text("\n".join([lines[0], lines[2]]) + "\n", encoding="utf-8")
    del_snap = em.EngineeringMemoryStore(del_dir).replay()
    assert del_snap.chain_integrity_ok is False
    assert any(e["reason"] == "prev_event_hash_mismatch" for e in del_snap.chain_errors)

    # 3. Reordering detection.
    re_dir = tmp_path / "mem_re"
    re_dir.mkdir()
    (re_dir / "events.jsonl").write_text(
        "\n".join([lines[1], lines[0], lines[2]]) + "\n", encoding="utf-8"
    )
    re_snap = em.EngineeringMemoryStore(re_dir).replay()
    assert re_snap.chain_integrity_ok is False
    assert any(e["reason"] == "prev_event_hash_mismatch" for e in re_snap.chain_errors)


def test_agent_status_alone_cannot_establish_verified_knowledge() -> None:
    """Check C: Claiming pass without independent verification stays unverified."""
    res = em.validate_memory_evidence(
        task_id="TASK-007",
        source_run_ids=["r1"],
        source_sha256s=[_VALID_SHA],
        independent_verification=False,
        invalid_self_review=False,
        evaluator_version="1.1.0",
        metric_definition_version="1.1.0",
    )
    assert res.knowledge_tier == "unverified_observation"
    assert res.valid is False
    assert "missing_independent_verification" in res.reasons


def test_event_chain_rejects_stripped_or_malformed_chain_fields(tmp_path: pathlib.Path) -> None:
    """Check A: Stripping prev_event_hash, event_hash, or both must fail chain integrity."""
    store = em.EngineeringMemoryStore(tmp_path / "mem_strip")
    _add_verified(store, summary="event 1", run_id="r1")
    _add_verified(store, summary="event 2", run_id="r2")
    lines = store.events_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2

    cases = [
        ("strip_prev", ("prev_event_hash",)),
        ("strip_hash", ("event_hash",)),
        ("strip_both", ("prev_event_hash", "event_hash")),
    ]
    for name, drop_keys in cases:
        ev = json.loads(lines[1])
        for k in drop_keys:
            ev.pop(k, None)
        d = tmp_path / name
        d.mkdir()
        (d / "events.jsonl").write_text(
            "\n".join([lines[0], json.dumps(ev)]) + "\n", encoding="utf-8"
        )
        snap = em.EngineeringMemoryStore(d).replay()
        assert snap.chain_integrity_ok is False, f"{name} bypassed chain verification!"
        assert any(e["reason"] == "missing_event_hash" for e in snap.chain_errors)
        # Prior valid record must remain preserved.
        assert len(snap.entries) == 2

    # Malformed non-string chain field.
    bad_ev = json.loads(lines[1])
    bad_ev["event_hash"] = 12345
    d_bad = tmp_path / "malformed_hash"
    d_bad.mkdir()
    (d_bad / "events.jsonl").write_text(
        "\n".join([lines[0], json.dumps(bad_ev)]) + "\n", encoding="utf-8"
    )
    snap_bad = em.EngineeringMemoryStore(d_bad).replay()
    assert snap_bad.chain_integrity_ok is False
    assert any(e["reason"] == "missing_event_hash" for e in snap_bad.chain_errors)


def test_nested_protected_storage_paths_rejected_at_any_depth(tmp_path: pathlib.Path) -> None:
    """Check B: Protected dirs (.agents, src, tests, scripts) rejected at arbitrary depth."""
    fake_repo = tmp_path / "repo"
    for protected in (".agents", "src", "tests", "scripts"):
        deep = fake_repo / protected / "a" / "b" / "c" / "d" / "mem"
        with pytest.raises(ValueError, match="protected directory"):
            em.validate_store_dir(deep, repo_root=fake_repo)

    # Legitimate external directory remains allowed.
    external = tmp_path / "external_memory"
    assert em.validate_store_dir(external, repo_root=fake_repo) == external.resolve()
    assert em.validate_store_dir(em.default_store_dir()) == em.default_store_dir().resolve()
