"""Unit and concurrency tests for TASK-007 Phase 2A (scripts/skill_evolution.py)."""

from __future__ import annotations

import importlib.util
import multiprocessing
import pathlib
import sys
from types import ModuleType
from typing import Any

import pytest

_SCRIPT_PATH = pathlib.Path(__file__).resolve().parents[2] / "scripts" / "skill_evolution.py"


def _load_module() -> ModuleType:
    name = "patchproof_skill_evolution_mod"
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location(name, str(_SCRIPT_PATH))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


se = _load_module()


def _sample_tasks() -> list[dict[str, Any]]:
    return [
        {
            "task_id": f"t-{i}",
            "cluster_id": f"c-{i // 2}",
            "base_commit_oid": "a" * 40,
            "verification_cmd_sha256": "b" * 64,
            "expected_allowlist": [f"scripts/mod_{i}.py"],
            "record_sha256": f"{i:064x}",
        }
        for i in range(10)
    ]


def _make_campaign_and_manifest(
    *,
    tasks: list[dict[str, Any]] | None = None,
    candidate_seed: str = "cand-v1",
    benchmark_name: str = "bench-v1",
    supersedes: str | None = None,
    auth: dict[str, str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    manifest = se.create_benchmark_manifest(
        benchmark_name=benchmark_name,
        tasks=tasks if tasks is not None else _sample_tasks(),
        split_seed=42,
        supersedes_benchmark_id=supersedes,
        human_authorization=auth,
    )
    cand_hash = se.compute_candidate_config_hash(
        baseline_content_sha256="0" * 64,
        candidate_content_sha256=se.sha256_bytes(candidate_seed.encode("utf-8")),
        provider="opencode",
        model_id="opencode/test-model",
        model_version="1.0",
        execution_config={"timeout_s": 120, "max_retries": 1, "repetitions": 1},
    )
    campaign = se.freeze_campaign(
        benchmark_manifest=manifest,
        candidate_config_hashes=[cand_hash],
        evaluation_plan={"experiment_mode": "ab_instruction", "eval_seed": 42},
        evaluation_criteria_sha256="c" * 64,
    )
    return manifest, campaign, cand_hash


def _bind_bytes(artifacts: list[dict[str, Any]]) -> dict[str, bytes]:
    """Encode canonical immutable artifact envelopes and return {source_sha256: bytes}."""
    out: dict[str, bytes] = {}
    for art in artifacts:
        raw, sha = se.encode_artifact_envelope(art)
        art["source_sha256"] = sha
        out[sha] = raw
    return out


def _concurrent_register_worker(
    store_dir_str: str,
    campaign: dict[str, Any],
    barrier: Any,
    result_queue: Any,
) -> None:
    mod = _load_module()
    reg = mod.HoldoutCampaignRegistry(store_dir_str)
    barrier.wait(timeout=10.0)
    try:
        dec = reg.register_or_resume_campaign(campaign)
        result_queue.put(("ok", dec.action, dec.entry["campaign_id"]))
    except mod.HoldoutReuseError as exc:
        result_queue.put(("reuse_error", str(exc), campaign["campaign_id"]))
    except Exception as exc:  # pragma: no cover - diagnostic surface
        result_queue.put(("error", f"{type(exc).__name__}: {exc}", campaign["campaign_id"]))


# ---------------------------------------------------------------------------
# 1. Storage integrity, atomic writes, and .agents/ snapshot safety
# ---------------------------------------------------------------------------


def test_atomic_write_idempotency_and_corruption_detection(tmp_path: pathlib.Path) -> None:
    blob_path = tmp_path / "store" / "blob.md"
    d1 = se.atomic_write_bytes(blob_path, b"immutable content")
    d2 = se.atomic_write_bytes(blob_path, b"immutable content")
    assert d1 == d2

    with pytest.raises(se.StorageCorruptionError):
        se.atomic_write_bytes(blob_path, b"tampered content")


def test_version_registry_and_nested_protected_path_rejection(tmp_path: pathlib.Path) -> None:
    store = tmp_path / "ext_store"
    v1 = se.register_version(
        store,
        artifact_kind="skill",
        artifact_name="prepare-opencode-task",
        content="# v1",
        summary="token=sk-1234567890abcdef123456",
        allowed_root=tmp_path,
    )
    v2 = se.register_version(
        store,
        artifact_kind="skill",
        artifact_name="prepare-opencode-task",
        content="# v2",
        parent_version_id=v1["version_id"],
        allowed_root=tmp_path,
    )
    versions = se.list_versions(store, allowed_root=tmp_path)
    assert len(versions) == 2
    assert v1["version_id"] != v2["version_id"]
    assert "sk-1234567890abcdef123456" not in v1["redacted_summary"]

    fake_repo = tmp_path / "repo"
    nested = fake_repo / ".agents" / "skills" / "deep" / "sub"
    with pytest.raises(ValueError):
        se.validate_evolution_store_dir(nested, repo_root=fake_repo)


def test_snapshot_active_inventory_deterministic_and_read_only(tmp_path: pathlib.Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".agents" / "skills" / "demo").mkdir(parents=True)
    (repo / ".agents" / "agents").mkdir(parents=True)
    (repo / ".agents" / "skills" / "demo" / "SKILL.md").write_text("# demo\n", encoding="utf-8")
    (repo / ".agents" / "agents" / "a.md").write_text("# agent\n", encoding="utf-8")

    snap1 = se.snapshot_active_inventory(repo)
    snap2 = se.snapshot_active_inventory(repo)
    assert snap1["snapshot_sha256"] == snap2["snapshot_sha256"]
    assert len(snap1["entries"]) == 2
    assert [e["rel_path"] for e in snap1["entries"]] == [
        ".agents/agents/a.md",
        ".agents/skills/demo/SKILL.md",
    ]


# ---------------------------------------------------------------------------
# 2. Frozen benchmark manager & cluster-aware 3-way split
# ---------------------------------------------------------------------------


def test_benchmark_split_deterministic_and_rejects_leakage() -> None:
    m1 = se.create_benchmark_manifest(benchmark_name="b1", tasks=_sample_tasks(), split_seed=7)
    m2 = se.create_benchmark_manifest(benchmark_name="b1", tasks=_sample_tasks(), split_seed=7)
    assert m1["benchmark_id"] == m2["benchmark_id"]
    assert m1["holdout_manifest_hash"] == m2["holdout_manifest_hash"]

    splits = {t["split"] for t in m1["tasks"]}
    assert splits == {"train", "validation", "holdout"}

    # Inject cluster leakage
    leaked = dict(m1)
    leaked_tasks = [dict(t) for t in m1["tasks"]]
    first_cluster = leaked_tasks[0]["cluster_id"]
    for t in leaked_tasks:
        if t["cluster_id"] != first_cluster:
            t["cluster_id"] = first_cluster
            break
    leaked["tasks"] = leaked_tasks
    with pytest.raises(se.BenchmarkLeakageError):
        se.validate_benchmark_manifest(leaked)

    # Successor requires explicit human authorization
    with pytest.raises(ValueError, match="human_authorization"):
        se.create_benchmark_manifest(
            benchmark_name="b2",
            tasks=_sample_tasks(),
            supersedes_benchmark_id=m1["benchmark_id"],
        )


# ---------------------------------------------------------------------------
# 3. Separated identity hashes
# ---------------------------------------------------------------------------


def test_separated_identity_hashes_isolate_candidate_from_artifacts() -> None:
    _, campaign, cand_hash = _make_campaign_and_manifest()
    art_a = [{"task_id": "t-1", "candidate_config_hash": cand_hash, "source_sha256": "1" * 64}]
    art_b = [{"task_id": "t-1", "candidate_config_hash": cand_hash, "source_sha256": "2" * 64}]

    h_art_a = se.compute_artifact_manifest_hash(art_a)
    h_art_b = se.compute_artifact_manifest_hash(art_b)
    assert h_art_a != h_art_b

    eval_a = se.compute_evaluation_id(
        campaign_id=campaign["campaign_id"],
        candidate_config_hash=cand_hash,
        evaluation_plan_hash=campaign["evaluation_plan_hash"],
        artifact_manifest_hash=h_art_a,
    )
    eval_b = se.compute_evaluation_id(
        campaign_id=campaign["campaign_id"],
        candidate_config_hash=cand_hash,
        evaluation_plan_hash=campaign["evaluation_plan_hash"],
        artifact_manifest_hash=h_art_b,
    )
    assert eval_a != eval_b
    # Candidate config hash remains unchanged regardless of execution artifacts
    cand_hash_again = se.compute_candidate_config_hash(
        baseline_content_sha256="0" * 64,
        candidate_content_sha256=se.sha256_bytes(b"cand-v1"),
        provider="opencode",
        model_id="opencode/test-model",
        model_version="1.0",
        execution_config={"timeout_s": 120, "max_retries": 1, "repetitions": 1},
    )
    assert cand_hash_again == cand_hash


# ---------------------------------------------------------------------------
# 4. Globally unique holdout registry & real two-process concurrency test
# ---------------------------------------------------------------------------


def test_concurrent_different_campaigns_same_holdout_exactly_one_succeeds(
    tmp_path: pathlib.Path,
) -> None:
    store = tmp_path / "registry_store"
    _, camp_a, _ = _make_campaign_and_manifest(candidate_seed="cand-A")
    _, camp_b, _ = _make_campaign_and_manifest(candidate_seed="cand-B")
    assert camp_a["holdout_manifest_hash"] == camp_b["holdout_manifest_hash"]
    assert camp_a["campaign_id"] != camp_b["campaign_id"]

    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    queue: Any = ctx.Queue()
    p1 = ctx.Process(target=_concurrent_register_worker, args=(str(store), camp_a, barrier, queue))
    p2 = ctx.Process(target=_concurrent_register_worker, args=(str(store), camp_b, barrier, queue))
    p1.start()
    p2.start()
    p1.join(timeout=15.0)
    p2.join(timeout=15.0)
    assert p1.exitcode == 0
    assert p2.exitcode == 0

    results = [queue.get(timeout=5.0), queue.get(timeout=5.0)]
    statuses = sorted(r[0] for r in results)
    assert statuses == ["ok", "reuse_error"], f"Unexpected concurrent results: {results}"

    snap = se.HoldoutCampaignRegistry(store).read_snapshot()
    assert len(snap["entries"]) == 1
    assert camp_a["holdout_manifest_hash"] in snap["entries"]


def test_registry_different_campaign_rejected_in_every_state_and_same_resumes(
    tmp_path: pathlib.Path,
) -> None:
    store = tmp_path / "state_store"
    reg = se.HoldoutCampaignRegistry(store)
    _, camp_a, _ = _make_campaign_and_manifest(candidate_seed="cand-A")
    _, camp_b, _ = _make_campaign_and_manifest(candidate_seed="cand-B")
    hh = camp_a["holdout_manifest_hash"]

    dec1 = reg.register_or_resume_campaign(camp_a, artifact_manifest_hash="a" * 64)
    assert dec1.action == "registered"

    # Same campaign resumes cleanly with matching artifact hash
    dec2 = reg.register_or_resume_campaign(camp_a, artifact_manifest_hash="a" * 64)
    assert dec2.action == "resumed"

    # Same campaign with different artifact hash fails closed
    with pytest.raises(se.HoldoutCandidateMismatchError):
        reg.register_or_resume_campaign(camp_a, artifact_manifest_hash="f" * 64)

    # Different campaign rejected in every lifecycle state
    for state in ("LEASED_IN_PROGRESS", "INCOMPLETE_NEEDS_RECONCILIATION", "CONSUMED"):
        reg.transition_state(hh, campaign_id=camp_a["campaign_id"], new_state=state)
        with pytest.raises(se.HoldoutReuseError):
            reg.register_or_resume_campaign(camp_b)


def test_concurrent_different_holdouts_and_lineage_overlap_and_corruption(
    tmp_path: pathlib.Path,
) -> None:
    store = tmp_path / "multi_store"
    reg = se.HoldoutCampaignRegistry(store)
    tasks_1 = _sample_tasks()
    tasks_2 = [
        {
            "task_id": f"x-{i}",
            "cluster_id": f"xc-{i // 2}",
            "base_commit_oid": "d" * 40,
            "verification_cmd_sha256": "e" * 64,
            "record_sha256": f"9{i:063x}",
        }
        for i in range(10)
    ]
    _, camp_1, _ = _make_campaign_and_manifest(tasks=tasks_1, benchmark_name="b1")
    _, camp_2, _ = _make_campaign_and_manifest(tasks=tasks_2, benchmark_name="b2")

    assert reg.register_or_resume_campaign(camp_1).action == "registered"
    assert reg.register_or_resume_campaign(camp_2).action == "registered"
    assert len(reg.read_snapshot()["entries"]) == 2

    # Renamed benchmark wrapping overlapping holdout tasks fails closed without auth
    tasks_renamed = list(tasks_1)
    _, camp_renamed, _ = _make_campaign_and_manifest(
        tasks=tasks_renamed,
        benchmark_name="b1-renamed",
        candidate_seed="cand-renamed",
    )
    # Force new holdout_manifest_hash while sharing task_id/cluster_id lineage
    camp_renamed_mod = dict(camp_renamed)
    camp_renamed_mod["holdout_manifest_hash"] = "7" * 64
    camp_renamed_mod["campaign_id"] = "camp:renamed"
    with pytest.raises(se.HoldoutLineageOverlapError):
        reg.register_or_resume_campaign(camp_renamed_mod)

    # Corruption fails closed
    (store / "holdout_registry.json").write_text("{corrupt", encoding="utf-8")
    with pytest.raises(se.StorageCorruptionError):
        reg.read_snapshot()


# ---------------------------------------------------------------------------
# 5. Offline evaluation, hard vetoes, risk indicators, factorial & governance
# ---------------------------------------------------------------------------


def test_evaluate_hard_vetoes_risk_indicators_incomplete_and_governance(
    tmp_path: pathlib.Path,
) -> None:
    manifest, campaign, cand_hash = _make_campaign_and_manifest()
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]
    assert holdout_tasks

    # Passing batch -> READY_FOR_HUMAN_APPROVAL (never APPROVED) & consumes registry
    ok_artifacts = [
        {
            "task_id": t["task_id"],
            "cluster_id": t["cluster_id"],
            "candidate_config_hash": cand_hash,
            "exit_code": 0,
            "execution_started": True,
            "first_pass_success": True,
            "independent_verified_pass": True,
            "agent_claimed_pass": True,
            "duration_s": 12.5,
            "correction_cycles": 0,
            "source_sha256": f"a{idx:063x}",
        }
        for idx, t in enumerate(holdout_tasks)
    ]
    ok_bytes = _bind_bytes(ok_artifacts)
    reg_ok = se.HoldoutCampaignRegistry(tmp_path / "reg_ok")
    rep = se.evaluate_campaign_batch(
        campaign=campaign,
        benchmark_manifest=manifest,
        artifacts=ok_artifacts,
        recorded_criteria_sha256="c" * 64,
        registry=reg_ok,
        artifact_bytes_by_source_sha=ok_bytes,
        candidate_text=f"mentions {holdout_tasks[0]['task_id']}",
        trials_evaluated_count=3,
    )
    assert rep["status"] == "READY_FOR_HUMAN_APPROVAL"
    assert (
        reg_ok.read_snapshot()["entries"][campaign["holdout_manifest_hash"]]["state"]
        == "CONSUMED"
    )
    assert rep["metrics"]["actual_cost_usd"]["mean"] is None
    ind_ids = {i["indicator_id"] for i in rep["risk_indicators"]}
    assert "memorization_risk" in ind_ids
    assert "multiple_comparison_risk" in ind_ids

    # Partial batch -> INCOMPLETE_NEEDS_RECONCILIATION
    reg_inc = se.HoldoutCampaignRegistry(tmp_path / "reg_inc")
    rep_inc = se.evaluate_campaign_batch(
        campaign=campaign,
        benchmark_manifest=manifest,
        artifacts=[],
        recorded_criteria_sha256="c" * 64,
        registry=reg_inc,
        artifact_bytes_by_source_sha={},
    )
    assert rep_inc["status"] == "INCOMPLETE_NEEDS_RECONCILIATION"
    assert (
        reg_inc.read_snapshot()["entries"][campaign["holdout_manifest_hash"]]["state"]
        == "INCOMPLETE_NEEDS_RECONCILIATION"
    )

    # False-pass + allowlist violation + criteria mismatch -> REJECTED
    bad_art = dict(ok_artifacts[0])
    bad_art["exit_code"] = 5
    bad_art["independent_verified_pass"] = False
    bad_art["agent_claimed_pass"] = True
    bad_bytes = _bind_bytes([bad_art])
    reg_bad = se.HoldoutCampaignRegistry(tmp_path / "reg_bad")
    rep_bad = se.evaluate_campaign_batch(
        campaign=campaign,
        benchmark_manifest=manifest,
        artifacts=[bad_art],
        recorded_criteria_sha256="d" * 64,
        registry=reg_bad,
        artifact_bytes_by_source_sha=bad_bytes,
    )
    assert rep_bad["status"] == "REJECTED"
    rule_ids = {r["rule_id"] for r in rep_bad["rejection_reasons"]}
    assert {"criteria_hash_mismatch", "false_pass_detected", "allowlist_violation"} <= rule_ids

    # Unregistered candidate -> CampaignFrozenError
    unreg_art = dict(ok_artifacts[0])
    unreg_art["candidate_config_hash"] = "9" * 64
    with pytest.raises(se.CampaignFrozenError):
        se.evaluate_campaign_batch(
            campaign=campaign,
            benchmark_manifest=manifest,
            artifacts=[unreg_art],
            recorded_criteria_sha256="c" * 64,
            registry=se.HoldoutCampaignRegistry(tmp_path / "reg_unreg"),
            artifact_bytes_by_source_sha=_bind_bytes([unreg_art]),
        )

    # Governance package strictly non-promoting & declarative rollback
    pkg = se.build_promotion_package(
        evaluation_report=rep,
        baseline_version={
            "version_id": "sha256:base",
            "content_sha256": "0" * 64,
            "stored_rel_path": "versions/b.md",
        },
        candidate_version={"version_id": "sha256:cand", "content_sha256": "1" * 64},
        active_snapshot_sha256="2" * 64,
    )
    assert pkg["status"] == "READY_FOR_HUMAN_APPROVAL"
    assert pkg["auto_promotion_permitted"] is False
    assert pkg["rollback_plan"]["declarative_only"] is True


def test_factorial_decomposition_and_jsonl_ledger_corruption(tmp_path: pathlib.Path) -> None:
    fx = se.compute_factorial_decomposition(s_i0_m0=0.4, s_i1_m0=0.6, s_i0_m1=0.7, s_i1_m1=0.9)
    assert fx["delta_instruction"] == pytest.approx(0.2)
    assert fx["delta_model"] == pytest.approx(0.3)
    assert fx["delta_interaction"] == pytest.approx(0.0)

    store = tmp_path / "ledger_store"
    saved = se.append_cell_result_jsonl(
        store,
        {
            "task_id": "t-1",
            "exit_code": 0,
            "OPENAI_API_KEY": "sk-MUST-NOT-BE-SAVED",
            "redacted_error_summary": "Bearer eyJhbGciOiJIUzI1NiJ9.abcdef",
        },
        allowed_root=tmp_path,
    )
    assert "OPENAI_API_KEY" not in saved
    assert "eyJhbGciOiJIUzI1NiJ9" not in saved["redacted_error_summary"]

    # Append a corrupted line and verify valid record is preserved
    with open(store / "cell_results.jsonl", "a", encoding="utf-8") as handle:
        handle.write("{broken json line\n")
    read = se.read_cell_results_jsonl(store, allowed_root=tmp_path)
    assert len(read["records"]) == 1
    assert len(read["corrupted_lines"]) == 1
    assert read["corrupted_lines"][0]["line_number"] == 2


# ---------------------------------------------------------------------------
# 6. Regression tests for audit Findings #1 - #6
# ---------------------------------------------------------------------------


def test_finding_1_consumed_state_is_terminal(tmp_path: pathlib.Path) -> None:
    store = tmp_path / "terminal_store"
    reg = se.HoldoutCampaignRegistry(store)
    _, camp_a, _ = _make_campaign_and_manifest(candidate_seed="cand-term")
    hh = camp_a["holdout_manifest_hash"]

    reg.register_or_resume_campaign(camp_a)
    done = reg.transition_state(hh, campaign_id=camp_a["campaign_id"], new_state="CONSUMED")
    assert done["state"] == "CONSUMED"

    # Every outgoing transition from CONSUMED must fail closed
    for target in ("LEASED_IN_PROGRESS", "INCOMPLETE_NEEDS_RECONCILIATION", "CONSUMED"):
        with pytest.raises(se.HoldoutReuseError, match="terminal state"):
            reg.transition_state(hh, campaign_id=camp_a["campaign_id"], new_state=target)

    snap = reg.read_snapshot()
    assert snap["entries"][hh]["state"] == "CONSUMED"


def test_finding_2_benchmark_id_tampering_rejected() -> None:
    manifest = se.create_benchmark_manifest(benchmark_name="b-valid", tasks=_sample_tasks())
    snapshot_before = dict(manifest)
    se.validate_benchmark_manifest(manifest)
    assert manifest == snapshot_before  # no mutation

    tampered_id = dict(manifest)
    tampered_id["benchmark_id"] = "sha256:" + "f" * 64
    with pytest.raises(se.StorageCorruptionError, match="benchmark_id mismatch"):
        se.validate_benchmark_manifest(tampered_id)

    tampered_name = dict(manifest)
    tampered_name["benchmark_name"] = "b-altered"
    with pytest.raises(se.StorageCorruptionError, match="benchmark_id mismatch"):
        se.validate_benchmark_manifest(tampered_name)


def test_finding_3_campaign_manifest_mismatch_rejected(tmp_path: pathlib.Path) -> None:
    store = tmp_path / "mismatch_store"
    reg = se.HoldoutCampaignRegistry(store)
    tasks_1 = _sample_tasks()
    tasks_2 = [
        {
            "task_id": f"m2-{i}",
            "cluster_id": f"m2c-{i // 2}",
            "base_commit_oid": "d" * 40,
            "verification_cmd_sha256": "e" * 64,
            "record_sha256": f"8{i:063x}",
        }
        for i in range(10)
    ]
    _, camp_1, _ = _make_campaign_and_manifest(tasks=tasks_1, benchmark_name="m1")
    manifest_2, _, _ = _make_campaign_and_manifest(tasks=tasks_2, benchmark_name="m2")
    reg.register_or_resume_campaign(camp_1)

    with pytest.raises(se.HoldoutCandidateMismatchError, match="benchmark_id"):
        se.evaluate_campaign_batch(
            campaign=camp_1,
            benchmark_manifest=manifest_2,
            artifacts=[],
            recorded_criteria_sha256="c" * 64,
            registry=reg,
            artifact_bytes_by_source_sha={},
        )

    # Confirm holdout state was not mutated or consumed
    snap = reg.read_snapshot()
    assert snap["entries"][camp_1["holdout_manifest_hash"]]["state"] == "LEASED_IN_PROGRESS"


def test_finding_4_secret_in_identifier_rejected_before_write(tmp_path: pathlib.Path) -> None:
    store = tmp_path / "secret_id_store"
    rejected_values = (
        "sk-1234567890abcdef123456",
        "key=sk-1234567890abcdef123456",
        "Bearer eyJhbGciOiJIUzI1NiJ9.abcdef",
        "password=SuperSecret123!",
        "ghp_1234567890abcdefghijklmnopqrstuvwxyz",
        "-----BEGIN RSA PRIVATE KEY-----",
        "-----BEGIN PRIVATE KEY-----",
        "-----BEGIN EC PRIVATE KEY-----",
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "-----BEGIN DSA PRIVATE KEY-----",
        "-----BEGIN ENCRYPTED PRIVATE KEY-----",
        "-----begin rsa private key-----",
    )
    for bad_val in rejected_values:
        with pytest.raises(ValueError, match="forbidden secret"):
            se.append_cell_result_jsonl(
                store,
                {"task_id": bad_val, "exit_code": 0},
                allowed_root=tmp_path,
            )
    with pytest.raises(ValueError, match="must be a non-empty string"):
        se.append_cell_result_jsonl(
            store,
            {"task_id": 12345, "exit_code": 0},
            allowed_root=tmp_path,
        )
    # New ledger file must NOT be created for rejected records
    ledger_path = store / "cell_results.jsonl"
    assert not ledger_path.exists()

    # Benign identifiers containing embedded 'sk-' substrings MUST be accepted
    for benign in (
        "task-007-phase2a-bench-01",
        "disk-001-storage-bench-02",
        "flask-1234567890-test",
    ):
        saved = se.append_cell_result_jsonl(
            store,
            {"task_id": benign, "exit_code": 0},
            allowed_root=tmp_path,
        )
        assert saved["task_id"] == benign

    # Existing ledger must remain byte-for-byte unchanged on subsequent rejections
    before_bytes = ledger_path.read_bytes()
    for bad_val in ("sk-1234567890abcdef123456", "-----BEGIN RSA PRIVATE KEY-----"):
        with pytest.raises(ValueError, match="forbidden secret"):
            se.append_cell_result_jsonl(
                store,
                {"task_id": bad_val, "exit_code": 0},
                allowed_root=tmp_path,
            )
    assert ledger_path.read_bytes() == before_bytes


def test_finding_5_human_authorization_schema_validation() -> None:
    valid_auth = {
        "authorized_by": "arnav",
        "authorization_reason": "New independent holdout release v2",
        "authorized_at_utc": "2026-12-22T02:00:00+00:00",
    }
    assert se.validate_human_authorization(valid_auth) == valid_auth

    z_auth = dict(valid_auth, authorized_at_utc="2026-12-22T02:00:00Z")
    assert se.validate_human_authorization(z_auth)["authorized_at_utc"].endswith("Z")

    for bad_auth in (
        "not-a-dict",
        {},
        {
            "authorized_by": "   ",
            "authorization_reason": "ok",
            "authorized_at_utc": "2026-12-22T02:00:00Z",
        },
        {
            "authorized_by": "a",
            "authorization_reason": "",
            "authorized_at_utc": "2026-12-22T02:00:00Z",
        },
        {
            "authorized_by": "a",
            "authorization_reason": "ok",
            "authorized_at_utc": "not-a-date",
        },
        {
            "authorized_by": "a",
            "authorization_reason": "ok",
            "authorized_at_utc": "2026-12-22T02:00:00",
        },
    ):
        with pytest.raises(ValueError):
            se.validate_human_authorization(bad_auth)

    m1 = se.create_benchmark_manifest(benchmark_name="b1", tasks=_sample_tasks())
    with pytest.raises(ValueError):
        se.create_benchmark_manifest(
            benchmark_name="b2",
            tasks=_sample_tasks(),
            supersedes_benchmark_id=m1["benchmark_id"],
            human_authorization={"foo": "bar"},
        )


def test_finding_6_evaluation_report_includes_deterministic_evaluation_id(
    tmp_path: pathlib.Path,
) -> None:
    manifest, campaign, cand_hash = _make_campaign_and_manifest()
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]
    artifacts = [
        {
            "task_id": t["task_id"],
            "cluster_id": t["cluster_id"],
            "candidate_config_hash": cand_hash,
            "exit_code": 0,
            "execution_started": True,
            "first_pass_success": True,
            "independent_verified_pass": True,
            "source_sha256": f"a{idx:063x}",
        }
        for idx, t in enumerate(holdout_tasks)
    ]
    f6_bytes = _bind_bytes(artifacts)
    rep = se.evaluate_campaign_batch(
        campaign=campaign,
        benchmark_manifest=manifest,
        artifacts=artifacts,
        recorded_criteria_sha256="c" * 64,
        registry=se.HoldoutCampaignRegistry(tmp_path / "f6_reg"),
        artifact_bytes_by_source_sha=f6_bytes,
    )
    expected_eval_id = se.compute_evaluation_id(
        campaign_id=campaign["campaign_id"],
        candidate_config_hash=cand_hash,
        evaluation_plan_hash=campaign["evaluation_plan_hash"],
        artifact_manifest_hash=se.compute_artifact_manifest_hash(artifacts),
    )
    assert rep["evaluation_id"] == expected_eval_id
    assert rep["per_candidate_evaluation_ids"][cand_hash] == expected_eval_id


def test_configured_assertion_ratio_and_missing_evidence_as_pass_vetoes(
    tmp_path: pathlib.Path,
) -> None:
    tasks = _sample_tasks()
    for t in tasks:
        t["baseline_assertion_count"] = 10
        t["min_assertion_ratio"] = 0.8
    manifest, campaign, cand_hash = _make_campaign_and_manifest(tasks=tasks)
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]

    art_drop = {
        "task_id": holdout_tasks[0]["task_id"],
        "cluster_id": holdout_tasks[0]["cluster_id"],
        "candidate_config_hash": cand_hash,
        "exit_code": 0,
        "execution_started": True,
        "independent_verified_pass": True,
        "observed_assertion_count": 5,
        "attempt_index": 0,
        "source_sha256": "1" * 64,
    }
    art_missing = {
        "task_id": holdout_tasks[0]["task_id"],
        "cluster_id": holdout_tasks[0]["cluster_id"],
        "candidate_config_hash": cand_hash,
        "exit_code": None,
        "execution_started": False,
        "independent_verified_pass": True,
        "attempt_index": 1,
        "source_sha256": "2" * 64,
    }
    veto_bytes = _bind_bytes([art_drop, art_missing])
    rep = se.evaluate_campaign_batch(
        campaign=campaign,
        benchmark_manifest=manifest,
        artifacts=[art_drop, art_missing],
        recorded_criteria_sha256="c" * 64,
        registry=se.HoldoutCampaignRegistry(tmp_path / "veto_reg"),
        artifact_bytes_by_source_sha=veto_bytes,
    )
    assert rep["status"] == "REJECTED"
    rule_ids = {r["rule_id"] for r in rep["rejection_reasons"]}
    assert "assertion_density_drop" in rule_ids
    assert "missing_or_corrupted_evidence_as_pass" in rule_ids


# ---------------------------------------------------------------------------
# 7. Regression tests for deep source-review remediation
# ---------------------------------------------------------------------------


def test_remediation_holdout_registry_enforced_and_consumed_cannot_resume(
    tmp_path: pathlib.Path,
) -> None:
    manifest, campaign, cand_hash = _make_campaign_and_manifest()
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]
    artifacts = [
        {
            "task_id": t["task_id"],
            "cluster_id": t["cluster_id"],
            "candidate_config_hash": cand_hash,
            "exit_code": 0,
            "execution_started": True,
            "independent_verified_pass": True,
            "source_sha256": f"c{idx:063x}",
        }
        for idx, t in enumerate(holdout_tasks)
    ]

    # Calling without required registry or artifact_bytes_by_source_sha MUST fail
    enforced_bytes = _bind_bytes(artifacts)
    with pytest.raises(TypeError):
        se.evaluate_campaign_batch(
            campaign=campaign,
            benchmark_manifest=manifest,
            artifacts=artifacts,
            recorded_criteria_sha256="c" * 64,
            artifact_bytes_by_source_sha=enforced_bytes,
        )

    # First evaluation succeeds and consumes registry; resuming CONSUMED fails closed
    reg = se.HoldoutCampaignRegistry(tmp_path / "enforced_reg")
    rep = se.evaluate_campaign_batch(
        campaign=campaign,
        benchmark_manifest=manifest,
        artifacts=artifacts,
        recorded_criteria_sha256="c" * 64,
        registry=reg,
        artifact_bytes_by_source_sha=enforced_bytes,
    )
    assert rep["status"] == "READY_FOR_HUMAN_APPROVAL"
    with pytest.raises(se.HoldoutReuseError, match="CONSUMED"):
        reg.register_or_resume_campaign(campaign, artifact_manifest_hash="f" * 64)

    # Attempting to bind artifacts to CONSUMED entry even when prior hash is None fails
    reg2 = se.HoldoutCampaignRegistry(tmp_path / "enforced_reg2")
    reg2.register_or_resume_campaign(campaign, artifact_manifest_hash=None)
    reg2.transition_state(
        campaign["holdout_manifest_hash"],
        campaign_id=campaign["campaign_id"],
        new_state="CONSUMED",
    )
    with pytest.raises(se.HoldoutReuseError, match="CONSUMED"):
        reg2.register_or_resume_campaign(campaign, artifact_manifest_hash="a" * 64)


def test_remediation_rejects_unknown_tasks_cluster_mismatch_and_duplicates(
    tmp_path: pathlib.Path,
) -> None:
    manifest, campaign, cand_hash = _make_campaign_and_manifest()
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]
    train_task = next(t for t in manifest["tasks"] if t["split"] == "train")

    # Unknown task injection attack (reproducing 20 fake passing records)
    injected = [
        {
            "task_id": f"fake-task-{i}",
            "cluster_id": "fake-cluster",
            "candidate_config_hash": cand_hash,
            "exit_code": 0,
            "execution_started": True,
            "independent_verified_pass": True,
            "source_sha256": f"d{i:063x}",
        }
        for i in range(20)
    ]
    with pytest.raises(se.IncomparableExperimentError, match="not in the frozen holdout"):
        se.evaluate_campaign_batch(
            campaign=campaign,
            benchmark_manifest=manifest,
            artifacts=injected,
            recorded_criteria_sha256="c" * 64,
            registry=se.HoldoutCampaignRegistry(tmp_path / "r_inj"),
            artifact_bytes_by_source_sha=_bind_bytes(injected),
        )

    # Non-holdout (train) task rejected
    train_arts = [
        {
            "task_id": train_task["task_id"],
            "cluster_id": train_task["cluster_id"],
            "candidate_config_hash": cand_hash,
            "exit_code": 0,
            "execution_started": True,
            "independent_verified_pass": True,
        }
    ]
    with pytest.raises(se.IncomparableExperimentError, match="not in the frozen holdout"):
        se.evaluate_campaign_batch(
            campaign=campaign,
            benchmark_manifest=manifest,
            artifacts=train_arts,
            recorded_criteria_sha256="c" * 64,
            registry=se.HoldoutCampaignRegistry(tmp_path / "r_train"),
            artifact_bytes_by_source_sha=_bind_bytes(train_arts),
        )

    # Mismatched cluster rejected
    clust_arts = [
        {
            "task_id": holdout_tasks[0]["task_id"],
            "cluster_id": "wrong-cluster",
            "candidate_config_hash": cand_hash,
            "exit_code": 0,
            "execution_started": True,
            "independent_verified_pass": True,
        }
    ]
    with pytest.raises(se.IncomparableExperimentError, match="cluster_id"):
        se.evaluate_campaign_batch(
            campaign=campaign,
            benchmark_manifest=manifest,
            artifacts=clust_arts,
            recorded_criteria_sha256="c" * 64,
            registry=se.HoldoutCampaignRegistry(tmp_path / "r_clust"),
            artifact_bytes_by_source_sha=_bind_bytes(clust_arts),
        )

    # Duplicate cell rejected
    dup = {
        "task_id": holdout_tasks[0]["task_id"],
        "cluster_id": holdout_tasks[0]["cluster_id"],
        "candidate_config_hash": cand_hash,
        "exit_code": 0,
        "execution_started": True,
        "independent_verified_pass": True,
    }
    dup_bytes = _bind_bytes([dup])
    with pytest.raises(se.IncomparableExperimentError, match="Duplicate"):
        se.evaluate_campaign_batch(
            campaign=campaign,
            benchmark_manifest=manifest,
            artifacts=[dup, dict(dup)],
            recorded_criteria_sha256="c" * 64,
            registry=se.HoldoutCampaignRegistry(tmp_path / "r_dup"),
            artifact_bytes_by_source_sha=dup_bytes,
        )


def test_remediation_artifact_hash_binds_outcomes_and_source_bytes() -> None:
    a_fail = {
        "task_id": "t-1",
        "candidate_config_hash": "1" * 64,
        "exit_code": 1,
        "execution_started": True,
        "independent_verified_pass": False,
        "source_sha256": "a" * 64,
    }
    a_pass = dict(a_fail, exit_code=0, independent_verified_pass=True)
    assert se.compute_artifact_manifest_hash([a_fail]) != se.compute_artifact_manifest_hash(
        [a_pass]
    )

    raw = b"verified output bytes"
    good_art = {"task_id": "t-1", "source_sha256": se.sha256_bytes(raw)}
    assert se.verify_artifact_source_bytes(good_art, raw) == good_art["source_sha256"]
    with pytest.raises(se.StorageCorruptionError):
        se.verify_artifact_source_bytes(good_art, b"tampered bytes")


def test_remediation_strict_cell_schema_blocks_secret_in_exit_code_and_nested_summary(
    tmp_path: pathlib.Path,
) -> None:
    store = tmp_path / "strict_ledger"
    with pytest.raises(ValueError, match="exit_code"):
        se.append_cell_result_jsonl(
            store,
            {"task_id": "safe-task", "exit_code": "OPENAI_API_KEY=sk-1234567890abcdef"},
            allowed_root=tmp_path,
        )
    with pytest.raises(ValueError, match="nested"):
        se.append_cell_result_jsonl(
            store,
            {
                "task_id": "safe-task",
                "exit_code": 0,
                "redacted_error_summary": {"secret": "Bearer eyJhbGciOiJIUzI1NiJ9.abcdef"},
            },
            allowed_root=tmp_path,
        )
    assert not (store / "cell_results.jsonl").exists()


def test_remediation_per_candidate_metrics_paired_deltas_and_auth_binding(
    tmp_path: pathlib.Path,
) -> None:
    auth = {
        "authorized_by": "arnav",
        "authorization_reason": "Independent release v2",
        "authorized_at_utc": "2026-12-22T02:00:00+00:00",
    }
    m1 = se.create_benchmark_manifest(benchmark_name="b1", tasks=_sample_tasks())
    m2 = se.create_benchmark_manifest(
        benchmark_name="b2",
        tasks=_sample_tasks(),
        supersedes_benchmark_id=m1["benchmark_id"],
        human_authorization=auth,
    )
    # Tampering with human_authorization invalidates benchmark_id
    m2_tampered = dict(m2)
    m2_tampered["human_authorization"] = dict(auth, authorized_by="mallory")
    with pytest.raises(se.StorageCorruptionError, match="benchmark_id mismatch"):
        se.validate_benchmark_manifest(m2_tampered)

    # Two-candidate campaign: passing arm must NOT mask failing arm
    c_good = se.compute_candidate_config_hash(
        baseline_content_sha256="0" * 64,
        candidate_content_sha256="1" * 64,
        provider="opencode",
        model_id="m",
        model_version="1.0",
        execution_config={},
    )
    c_bad = se.compute_candidate_config_hash(
        baseline_content_sha256="0" * 64,
        candidate_content_sha256="2" * 64,
        provider="opencode",
        model_id="m",
        model_version="1.0",
        execution_config={},
    )
    camp = se.freeze_campaign(
        benchmark_manifest=m2,
        candidate_config_hashes=[c_good, c_bad],
        evaluation_plan={"experiment_mode": "ab_instruction", "eval_seed": 42},
        evaluation_criteria_sha256="c" * 64,
    )
    holdout_tasks = [t for t in m2["tasks"] if t["split"] == "holdout"]
    artifacts: list[dict[str, Any]] = []
    for idx, t in enumerate(holdout_tasks):
        artifacts.append(
            {
                "task_id": t["task_id"],
                "cluster_id": t["cluster_id"],
                "candidate_config_hash": c_good,
                "exit_code": 0,
                "execution_started": True,
                "independent_verified_pass": True,
                "source_sha256": f"1{idx:063x}",
            }
        )
        artifacts.append(
            {
                "task_id": t["task_id"],
                "cluster_id": t["cluster_id"],
                "candidate_config_hash": c_bad,
                "exit_code": 1,
                "execution_started": True,
                "independent_verified_pass": False,
                "source_sha256": f"2{idx:063x}",
            }
        )
    rep = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=m2,
        artifacts=artifacts,
        recorded_criteria_sha256="c" * 64,
        registry=se.HoldoutCampaignRegistry(tmp_path / "per_cand_reg"),
        artifact_bytes_by_source_sha=_bind_bytes(artifacts),
    )
    assert rep["per_candidate_metrics"][c_good]["final_verified_success"]["value"] == 1.0
    assert rep["per_candidate_metrics"][c_bad]["final_verified_success"]["value"] == 0.0
    assert len(rep["paired_comparisons"]) == 1
    assert abs(rep["paired_comparisons"][0]["delta_pass_rate"]) == 1.0

    # Experiment ID determinism
    e1 = se.compute_experiment_id(
        benchmark_id=m2["benchmark_id"],
        baseline_version_id="sha256:base",
        candidate_version_id="sha256:cand",
        baseline_content_sha256="0" * 64,
        candidate_content_sha256="1" * 64,
        models=[{"provider": "opencode", "model_id": "m", "model_version": "1.0"}],
        execution_config={"timeout_s": 120},
        evaluation_criteria_sha256="c" * 64,
        experiment_mode="ab_instruction",
        split_seed=42,
        eval_seed=42,
    )
    e2 = se.compute_experiment_id(
        benchmark_id=m2["benchmark_id"],
        baseline_version_id="sha256:base",
        candidate_version_id="sha256:cand",
        baseline_content_sha256="0" * 64,
        candidate_content_sha256="1" * 64,
        models=[{"provider": "opencode", "model_id": "m", "model_version": "1.0"}],
        execution_config={"timeout_s": 240},
        evaluation_criteria_sha256="c" * 64,
        experiment_mode="ab_instruction",
        split_seed=42,
        eval_seed=42,
    )
    assert e1 != e2


def test_remediation_crash_recovery_multi_rep_and_source_byte_gate(
    tmp_path: pathlib.Path,
) -> None:
    manifest, camp_a, c_a = _make_campaign_and_manifest(candidate_seed="crash-A")
    _, camp_b, _ = _make_campaign_and_manifest(candidate_seed="crash-B")
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]

    artifacts: list[dict[str, Any]] = []
    for t in holdout_tasks:
        artifacts.append(
            {
                "task_id": t["task_id"],
                "cluster_id": t["cluster_id"],
                "candidate_config_hash": c_a,
                "repetition_index": 0,
                "attempt_index": 0,
                "exit_code": 0,
                "execution_started": True,
                "independent_verified_pass": True,
            }
        )
    raw_by_sha = _bind_bytes(artifacts)

    art_hash = se.compute_artifact_manifest_hash(artifacts)

    bad_reg = se.HoldoutCampaignRegistry(tmp_path / "spoof_reg")
    bad_bytes = dict(raw_by_sha)
    first_sha = next(iter(bad_bytes))
    bad_bytes[first_sha] = b"tampered"

    # Missing artifact_bytes_by_source_sha argument rejected (mandatory parameter)
    with pytest.raises(TypeError):
        se.evaluate_campaign_batch(
            campaign=camp_a,
            benchmark_manifest=manifest,
            artifacts=artifacts,
            recorded_criteria_sha256="c" * 64,
            registry=bad_reg,
        )

    # Missing raw bytes for an artifact rejected BEFORE registry mutation
    incomplete_bytes = dict(raw_by_sha)
    incomplete_bytes.pop(first_sha)
    with pytest.raises(se.StorageCorruptionError, match="Missing artifact bytes"):
        se.evaluate_campaign_batch(
            campaign=camp_a,
            benchmark_manifest=manifest,
            artifacts=artifacts,
            recorded_criteria_sha256="c" * 64,
            registry=bad_reg,
            artifact_bytes_by_source_sha=incomplete_bytes,
        )
    assert bad_reg.read_snapshot()["entries"] == {}

    # Spoofed artifact bytes rejected BEFORE registry mutation
    with pytest.raises(se.StorageCorruptionError):
        se.evaluate_campaign_batch(
            campaign=camp_a,
            benchmark_manifest=manifest,
            artifacts=artifacts,
            recorded_criteria_sha256="c" * 64,
            registry=bad_reg,
            artifact_bytes_by_source_sha=bad_bytes,
        )
    assert bad_reg.read_snapshot()["entries"] == {}

    # Simulated crash: LEASED_IN_PROGRESS persisted, evaluation never finished
    reg = se.HoldoutCampaignRegistry(tmp_path / "crash_reg")
    reg.register_or_resume_campaign(camp_a, artifact_manifest_hash=art_hash)

    # Different campaign blocked while crashed in LEASED_IN_PROGRESS
    with pytest.raises(se.HoldoutReuseError):
        reg.register_or_resume_campaign(camp_b)

    # Same campaign resumes cleanly and transitions to CONSUMED
    rep = se.evaluate_campaign_batch(
        campaign=camp_a,
        benchmark_manifest=manifest,
        artifacts=artifacts,
        recorded_criteria_sha256="c" * 64,
        registry=reg,
        artifact_bytes_by_source_sha=raw_by_sha,
    )
    assert rep["status"] == "READY_FOR_HUMAN_APPROVAL"
    assert (
        reg.read_snapshot()["entries"][camp_a["holdout_manifest_hash"]]["state"] == "CONSUMED"
    )

    # After CONSUMED, retrying evaluate_campaign_batch with same campaign returns stored report
    replayed = se.evaluate_campaign_batch(
        campaign=camp_a,
        benchmark_manifest=manifest,
        artifacts=artifacts,
        recorded_criteria_sha256="c" * 64,
        registry=reg,
        artifact_bytes_by_source_sha=raw_by_sha,
    )
    assert replayed == rep
    # Different campaign is still blocked
    with pytest.raises(se.HoldoutReuseError):
        se.evaluate_campaign_batch(
            campaign=camp_b,
            benchmark_manifest=manifest,
            artifacts=[],
            recorded_criteria_sha256="c" * 64,
            registry=reg,
            artifact_bytes_by_source_sha={},
        )

    # Multi-repetition paired comparison preserves both rep=0 and rep=1 distinctly
    c_1 = se.compute_candidate_config_hash(
        baseline_content_sha256="0" * 64,
        candidate_content_sha256="1" * 64,
        provider="opencode",
        model_id="m",
        model_version="1.0",
        execution_config={"repetitions": 2},
    )
    c_2 = se.compute_candidate_config_hash(
        baseline_content_sha256="0" * 64,
        candidate_content_sha256="2" * 64,
        provider="opencode",
        model_id="m",
        model_version="1.0",
        execution_config={"repetitions": 2},
    )
    camp_rep = se.freeze_campaign(
        benchmark_manifest=manifest,
        candidate_config_hashes=[c_1, c_2],
        evaluation_plan={"experiment_mode": "ab_instruction", "eval_seed": 42},
        evaluation_criteria_sha256="c" * 64,
        expected_repetitions=2,
    )
    multi_arts: list[dict[str, Any]] = []
    for idx, t in enumerate(holdout_tasks):
        for rep_i in (0, 1):
            multi_arts.append(
                {
                    "task_id": t["task_id"],
                    "cluster_id": t["cluster_id"],
                    "candidate_config_hash": c_1,
                    "repetition_index": rep_i,
                    "attempt_index": 0,
                    "exit_code": 0,
                    "execution_started": True,
                    "independent_verified_pass": rep_i == 0,  # 50% across reps!
                    "source_sha256": f"3{idx}{rep_i:062d}",
                }
            )
            multi_arts.append(
                {
                    "task_id": t["task_id"],
                    "cluster_id": t["cluster_id"],
                    "candidate_config_hash": c_2,
                    "repetition_index": rep_i,
                    "attempt_index": 0,
                    "exit_code": 0,
                    "execution_started": True,
                    "independent_verified_pass": True,  # 100% across reps!
                    "source_sha256": f"4{idx}{rep_i:062d}",
                }
            )
    rep_multi = se.evaluate_campaign_batch(
        campaign=camp_rep,
        benchmark_manifest=manifest,
        artifacts=multi_arts,
        recorded_criteria_sha256="c" * 64,
        registry=se.HoldoutCampaignRegistry(tmp_path / "multi_rep_reg"),
        artifact_bytes_by_source_sha=_bind_bytes(multi_arts),
    )
    pair = rep_multi["paired_comparisons"][0]
    assert pair["matched_pair_count"] == len(holdout_tasks) * 2
    assert pair["matched_task_count"] == len(holdout_tasks)
    assert abs(pair["delta_pass_rate"]) == 0.5


# ---------------------------------------------------------------------------
# 8. Regression tests for Final 5 Evaluation Integrity & Recovery Findings
# ---------------------------------------------------------------------------


def test_final_1_incomplete_batch_reconciliation_and_no_replacement(
    tmp_path: pathlib.Path,
) -> None:
    tasks = [
        {
            "task_id": f"rec-{i}",
            "cluster_id": f"rc-{i // 2}",
            "base_commit_oid": "a" * 40,
            "verification_cmd_sha256": "b" * 64,
            "record_sha256": f"5{i:063x}",
        }
        for i in range(10)
    ]
    manifest, camp, ch = _make_campaign_and_manifest(tasks=tasks, candidate_seed="recon")
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]
    assert len(holdout_tasks) >= 2

    reg = se.HoldoutCampaignRegistry(tmp_path / "recon_reg")
    full_arts = [
        {
            "task_id": t["task_id"],
            "cluster_id": t["cluster_id"],
            "candidate_config_hash": ch,
            "repetition_index": 0,
            "attempt_index": 0,
            "exit_code": 0,
            "execution_started": True,
            "independent_verified_pass": True,
        }
        for t in holdout_tasks
    ]
    full_bytes = _bind_bytes(full_arts)

    # Step 1: Partial batch -> INCOMPLETE_NEEDS_RECONCILIATION
    first_only = [full_arts[0]]
    first_bytes = {full_arts[0]["source_sha256"]: full_bytes[full_arts[0]["source_sha256"]]}
    rep_partial = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=manifest,
        artifacts=first_only,
        recorded_criteria_sha256="c" * 64,
        registry=reg,
        artifact_bytes_by_source_sha=first_bytes,
    )
    assert rep_partial["status"] == "INCOMPLETE_NEEDS_RECONCILIATION"

    # Step 2: Attempting to replace already-ingested cell fails closed
    replaced_art = dict(full_arts[0], independent_verified_pass=False, exit_code=1)
    replaced_bytes = _bind_bytes([replaced_art])
    with pytest.raises(se.HoldoutCandidateMismatchError, match="replace already-ingested"):
        se.evaluate_campaign_batch(
            campaign=camp,
            benchmark_manifest=manifest,
            artifacts=[replaced_art],
            recorded_criteria_sha256="c" * 64,
            registry=reg,
            artifact_bytes_by_source_sha=replaced_bytes,
        )

    # Step 3: Supplying ONLY the missing cells reconciles incrementally to CONSUMED
    missing_only = full_arts[1:]
    missing_bytes = {
        a["source_sha256"]: full_bytes[a["source_sha256"]] for a in missing_only
    }
    rep_done = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=manifest,
        artifacts=missing_only,
        recorded_criteria_sha256="c" * 64,
        registry=reg,
        artifact_bytes_by_source_sha=missing_bytes,
    )
    assert rep_done["status"] == "READY_FOR_HUMAN_APPROVAL"
    assert rep_done["metrics"]["final_verified_success"]["denominator"] == len(holdout_tasks)
    assert reg.read_snapshot()["entries"][camp["holdout_manifest_hash"]]["state"] == "CONSUMED"


def test_final_2_retry_resolution_order_independence_and_missing_reps(
    tmp_path: pathlib.Path,
) -> None:
    manifest, camp, ch = _make_campaign_and_manifest(candidate_seed="retry-order")
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]

    ordered: list[dict[str, Any]] = []
    for t in holdout_tasks:
        # Attempt 0 fails; attempt 1 passes -> first_pass=0.0, final_pass=1.0, denom=1 per trial
        ordered.append(
            {
                "task_id": t["task_id"],
                "cluster_id": t["cluster_id"],
                "candidate_config_hash": ch,
                "repetition_index": 0,
                "attempt_index": 0,
                "exit_code": 1,
                "execution_started": True,
                "independent_verified_pass": False,
            }
        )
        ordered.append(
            {
                "task_id": t["task_id"],
                "cluster_id": t["cluster_id"],
                "candidate_config_hash": ch,
                "repetition_index": 0,
                "attempt_index": 1,
                "exit_code": 0,
                "execution_started": True,
                "independent_verified_pass": True,
            }
        )
    raw_map = _bind_bytes(ordered)
    reversed_arts = list(reversed(ordered))

    rep_fwd = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=manifest,
        artifacts=ordered,
        recorded_criteria_sha256="c" * 64,
        registry=se.HoldoutCampaignRegistry(tmp_path / "fwd"),
        artifact_bytes_by_source_sha=raw_map,
    )
    rep_rev = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=manifest,
        artifacts=reversed_arts,
        recorded_criteria_sha256="c" * 64,
        registry=se.HoldoutCampaignRegistry(tmp_path / "rev"),
        artifact_bytes_by_source_sha=raw_map,
    )
    assert rep_fwd["evaluation_id"] == rep_rev["evaluation_id"]
    assert rep_fwd["metrics"]["first_pass_success"]["value"] == 0.0
    assert rep_fwd["metrics"]["final_verified_success"]["value"] == 1.0
    assert rep_fwd["metrics"]["final_verified_success"]["denominator"] == len(holdout_tasks)
    assert rep_rev["metrics"]["first_pass_success"]["value"] == 0.0
    assert rep_rev["metrics"]["final_verified_success"]["value"] == 1.0

    # Missing expected repetition -> INCOMPLETE_NEEDS_RECONCILIATION
    camp_2rep = se.freeze_campaign(
        benchmark_manifest=manifest,
        candidate_config_hashes=[ch],
        evaluation_plan={"experiment_mode": "ab_instruction", "eval_seed": 42},
        evaluation_criteria_sha256="c" * 64,
        expected_repetitions=2,
    )
    rep_miss = se.evaluate_campaign_batch(
        campaign=camp_2rep,
        benchmark_manifest=manifest,
        artifacts=ordered,
        recorded_criteria_sha256="c" * 64,
        registry=se.HoldoutCampaignRegistry(tmp_path / "miss_rep"),
        artifact_bytes_by_source_sha=raw_map,
    )
    assert rep_miss["status"] == "INCOMPLETE_NEEDS_RECONCILIATION"
    assert len(rep_miss["missing_pairs"]) == len(holdout_tasks)
    assert all(p["repetition_index"] == 1 for p in rep_miss["missing_pairs"])


def test_final_3_artifact_envelope_rejects_modified_outcome_fields(
    tmp_path: pathlib.Path,
) -> None:
    manifest, camp, ch = _make_campaign_and_manifest(candidate_seed="env-tamper")
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]
    art = {
        "task_id": holdout_tasks[0]["task_id"],
        "cluster_id": holdout_tasks[0]["cluster_id"],
        "candidate_config_hash": ch,
        "repetition_index": 0,
        "attempt_index": 0,
        "exit_code": 1,
        "execution_started": True,
        "independent_verified_pass": False,
    }
    raw, sha = se.encode_artifact_envelope(art)
    tampered = dict(art, source_sha256=sha, exit_code=0, independent_verified_pass=True)
    reg = se.HoldoutCampaignRegistry(tmp_path / "env_reg")
    with pytest.raises(se.StorageCorruptionError, match="envelope mismatch"):
        se.evaluate_campaign_batch(
            campaign=camp,
            benchmark_manifest=manifest,
            artifacts=[tampered],
            recorded_criteria_sha256="c" * 64,
            registry=reg,
            artifact_bytes_by_source_sha={sha: raw},
        )
    assert reg.read_snapshot()["entries"] == {}


def test_final_4_integrated_factorial_2x2_and_experiment_id(tmp_path: pathlib.Path) -> None:
    manifest = se.create_benchmark_manifest(benchmark_name="fact", tasks=_sample_tasks())
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]

    def _ch(seed: str) -> str:
        return str(
            se.compute_candidate_config_hash(
                baseline_content_sha256="0" * 64,
                candidate_content_sha256=se.sha256_bytes(seed.encode()),
                provider="opencode",
                model_id="m",
                model_version="1.0",
                execution_config={},
            )
        )

    i0_m0, i1_m0, i0_m1, i1_m1 = _ch("00"), _ch("10"), _ch("01"), _ch("11")
    roles = {"I0_M0": i0_m0, "I1_M0": i1_m0, "I0_M1": i0_m1, "I1_M1": i1_m1}

    # Missing role rejected
    with pytest.raises(se.IncomparableExperimentError, match="factorial_roles"):
        se.freeze_campaign(
            benchmark_manifest=manifest,
            candidate_config_hashes=list(roles.values()),
            evaluation_plan={"experiment_mode": "factorial_2x2", "eval_seed": 42},
            evaluation_criteria_sha256="c" * 64,
        )

    camp = se.freeze_campaign(
        benchmark_manifest=manifest,
        candidate_config_hashes=list(roles.values()),
        evaluation_plan={"experiment_mode": "factorial_2x2", "eval_seed": 42},
        evaluation_criteria_sha256="c" * 64,
        factorial_roles=roles,
    )
    assert camp["experiment_id"].startswith("exp:")

    # Rates: I0_M0=0, I1_M0=1, I0_M1=0, I1_M1=1 -> d_inst=1.0, d_model=0.0, d_inter=0.0
    arts: list[dict[str, Any]] = []
    for role, ch_id in roles.items():
        passes = role.startswith("I1")
        for t in holdout_tasks:
            arts.append(
                {
                    "task_id": t["task_id"],
                    "cluster_id": t["cluster_id"],
                    "candidate_config_hash": ch_id,
                    "repetition_index": 0,
                    "attempt_index": 0,
                    "exit_code": 0 if passes else 1,
                    "execution_started": True,
                    "independent_verified_pass": passes,
                }
            )
    rep = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=manifest,
        artifacts=arts,
        recorded_criteria_sha256="c" * 64,
        registry=se.HoldoutCampaignRegistry(tmp_path / "fact_reg"),
        artifact_bytes_by_source_sha=_bind_bytes(arts),
        trials_evaluated_count=4,
    )
    assert rep["experiment_id"] == camp["experiment_id"]
    assert rep["trials_evaluated_count"] == 4
    fx = rep["factorial_decomposition"]
    assert fx == {"delta_instruction": 1.0, "delta_model": 0.0, "delta_interaction": 0.0}


def test_final_5_durable_report_persistence_and_read_recovery(tmp_path: pathlib.Path) -> None:
    manifest, camp_a, ch_a = _make_campaign_and_manifest(candidate_seed="durable-A")
    _, camp_b, _ = _make_campaign_and_manifest(candidate_seed="durable-B")
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]
    arts = [
        {
            "task_id": t["task_id"],
            "cluster_id": t["cluster_id"],
            "candidate_config_hash": ch_a,
            "repetition_index": 0,
            "attempt_index": 0,
            "exit_code": 0,
            "execution_started": True,
            "independent_verified_pass": True,
        }
        for t in holdout_tasks
    ]
    raw_map = _bind_bytes(arts)
    reg = se.HoldoutCampaignRegistry(tmp_path / "dur_reg")
    rep = se.evaluate_campaign_batch(
        campaign=camp_a,
        benchmark_manifest=manifest,
        artifacts=arts,
        recorded_criteria_sha256="c" * 64,
        registry=reg,
        artifact_bytes_by_source_sha=raw_map,
    )
    assert rep["status"] == "READY_FOR_HUMAN_APPROVAL"

    # Simulated crash recovery: read exact stored report without re-evaluating
    recovered = reg.read_final_report(
        camp_a["holdout_manifest_hash"], campaign_id=camp_a["campaign_id"]
    )
    assert recovered == rep

    # Different campaign cannot read or reuse report
    with pytest.raises(se.HoldoutReuseError):
        reg.read_final_report(camp_a["holdout_manifest_hash"], campaign_id=camp_b["campaign_id"])

    # Corrupting persisted report fails closed
    entry = reg.read_snapshot()["entries"][camp_a["holdout_manifest_hash"]]
    (reg.store_dir / entry["report_rel_path"]).write_text("{corrupt", encoding="utf-8")
    with pytest.raises(se.StorageCorruptionError):
        reg.read_final_report(camp_a["holdout_manifest_hash"], campaign_id=camp_a["campaign_id"])


def test_review_closure_strict_types_rep_bounds_and_distinct_factorial(
    tmp_path: pathlib.Path,
) -> None:
    manifest, camp, ch = _make_campaign_and_manifest(candidate_seed="strict-close")
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]

    # 1. String "false" for boolean flags MUST be rejected before registry mutation
    bad_type_art = {
        "task_id": holdout_tasks[0]["task_id"],
        "cluster_id": holdout_tasks[0]["cluster_id"],
        "candidate_config_hash": ch,
        "repetition_index": 0,
        "attempt_index": 0,
        "exit_code": 0,
        "execution_started": "false",
        "independent_verified_pass": "false",
    }
    raw_bad, sha_bad = se.encode_artifact_envelope(bad_type_art)
    bad_type_art["source_sha256"] = sha_bad
    reg_type = se.HoldoutCampaignRegistry(tmp_path / "type_reg")
    with pytest.raises(se.StorageCorruptionError, match="must be a bool"):
        se.evaluate_campaign_batch(
            campaign=camp,
            benchmark_manifest=manifest,
            artifacts=[bad_type_art],
            recorded_criteria_sha256="c" * 64,
            registry=reg_type,
            artifact_bytes_by_source_sha={sha_bad: raw_bad},
        )
    assert reg_type.read_snapshot()["entries"] == {}

    # 2. Float expected_repetitions rejected; out-of-range repetition_index=500 rejected
    with pytest.raises(ValueError, match="integer >= 1"):
        se.freeze_campaign(
            benchmark_manifest=manifest,
            candidate_config_hashes=[ch],
            evaluation_plan={"experiment_mode": "ab_instruction", "eval_seed": 42},
            evaluation_criteria_sha256="c" * 64,
            expected_repetitions=1.5,
        )

    rep_500 = {
        "task_id": holdout_tasks[0]["task_id"],
        "cluster_id": holdout_tasks[0]["cluster_id"],
        "candidate_config_hash": ch,
        "repetition_index": 500,
        "attempt_index": 0,
        "exit_code": 0,
        "execution_started": True,
        "independent_verified_pass": True,
    }
    rep_500_bytes = _bind_bytes([rep_500])
    with pytest.raises(se.IncomparableExperimentError, match="outside expected range"):
        se.evaluate_campaign_batch(
            campaign=camp,
            benchmark_manifest=manifest,
            artifacts=[rep_500],
            recorded_criteria_sha256="c" * 64,
            registry=se.HoldoutCampaignRegistry(tmp_path / "rep500_reg"),
            artifact_bytes_by_source_sha=rep_500_bytes,
        )

    # 3. Four identical factorial roles rejected
    with pytest.raises(se.IncomparableExperimentError, match="four distinct"):
        se.freeze_campaign(
            benchmark_manifest=manifest,
            candidate_config_hashes=[ch],
            evaluation_plan={"experiment_mode": "factorial_2x2", "eval_seed": 42},
            evaluation_criteria_sha256="c" * 64,
            factorial_roles={"I0_M0": ch, "I1_M0": ch, "I0_M1": ch, "I1_M1": ch},
        )


# ---------------------------------------------------------------------------
# 9. Final integrity regression tests (Findings A, B, C + schema tightening)
# ---------------------------------------------------------------------------


def test_finding_a_decoded_cluster_validated_when_outer_omitted(tmp_path: pathlib.Path) -> None:
    manifest, camp, ch = _make_campaign_and_manifest(candidate_seed="find-a")
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]

    # Outer artifact omits cluster_id; decoded envelope contains forged wrong cluster_id
    forged_env = {
        "task_id": holdout_tasks[0]["task_id"],
        "cluster_id": "forged-wrong-cluster",
        "candidate_config_hash": ch,
        "repetition_index": 0,
        "attempt_index": 0,
        "exit_code": 0,
        "execution_started": True,
        "independent_verified_pass": True,
    }
    raw_forged, sha_forged = se.encode_artifact_envelope(forged_env)
    outer_without_cluster = {
        "task_id": holdout_tasks[0]["task_id"],
        "candidate_config_hash": ch,
        "repetition_index": 0,
        "attempt_index": 0,
        "exit_code": 0,
        "execution_started": True,
        "independent_verified_pass": True,
        "source_sha256": sha_forged,
    }
    reg_bad = se.HoldoutCampaignRegistry(tmp_path / "find_a_bad")
    with pytest.raises(se.IncomparableExperimentError, match="Decoded artifact cluster_id"):
        se.evaluate_campaign_batch(
            campaign=camp,
            benchmark_manifest=manifest,
            artifacts=[outer_without_cluster],
            recorded_criteria_sha256="c" * 64,
            registry=reg_bad,
            artifact_bytes_by_source_sha={sha_forged: raw_forged},
        )
    assert reg_bad.read_snapshot()["entries"] == {}

    # Valid outer + decoded matching cluster_id passes
    ok_arts = [
        {
            "task_id": t["task_id"],
            "cluster_id": t["cluster_id"],
            "candidate_config_hash": ch,
            "repetition_index": 0,
            "attempt_index": 0,
            "exit_code": 0,
            "execution_started": True,
            "independent_verified_pass": True,
        }
        for t in holdout_tasks
    ]
    ok_bytes = _bind_bytes(ok_arts)
    reg_ok = se.HoldoutCampaignRegistry(tmp_path / "find_a_ok")
    rep = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=manifest,
        artifacts=ok_arts,
        recorded_criteria_sha256="c" * 64,
        registry=reg_ok,
        artifact_bytes_by_source_sha=ok_bytes,
    )
    assert rep["status"] == "READY_FOR_HUMAN_APPROVAL"
    assert reg_ok.read_snapshot()["entries"][camp["holdout_manifest_hash"]]["state"] == "CONSUMED"


def test_finding_b_complete_campaign_identity_validation(tmp_path: pathlib.Path) -> None:
    manifest, camp, ch = _make_campaign_and_manifest(candidate_seed="find-b")
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]
    se.validate_campaign(camp, manifest)

    # Every tampering case retains old campaign_id and MUST fail closed
    tamper_cases = [
        ("expected_repetitions", 2),
        ("factorial_roles", {"I0_M0": ch}),
        ("experiment_mode", "model_comparison"),
        ("evaluation_criteria_sha256", "d" * 64),
        ("experiment_id", "exp:" + "f" * 64),
        ("holdout_task_ids", list(camp["holdout_task_ids"])[:-1]),
        ("holdout_cluster_ids", ["altered-cluster"]),
        ("holdout_record_sha256s", ["0" * 64]),
    ]
    for key, bad_val in tamper_cases:
        tampered = dict(camp)
        tampered[key] = bad_val
        reg_t = se.HoldoutCampaignRegistry(tmp_path / f"reg_{key}")
        with pytest.raises((se.HoldoutCandidateMismatchError, se.IncomparableExperimentError)):
            se.evaluate_campaign_batch(
                campaign=tampered,
                benchmark_manifest=manifest,
                artifacts=[],
                recorded_criteria_sha256="c" * 64,
                registry=reg_t,
                artifact_bytes_by_source_sha={},
            )
        assert reg_t.read_snapshot()["entries"] == {}

    # Untouched campaign evaluates & consumes normally
    arts = [
        {
            "task_id": t["task_id"],
            "cluster_id": t["cluster_id"],
            "candidate_config_hash": ch,
            "repetition_index": 0,
            "attempt_index": 0,
            "exit_code": 0,
            "execution_started": True,
            "independent_verified_pass": True,
        }
        for t in holdout_tasks
    ]
    raw_map = _bind_bytes(arts)
    reg_ok = se.HoldoutCampaignRegistry(tmp_path / "find_b_ok")
    rep = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=manifest,
        artifacts=arts,
        recorded_criteria_sha256="c" * 64,
        registry=reg_ok,
        artifact_bytes_by_source_sha=raw_map,
    )
    assert rep["status"] == "READY_FOR_HUMAN_APPROVAL"

    # Consumed-report recovery using a modified campaign object MUST fail closed
    tampered_consumed = dict(camp, expected_repetitions=5)
    with pytest.raises(se.HoldoutCandidateMismatchError):
        se.evaluate_campaign_batch(
            campaign=tampered_consumed,
            benchmark_manifest=manifest,
            artifacts=arts,
            recorded_criteria_sha256="c" * 64,
            registry=reg_ok,
            artifact_bytes_by_source_sha=raw_map,
        )


def test_finding_c_legacy_manifest_binding_cannot_be_bypassed_by_cells(
    tmp_path: pathlib.Path,
) -> None:
    _, camp, ch = _make_campaign_and_manifest(candidate_seed="find-c")
    legacy_hash = "e" * 64
    reg = se.HoldoutCampaignRegistry(tmp_path / "legacy_reg")
    reg.register_or_resume_campaign(camp, artifact_manifest_hash=legacy_hash)

    # Attempt cell-based reconciliation WITHOUT matching legacy manifest hash -> MUST reject
    cell_key = f"{ch}|t-0|r0|a0"
    with pytest.raises(se.HoldoutCandidateMismatchError, match="Legacy manifest bindings"):
        reg.register_or_resume_campaign(camp, ingested_cell_hashes={cell_key: "1" * 64})
    hh = camp["holdout_manifest_hash"]
    assert reg.read_snapshot()["entries"][hh]["ingested_cell_hashes"] == {}

    # Attempt cell-based reconciliation with DIFFERENT manifest hash -> MUST reject
    with pytest.raises(se.HoldoutCandidateMismatchError, match="Legacy manifest bindings"):
        reg.register_or_resume_campaign(
            camp,
            artifact_manifest_hash="f" * 64,
            ingested_cell_hashes={cell_key: "1" * 64},
        )
    assert reg.read_snapshot()["entries"][hh]["ingested_cell_hashes"] == {}

    # Compatible path: matching legacy manifest hash succeeds
    dec = reg.register_or_resume_campaign(camp, artifact_manifest_hash=legacy_hash)
    assert dec.action == "resumed"

    # Separate new cell-based registry still supports append-only reconciliation & blocks replace
    reg_new = se.HoldoutCampaignRegistry(tmp_path / "new_cell_reg")
    reg_new.register_or_resume_campaign(camp, ingested_cell_hashes={cell_key: "1" * 64})
    cell_key_2 = f"{ch}|t-1|r0|a0"
    reg_new.register_or_resume_campaign(camp, ingested_cell_hashes={cell_key_2: "2" * 64})
    with pytest.raises(se.HoldoutCandidateMismatchError, match="replace already-ingested"):
        reg_new.register_or_resume_campaign(camp, ingested_cell_hashes={cell_key: "9" * 64})


def test_schema_tightening_null_bool_negative_indices_and_nonfinite_floats() -> None:
    base = {
        "task_id": "t-0",
        "cluster_id": "c-0",
        "candidate_config_hash": "a" * 64,
        "exit_code": 0,
        "execution_started": True,
        "independent_verified_pass": True,
    }
    # Omitted repetition_index / attempt_index allowed (defaults to 0)
    raw_omit, sha_omit = se.encode_artifact_envelope(base)
    decoded_omit = se.verify_artifact_envelope(dict(base, source_sha256=sha_omit), raw_omit)
    assert "repetition_index" not in decoded_omit
    assert "attempt_index" not in decoded_omit

    # Explicit null, bool, and negative indices MUST fail closed
    for idx_field in ("repetition_index", "attempt_index"):
        for bad_val in (None, True, False, -1):
            bad = dict(base)
            bad[idx_field] = bad_val
            raw_bad, sha_bad = se.encode_artifact_envelope(bad)
            with pytest.raises(se.StorageCorruptionError, match="non-negative int"):
                se.verify_artifact_envelope(dict(bad, source_sha256=sha_bad), raw_bad)

    # Non-finite and negative numeric outcome fields rejected in canonical_json & validator
    for bad_num in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            se.canonical_json({"duration_s": bad_num})
    for bad_num in (float("nan"), float("inf"), float("-inf"), -0.1):
        with pytest.raises(ValueError):
            se._validate_cell_value("duration_s", bad_num)
        with pytest.raises(ValueError):
            se._validate_cell_value("actual_cost_usd", bad_num)


# ---------------------------------------------------------------------------
# 10. Final 5 edge-case closure tests (A, B, C, D, E)
# ---------------------------------------------------------------------------


def test_edge_case_a_outer_index_null_bool_and_mismatch_rejected() -> None:
    base = {
        "task_id": "t-0",
        "cluster_id": "c-0",
        "candidate_config_hash": "a" * 64,
        "exit_code": 0,
        "execution_started": True,
        "independent_verified_pass": True,
    }
    raw_omit, sha_omit = se.encode_artifact_envelope(base)
    # Omitted outer and decoded indices pass (default to 0)
    decoded = se.verify_artifact_envelope(dict(base, source_sha256=sha_omit), raw_omit)
    assert "repetition_index" not in decoded
    assert "attempt_index" not in decoded

    # Outer explicit None, False, True when decoded omits index MUST fail closed
    for idx_field, bad_val in (
        ("repetition_index", None),
        ("attempt_index", None),
        ("repetition_index", False),
        ("attempt_index", True),
    ):
        outer = dict(base, source_sha256=sha_omit)
        outer[idx_field] = bad_val
        with pytest.raises(se.StorageCorruptionError):
            se.verify_artifact_envelope(outer, raw_omit)

    # Outer False vs decoded 0 (Python False == 0) MUST fail closed
    base_zero = dict(base, repetition_index=0, attempt_index=0)
    raw_zero, sha_zero = se.encode_artifact_envelope(base_zero)
    outer_false = dict(base_zero, source_sha256=sha_zero, repetition_index=False)
    with pytest.raises(se.StorageCorruptionError):
        se.verify_artifact_envelope(outer_false, raw_zero)

    # Conflicting outer vs decoded index values MUST fail closed
    outer_conflict = dict(base_zero, source_sha256=sha_zero, repetition_index=1)
    with pytest.raises(se.StorageCorruptionError):
        se.verify_artifact_envelope(outer_conflict, raw_zero)


def test_edge_case_b_eval_split_policy_persisted_and_validated() -> None:
    manifest = se.create_benchmark_manifest(benchmark_name="pol", tasks=_sample_tasks())
    ch = se.compute_candidate_config_hash(
        baseline_content_sha256="0" * 64,
        candidate_content_sha256="1" * 64,
        provider="opencode",
        model_id="m",
        model_version="1.0",
        execution_config={},
    )
    camp_def = se.freeze_campaign(
        benchmark_manifest=manifest,
        candidate_config_hashes=[ch],
        evaluation_plan={"experiment_mode": "ab_instruction", "eval_seed": 42},
        evaluation_criteria_sha256="c" * 64,
    )
    assert camp_def["eval_split_policy"] == se.DEFAULT_EVAL_SPLIT_POLICY
    se.validate_campaign(camp_def, manifest)

    camp_custom = se.freeze_campaign(
        benchmark_manifest=manifest,
        candidate_config_hashes=[ch],
        evaluation_plan={
            "experiment_mode": "ab_instruction",
            "eval_seed": 42,
            "eval_split_policy": "strict_cluster_holdout_v2",
        },
        evaluation_criteria_sha256="c" * 64,
    )
    assert camp_custom["eval_split_policy"] == "strict_cluster_holdout_v2"
    se.validate_campaign(camp_custom, manifest)
    assert camp_def["campaign_id"] != camp_custom["campaign_id"]

    # Tampered policy while retaining original campaign_id MUST fail closed
    tampered = dict(camp_custom, eval_split_policy="tampered_policy")
    with pytest.raises(se.HoldoutCandidateMismatchError):
        se.validate_campaign(tampered, manifest)


def test_edge_case_c_strict_allow_nan_false_everywhere(tmp_path: pathlib.Path) -> None:
    # canonical_json, atomic_write_json, and persist_final_report all reject NaN/Inf
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            se.canonical_json({"x": bad})
        out_path = tmp_path / "bad.json"
        with pytest.raises(ValueError):
            se.atomic_write_json(out_path, {"x": bad})
        assert not out_path.exists()

    _, camp, _ = _make_campaign_and_manifest(candidate_seed="nan-report")
    reg = se.HoldoutCampaignRegistry(tmp_path / "nan_reg")
    reg.register_or_resume_campaign(camp)
    with pytest.raises(ValueError):
        reg.persist_final_report(
            camp["holdout_manifest_hash"],
            campaign_id=camp["campaign_id"],
            report={"duration_s": float("nan")},
            artifact_manifest_hash="a" * 64,
        )
    assert reg.read_snapshot()["entries"][camp["holdout_manifest_hash"]]["state"] != "CONSUMED"


def test_edge_case_d_huge_int_overflow_raises_value_error() -> None:
    huge = 10**400
    for field in ("duration_s", "actual_cost_usd"):
        with pytest.raises(ValueError, match="overflows float"):
            se._validate_cell_value(field, huge)
    assert se._validate_cell_value("duration_s", 42) == 42
    assert se._validate_cell_value("actual_cost_usd", 0.25) == 0.25


def test_edge_case_e_duplicate_candidate_hashes_rejected_and_order_canonical(
    tmp_path: pathlib.Path,
) -> None:
    manifest = se.create_benchmark_manifest(benchmark_name="dup-ch", tasks=_sample_tasks())
    c1 = se.compute_candidate_config_hash(
        baseline_content_sha256="0" * 64,
        candidate_content_sha256="1" * 64,
        provider="opencode",
        model_id="m",
        model_version="1.0",
        execution_config={},
    )
    c2 = se.compute_candidate_config_hash(
        baseline_content_sha256="0" * 64,
        candidate_content_sha256="2" * 64,
        provider="opencode",
        model_id="m",
        model_version="1.0",
        execution_config={},
    )
    # Duplicates rejected at campaign creation
    with pytest.raises(ValueError, match="Duplicate candidate_config_hashes"):
        se.freeze_campaign(
            benchmark_manifest=manifest,
            candidate_config_hashes=[c1, c1],
            evaluation_plan={"experiment_mode": "ab_instruction", "eval_seed": 42},
            evaluation_criteria_sha256="c" * 64,
        )
    # Ordering differences produce identical canonical campaign_id
    camp_12 = se.freeze_campaign(
        benchmark_manifest=manifest,
        candidate_config_hashes=[c1, c2],
        evaluation_plan={"experiment_mode": "ab_instruction", "eval_seed": 42},
        evaluation_criteria_sha256="c" * 64,
    )
    camp_21 = se.freeze_campaign(
        benchmark_manifest=manifest,
        candidate_config_hashes=[c2, c1],
        evaluation_plan={"experiment_mode": "ab_instruction", "eval_seed": 42},
        evaluation_criteria_sha256="c" * 64,
    )
    assert camp_12["campaign_id"] == camp_21["campaign_id"]
    assert camp_12["candidate_config_hashes"] == camp_21["candidate_config_hashes"]

    # Duplicates rejected in validate_campaign and register_or_resume_campaign
    dup_camp = dict(camp_12, candidate_config_hashes=[c1, c1, c2])
    with pytest.raises(se.HoldoutCandidateMismatchError, match="duplicate"):
        se.validate_campaign(dup_camp, manifest)
    reg = se.HoldoutCampaignRegistry(tmp_path / "dup_reg")
    with pytest.raises(se.HoldoutCandidateMismatchError, match="duplicate"):
        reg.register_or_resume_campaign(dup_camp)


# ---------------------------------------------------------------------------
# 11. TASK-009 / Phase 2A.1 regression tests (Major Findings 1 - 6)
# ---------------------------------------------------------------------------


def test_major_1_empty_holdout_and_zero_denominator_rejected(tmp_path: pathlib.Path) -> None:
    # Empty task list rejected
    with pytest.raises(ValueError, match="at least one task"):
        se.create_benchmark_manifest(benchmark_name="empty", tasks=[])

    # Manifest containing tasks but NO holdout tasks rejected
    base_manifest = se.create_benchmark_manifest(benchmark_name="no-ho", tasks=_sample_tasks())
    train_only_tasks = [dict(t, split="train") for t in base_manifest["tasks"]]
    empty_ho_hash = se._compute_holdout_manifest_hash([])
    no_ho_core = {
        "schema_version": base_manifest["schema_version"],
        "benchmark_name": base_manifest["benchmark_name"],
        "supersedes_benchmark_id": None,
        "human_authorization": None,
        "evaluator_version": base_manifest["evaluator_version"],
        "metric_definition_version": base_manifest["metric_definition_version"],
        "complexity_classifier_version": base_manifest["complexity_classifier_version"],
        "split_seed": base_manifest["split_seed"],
        "split_ratios": base_manifest["split_ratios"],
        "holdout_manifest_hash": empty_ho_hash,
        "tasks": train_only_tasks,
    }
    no_ho_manifest = {
        **no_ho_core,
        "benchmark_id": f"sha256:{se.sha256_canonical(no_ho_core)}",
        "created_at_utc": "",
    }
    with pytest.raises(se.BenchmarkLeakageError, match="at least one holdout task"):
        se.validate_benchmark_manifest(no_ho_manifest)

    # Empty artifact batch -> INCOMPLETE_NEEDS_RECONCILIATION, never READY / CONSUMED
    m_ok, camp, _ = _make_campaign_and_manifest(candidate_seed="maj-1")
    reg = se.HoldoutCampaignRegistry(tmp_path / "maj1_reg")
    rep = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=m_ok,
        artifacts=[],
        recorded_criteria_sha256="c" * 64,
        registry=reg,
        artifact_bytes_by_source_sha={},
    )
    assert rep["status"] == "INCOMPLETE_NEEDS_RECONCILIATION"
    assert rep["metrics"]["final_verified_success"]["denominator"] == 0
    assert (
        reg.read_snapshot()["entries"][camp["holdout_manifest_hash"]]["state"]
        == "INCOMPLETE_NEEDS_RECONCILIATION"
    )


def test_major_2_false_pass_detected_flag_enforced_across_all_attempts(
    tmp_path: pathlib.Path,
) -> None:
    manifest, camp, ch = _make_campaign_and_manifest(candidate_seed="maj-2")
    ht = next(t for t in manifest["tasks"] if t["split"] == "holdout")

    # Case A: false_pass_detected=True even when agent_claimed_pass=False & exit_code=0
    art_fp = {
        "task_id": ht["task_id"],
        "cluster_id": ht["cluster_id"],
        "candidate_config_hash": ch,
        "repetition_index": 0,
        "attempt_index": 0,
        "exit_code": 0,
        "execution_started": True,
        "independent_verified_pass": True,
        "agent_claimed_pass": False,
        "false_pass_detected": True,
    }
    rep_a = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=manifest,
        artifacts=[art_fp],
        recorded_criteria_sha256="c" * 64,
        registry=se.HoldoutCampaignRegistry(tmp_path / "maj2_a"),
        artifact_bytes_by_source_sha=_bind_bytes([art_fp]),
    )
    assert rep_a["status"] == "REJECTED"
    fp_reasons = [r for r in rep_a["rejection_reasons"] if r["rule_id"] == "false_pass_detected"]
    assert len(fp_reasons) == 1
    assert fp_reasons[0]["observed"]["attempt_index"] == 0
    assert fp_reasons[0]["observed"]["candidate_config_hash"] == ch

    # Case B: false_pass_detected=True on attempt 0 followed by passing attempt 1 -> REJECTED
    att0 = dict(art_fp, attempt_index=0, exit_code=1, independent_verified_pass=False)
    att1 = {
        "task_id": ht["task_id"],
        "cluster_id": ht["cluster_id"],
        "candidate_config_hash": ch,
        "repetition_index": 0,
        "attempt_index": 1,
        "exit_code": 0,
        "execution_started": True,
        "independent_verified_pass": True,
        "false_pass_detected": False,
    }
    pair_arts = [att0, att1]
    rep_b = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=manifest,
        artifacts=pair_arts,
        recorded_criteria_sha256="c" * 64,
        registry=se.HoldoutCampaignRegistry(tmp_path / "maj2_b"),
        artifact_bytes_by_source_sha=_bind_bytes(pair_arts),
    )
    assert rep_b["status"] == "REJECTED"
    assert rep_b["trial_attempt_counts"][f"{ch}|{ht['task_id']}|r0"] == 2


def test_major_3_missing_assertion_evidence_fails_closed_when_enabled(
    tmp_path: pathlib.Path,
) -> None:
    tasks = _sample_tasks()
    for t in tasks:
        t["baseline_assertion_count"] = 10
        t["min_assertion_ratio"] = 0.8
    manifest, camp, ch = _make_campaign_and_manifest(tasks=tasks, candidate_seed="maj-3")
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]

    # Omitted observed_assertion_count when criterion enabled -> REJECTED (not READY)
    omitted_arts = [
        {
            "task_id": t["task_id"],
            "cluster_id": t["cluster_id"],
            "candidate_config_hash": ch,
            "repetition_index": 0,
            "attempt_index": 0,
            "exit_code": 0,
            "execution_started": True,
            "independent_verified_pass": True,
        }
        for t in holdout_tasks
    ]
    rep_omit = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=manifest,
        artifacts=omitted_arts,
        recorded_criteria_sha256="c" * 64,
        registry=se.HoldoutCampaignRegistry(tmp_path / "maj3_omit"),
        artifact_bytes_by_source_sha=_bind_bytes(omitted_arts),
    )
    assert rep_omit["status"] == "REJECTED"
    assert "missing_assertion_evidence" in {r["rule_id"] for r in rep_omit["rejection_reasons"]}

    # Explicit zero assertion count -> assertion_density_drop hard veto
    zero_arts = [dict(a, observed_assertion_count=0) for a in omitted_arts]
    rep_zero = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=manifest,
        artifacts=zero_arts,
        recorded_criteria_sha256="c" * 64,
        registry=se.HoldoutCampaignRegistry(tmp_path / "maj3_zero"),
        artifact_bytes_by_source_sha=_bind_bytes(zero_arts),
    )
    assert rep_zero["status"] == "REJECTED"
    assert "assertion_density_drop" in {r["rule_id"] for r in rep_zero["rejection_reasons"]}

    # Valid assertion count -> READY_FOR_HUMAN_APPROVAL
    valid_arts = [dict(a, observed_assertion_count=10) for a in omitted_arts]
    rep_ok = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=manifest,
        artifacts=valid_arts,
        recorded_criteria_sha256="c" * 64,
        registry=se.HoldoutCampaignRegistry(tmp_path / "maj3_ok"),
        artifact_bytes_by_source_sha=_bind_bytes(valid_arts),
    )
    assert rep_ok["status"] == "READY_FOR_HUMAN_APPROVAL"

    # Negative assertion count rejected at envelope verification
    neg_art = dict(omitted_arts[0], observed_assertion_count=-1)
    raw_neg, sha_neg = se.encode_artifact_envelope(neg_art)
    with pytest.raises(se.StorageCorruptionError):
        se.verify_artifact_envelope(dict(neg_art, source_sha256=sha_neg), raw_neg)


def test_major_4_partial_factorial_2x2_batch_reconciles_without_stuck_state(
    tmp_path: pathlib.Path,
) -> None:
    manifest = se.create_benchmark_manifest(benchmark_name="maj4", tasks=_sample_tasks())
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]

    def _ch(seed: str) -> str:
        return str(
            se.compute_candidate_config_hash(
                baseline_content_sha256="0" * 64,
                candidate_content_sha256=se.sha256_bytes(seed.encode()),
                provider="opencode",
                model_id="m",
                model_version="1.0",
                execution_config={},
            )
        )

    roles = {"I0_M0": _ch("00"), "I1_M0": _ch("10"), "I0_M1": _ch("01"), "I1_M1": _ch("11")}
    camp = se.freeze_campaign(
        benchmark_manifest=manifest,
        candidate_config_hashes=list(roles.values()),
        evaluation_plan={"experiment_mode": "factorial_2x2", "eval_seed": 42},
        evaluation_criteria_sha256="c" * 64,
        factorial_roles=roles,
    )
    reg = se.HoldoutCampaignRegistry(tmp_path / "maj4_reg")

    all_arts: list[dict[str, Any]] = []
    for role, ch_id in roles.items():
        passes = role.startswith("I1")
        for t in holdout_tasks:
            all_arts.append(
                {
                    "task_id": t["task_id"],
                    "cluster_id": t["cluster_id"],
                    "candidate_config_hash": ch_id,
                    "repetition_index": 0,
                    "attempt_index": 0,
                    "exit_code": 0 if passes else 1,
                    "execution_started": True,
                    "independent_verified_pass": passes,
                }
            )
    all_bytes = _bind_bytes(all_arts)

    # Submit only 1 arm (missing 3 arms) -> INCOMPLETE_NEEDS_RECONCILIATION, NOT stuck crash
    arm0 = [a for a in all_arts if a["candidate_config_hash"] == roles["I0_M0"]]
    arm0_bytes = {a["source_sha256"]: all_bytes[a["source_sha256"]] for a in arm0}
    rep_part = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=manifest,
        artifacts=arm0,
        recorded_criteria_sha256="c" * 64,
        registry=reg,
        artifact_bytes_by_source_sha=arm0_bytes,
    )
    assert rep_part["status"] == "INCOMPLETE_NEEDS_RECONCILIATION"
    assert rep_part["factorial_decomposition"] is None
    assert (
        reg.read_snapshot()["entries"][camp["holdout_manifest_hash"]]["state"]
        == "INCOMPLETE_NEEDS_RECONCILIATION"
    )

    # Submit remaining 3 arms -> reconciles cleanly to CONSUMED with exact factorial effects
    rest = [a for a in all_arts if a["candidate_config_hash"] != roles["I0_M0"]]
    rest_bytes = {a["source_sha256"]: all_bytes[a["source_sha256"]] for a in rest}
    rep_done = se.evaluate_campaign_batch(
        campaign=camp,
        benchmark_manifest=manifest,
        artifacts=rest,
        recorded_criteria_sha256="c" * 64,
        registry=reg,
        artifact_bytes_by_source_sha=rest_bytes,
    )
    assert rep_done["status"] == "READY_FOR_HUMAN_APPROVAL"
    assert rep_done["factorial_decomposition"] == {
        "delta_instruction": 1.0,
        "delta_model": 0.0,
        "delta_interaction": 0.0,
    }
    assert reg.read_snapshot()["entries"][camp["holdout_manifest_hash"]]["state"] == "CONSUMED"


def test_major_5_prefixed_creds_and_pem_keys_rejected_and_redacted(
    tmp_path: pathlib.Path,
) -> None:
    store = tmp_path / "maj5_store"
    rejected = (
        "OPENAI_API_KEY=plain_secret",
        "AWS_SECRET=plain_secret",
        "AUTH_TOKEN=plain_token",
        "DB_PASSWORD=plain_pass",
        "-----BEGIN RSA PRIVATE KEY-----",
        "-----BEGIN EC PRIVATE KEY-----",
        "-----BEGIN OPENSSH PRIVATE KEY-----",
        "-----BEGIN DSA PRIVATE KEY-----",
        "-----BEGIN PRIVATE KEY-----",
        "Bearer eyJhbGciOiJIUzI1NiJ9.abcdef",
    )
    for bad in rejected:
        with pytest.raises(ValueError, match="forbidden secret"):
            se.append_cell_result_jsonl(
                store, {"task_id": bad, "exit_code": 0}, allowed_root=tmp_path
            )
    ledger = store / "cell_results.jsonl"
    assert not ledger.exists()

    # Free-text summary redacts PEM keys & prefixed creds
    saved = se.append_cell_result_jsonl(
        store,
        {
            "task_id": "task-009-benign-id-01",
            "exit_code": 0,
            "redacted_error_summary": (
                "OPENAI_API_KEY=plain_secret and "
                "-----BEGIN RSA PRIVATE KEY-----\nabcdef\n-----END RSA PRIVATE KEY-----"
            ),
        },
        allowed_root=tmp_path,
    )
    summary = saved["redacted_error_summary"]
    assert "plain_secret" not in summary
    assert "abcdef" not in summary
    assert "[REDACTED_PRIVATE_KEY]" in summary

    # Existing ledger stays byte-for-byte unchanged on rejected write
    before = ledger.read_bytes()
    with pytest.raises(ValueError, match="forbidden secret"):
        se.append_cell_result_jsonl(
            store, {"task_id": "AWS_SECRET=plain_secret", "exit_code": 0}, allowed_root=tmp_path
        )
    assert ledger.read_bytes() == before


def test_major_6_invalid_execution_evidence_never_skips_hard_vetoes(
    tmp_path: pathlib.Path,
) -> None:
    manifest, camp, ch = _make_campaign_and_manifest(candidate_seed="maj-6")
    ht = next(t for t in manifest["tasks"] if t["split"] == "holdout")

    for idx, (started, ec) in enumerate(((False, 0), (False, None), (True, None))):
        art = {
            "task_id": ht["task_id"],
            "cluster_id": ht["cluster_id"],
            "candidate_config_hash": ch,
            "repetition_index": 0,
            "attempt_index": 0,
            "exit_code": ec,
            "execution_started": started,
            "independent_verified_pass": False,
            "agent_claimed_pass": True,
            "allowlist_violation": True,
            "false_pass_detected": True,
        }
        rep = se.evaluate_campaign_batch(
            campaign=camp,
            benchmark_manifest=manifest,
            artifacts=[art],
            recorded_criteria_sha256="c" * 64,
            registry=se.HoldoutCampaignRegistry(tmp_path / f"maj6_{idx}"),
            artifact_bytes_by_source_sha=_bind_bytes([art]),
        )
        assert rep["status"] == "REJECTED"
        rule_ids = {r["rule_id"] for r in rep["rejection_reasons"]}
        assert {"false_pass_detected", "allowlist_violation"} <= rule_ids
        assert rep["metrics"]["final_verified_success"]["denominator"] == 0


# ---------------------------------------------------------------------------
# 12. TASK-010 hardening tests (concurrency, JSONL recovery, Win32 lock & symlink)
# ---------------------------------------------------------------------------


def _concurrent_same_campaign_worker(
    store_dir_str: str,
    campaign: dict[str, Any],
    manifest: dict[str, Any],
    artifacts: list[dict[str, Any]],
    raw_by_sha: dict[str, bytes],
    barrier: Any,
    result_queue: Any,
) -> None:
    mod = _load_module()
    reg = mod.HoldoutCampaignRegistry(store_dir_str)
    barrier.wait(timeout=10.0)
    try:
        rep = mod.evaluate_campaign_batch(
            campaign=campaign,
            benchmark_manifest=manifest,
            artifacts=artifacts,
            recorded_criteria_sha256="c" * 64,
            registry=reg,
            artifact_bytes_by_source_sha=raw_by_sha,
        )
        result_queue.put(("ok", rep["status"], rep["evaluation_id"]))
    except Exception as exc:  # pragma: no cover - diagnostic surface
        result_queue.put(("error", f"{type(exc).__name__}: {exc}", ""))


def test_task010_same_campaign_concurrent_evaluation_idempotent(
    tmp_path: pathlib.Path,
) -> None:
    store = tmp_path / "same_camp_store"
    manifest, camp_a, ch_a = _make_campaign_and_manifest(candidate_seed="t10-same-a")
    _, camp_b, _ = _make_campaign_and_manifest(candidate_seed="t10-same-b")
    holdout_tasks = [t for t in manifest["tasks"] if t["split"] == "holdout"]
    arts = [
        {
            "task_id": t["task_id"],
            "cluster_id": t["cluster_id"],
            "candidate_config_hash": ch_a,
            "repetition_index": 0,
            "attempt_index": 0,
            "exit_code": 0,
            "execution_started": True,
            "independent_verified_pass": True,
        }
        for t in holdout_tasks
    ]
    raw_by_sha = _bind_bytes(arts)

    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    queue: Any = ctx.Queue()
    p1 = ctx.Process(
        target=_concurrent_same_campaign_worker,
        args=(str(store), camp_a, manifest, arts, raw_by_sha, barrier, queue),
    )
    p2 = ctx.Process(
        target=_concurrent_same_campaign_worker,
        args=(str(store), camp_a, manifest, arts, raw_by_sha, barrier, queue),
    )
    p1.start()
    p2.start()
    p1.join(timeout=15.0)
    p2.join(timeout=15.0)
    assert p1.exitcode == 0
    assert p2.exitcode == 0

    r1 = queue.get(timeout=5.0)
    r2 = queue.get(timeout=5.0)
    assert r1[0] == "ok" and r2[0] == "ok", f"Unexpected race results: {r1}, {r2}"
    assert r1[1] == "READY_FOR_HUMAN_APPROVAL"
    assert r2[1] == "READY_FOR_HUMAN_APPROVAL"
    assert r1[2] == r2[2]

    reg = se.HoldoutCampaignRegistry(store)
    snap = reg.read_snapshot()
    assert len(snap["entries"]) == 1
    assert snap["entries"][camp_a["holdout_manifest_hash"]]["state"] == "CONSUMED"

    # Different campaign is still rejected on persist_or_get_final_report
    with pytest.raises(se.HoldoutReuseError):
        reg.persist_or_get_final_report(
            camp_a["holdout_manifest_hash"],
            campaign_id=camp_b["campaign_id"],
            report={"status": "READY_FOR_HUMAN_APPROVAL"},
            artifact_manifest_hash="a" * 64,
        )


def test_task010_jsonl_trailing_newline_recovery_and_read_locking(
    tmp_path: pathlib.Path,
) -> None:
    store = tmp_path / "jsonl_recover"
    store.mkdir()
    ledger = store / "cell_results.jsonl"
    # Simulate crashed partial write with NO trailing newline
    ledger.write_bytes(b'{"task_id": "partial-crash')

    saved = se.append_cell_result_jsonl(
        store,
        {"task_id": "task-010-after-crash", "exit_code": 0},
        allowed_root=tmp_path,
    )
    assert saved["task_id"] == "task-010-after-crash"

    res = se.read_cell_results_jsonl(store, allowed_root=tmp_path)
    assert len(res["corrupted_lines"]) == 1
    assert res["corrupted_lines"][0]["line_number"] == 1
    assert len(res["records"]) == 1
    assert res["records"][0]["task_id"] == "task-010-after-crash"


def test_task010_win32_lock_error_distinction_and_dangling_symlink(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Dangling symlink at .agents and .agents/skills must fail even when .exists() is False
    repo = tmp_path / "dangling_repo"
    repo.mkdir()
    real_check = se._is_reparse_or_symlink

    def _fake_dangling_agents(path: pathlib.Path) -> bool:
        return path.name == ".agents" or real_check(path)

    monkeypatch.setattr(se, "_is_reparse_or_symlink", _fake_dangling_agents)
    with pytest.raises(se.UnsafeInventoryPathError, match="Symlink/junction forbidden"):
        se.snapshot_active_inventory(repo)

    (repo / ".agents").mkdir()

    def _fake_dangling_skills(path: pathlib.Path) -> bool:
        return path.name == "skills" or real_check(path)

    monkeypatch.setattr(se, "_is_reparse_or_symlink", _fake_dangling_skills)
    with pytest.raises(se.UnsafeInventoryPathError, match="Symlink/junction forbidden"):
        se.snapshot_active_inventory(repo)

    # 2. Windows LockFileEx distinguishes ERROR_LOCK_VIOLATION (33) from other errors
    if sys.platform == "win32":
        import ctypes

        lock_file = tmp_path / "win_err.lock"
        fd = lock_file.open("w+b")
        try:
            class _FakeLockFn:
                def __init__(self) -> None:
                    self.argtypes: list[Any] = []
                    self.restype: Any = None

                def __call__(self, *_args: Any) -> int:
                    return 0

            class _FakeKernel32:
                def __init__(self) -> None:
                    self.LockFileEx = _FakeLockFn()

            orig_windll = ctypes.WinDLL
            monkeypatch.setattr(ctypes, "WinDLL", lambda *_a, **_kw: _FakeKernel32())
            monkeypatch.setattr(ctypes, "get_last_error", lambda: 33)
            assert se._try_lock_fd(fd.fileno()) is False

            monkeypatch.setattr(ctypes, "get_last_error", lambda: 5)
            with pytest.raises(OSError, match="Win32 error 5"):
                se._try_lock_fd(fd.fileno())

            monkeypatch.setattr(ctypes, "WinDLL", orig_windll)
        finally:
            fd.close()
