#!/usr/bin/env python3
"""Persistent Engineering Memory & Failure Intelligence Engine (TASK-007 Phase 1 MVP).

Implements an immutable, append-only, event-sourced JSONL engineering memory store
with OS-level cross-process locking, durable fsync appends, strict evidence
validation, secret redaction, deterministic failure clustering, cluster-safe
train/holdout splitting, read-only delegation advice, and non-self-approvable
proposal records.

Zero LLM calls. Zero modifications to TASK-001 through TASK-006 infrastructure.
Zero automatic mutation of agent skills, prompts, routing, or policies.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

STORE_SCHEMA_VERSION = "1.0.0"
DEFAULT_MIN_CLUSTERS_FOR_ADVICE = 5

VALID_ENTRY_TYPES: frozenset[str] = frozenset(
    {"verified_pattern", "failure_pattern", "adr", "performance_snapshot"}
)
VALID_KNOWLEDGE_TIERS: frozenset[str] = frozenset(
    {"verified_knowledge", "unverified_observation", "rejected_claim"}
)
VALID_PROPOSAL_STATUSES: frozenset[str] = frozenset(
    {"DRAFT_PROPOSAL", "BENCHMARKING", "READY_FOR_HUMAN_APPROVAL"}
)
_FORBIDDEN_STORE_SEGMENTS: frozenset[str] = frozenset({".agents", "src", "tests", "scripts"})
_REPO_ROOT: pathlib.Path = pathlib.Path(__file__).resolve().parents[1]
_PROTECTED_REPO_DIRS: tuple[pathlib.Path, ...] = tuple(
    (_REPO_ROOT / name).resolve() for name in (".agents", "src", "tests", "scripts")
)
_SHA_HEX_RE = re.compile(r"^(?:[0-9a-fA-F]{40}|[0-9a-fA-F]{64})$")

# Conservative secret redaction patterns (summaries/messages only).
_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"sk-[A-Za-z0-9_-]{12,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"AIza[0-9A-Za-z_-]{20,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"ghp_[A-Za-z0-9]{20,}"), "[REDACTED_TOKEN]"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{12,}"), r"\1[REDACTED_TOKEN]"),
    (
        re.compile(r"(?i)\b(API_KEY|SECRET|TOKEN|PASSWORD|PASSWD)\s*[:=]\s*['\"]?[^\s'\";,]+"),
        r"\1=[REDACTED]",
    ),
)


# ---------------------------------------------------------------------------
# Privacy, redaction & storage-path validation
# ---------------------------------------------------------------------------

def redact_secrets(text: str) -> str:
    """Redact common credentials, API keys, and tokens from short text fields."""
    cleaned = text
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def default_store_dir() -> pathlib.Path:
    """Return default memory store directory strictly outside the repository."""
    return pathlib.Path(tempfile.gettempdir()).resolve() / "patchproof-memory"


def validate_store_dir(
    store_dir: str | pathlib.Path,
    *,
    allowed_root: pathlib.Path | None = None,
    repo_root: pathlib.Path | None = None,
) -> pathlib.Path:
    """Validate memory storage path at any nesting depth.

    Rejects traversal, null bytes, symlink/junction escapes outside allowed_root,
    and any path beneath protected repository directories (.agents, src, tests,
    scripts) at arbitrary nesting depth using anchored canonical path comparisons.
    """
    raw = str(store_dir)
    if not raw.strip() or "\x00" in raw:
        raise ValueError(f"Invalid store_dir: {store_dir!r}")
    normalized = raw.replace("\\", "/")
    if ".." in normalized.split("/"):
        raise ValueError(f"Path traversal is not allowed in store_dir: {store_dir!r}")
    resolved = pathlib.Path(store_dir).resolve()
    if allowed_root is not None:
        root_resolved = allowed_root.resolve()
        if not resolved.is_relative_to(root_resolved):
            raise ValueError(
                f"Storage path escape detected: {resolved} is outside allowed_root {root_resolved}"
            )

    if repo_root is not None:
        base_repo = repo_root.resolve()
        protected_roots: tuple[pathlib.Path, ...] = tuple(
            (base_repo / name).resolve() for name in (".agents", "src", "tests", "scripts")
        )
    else:
        protected_roots = _PROTECTED_REPO_DIRS
    for protected in protected_roots:
        if resolved.is_relative_to(protected):
            raise ValueError(
                f"Refusing to place memory store beneath protected directory: {resolved}"
            )
    if resolved.name.lower() in _FORBIDDEN_STORE_SEGMENTS:
        raise ValueError(
            f"Refusing to place memory store inside forbidden directory: {resolved}"
        )
    return resolved


# ---------------------------------------------------------------------------
# Content-addressed canonical identity
# ---------------------------------------------------------------------------

def canonical_json(payload: dict[str, Any]) -> str:
    """Serialize payload deterministically for SHA-256 hashing."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def compute_content_id(canonical_payload: dict[str, Any]) -> str:
    """Compute SHA-256 content ID excluding volatile ingestion timestamps."""
    clean = {
        k: v
        for k, v in canonical_payload.items()
        if k not in ("ingested_at_utc", "recorded_at_utc", "generated_at_utc")
    }
    return hashlib.sha256(canonical_json(clean).encode()).hexdigest()


# ---------------------------------------------------------------------------
# OS-level kernel lock (LockFileEx on Windows, fcntl.flock on POSIX)
# ---------------------------------------------------------------------------

def _acquire_store_lock(store_dir: pathlib.Path) -> int:
    store_dir.mkdir(parents=True, exist_ok=True)
    lock_path = store_dir / "memory.lock"
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
    try:
        if sys.platform == "win32":
            import ctypes
            import ctypes.wintypes as wt
            import msvcrt

            class _Overlapped(ctypes.Structure):
                _fields_ = [
                    ("Internal", ctypes.c_void_p),
                    ("InternalHigh", ctypes.c_void_p),
                    ("Offset", wt.DWORD),
                    ("OffsetHigh", wt.DWORD),
                    ("hEvent", wt.HANDLE),
                ]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.LockFileEx.argtypes = [
                wt.HANDLE,
                wt.DWORD,
                wt.DWORD,
                wt.DWORD,
                wt.DWORD,
                ctypes.POINTER(_Overlapped),
            ]
            k32.LockFileEx.restype = wt.BOOL
            handle = wt.HANDLE(msvcrt.get_osfhandle(fd))
            ov = _Overlapped()
            if not k32.LockFileEx(handle, 0x00000002 | 0x00000001, 0, 1, 0, ctypes.byref(ov)):
                raise OSError(f"LockFileEx failed (winerr={ctypes.get_last_error()})")
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        raise ValueError(f"Concurrent memory store lock held on {lock_path}") from exc
    return fd


def _release_store_lock(lock_fd: int) -> None:
    try:
        if sys.platform == "win32":
            import ctypes
            import ctypes.wintypes as wt
            import msvcrt

            class _Overlapped(ctypes.Structure):
                _fields_ = [
                    ("Internal", ctypes.c_void_p),
                    ("InternalHigh", ctypes.c_void_p),
                    ("Offset", wt.DWORD),
                    ("OffsetHigh", wt.DWORD),
                    ("hEvent", wt.HANDLE),
                ]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.UnlockFileEx.argtypes = [
                wt.HANDLE,
                wt.DWORD,
                wt.DWORD,
                wt.DWORD,
                ctypes.POINTER(_Overlapped),
            ]
            k32.UnlockFileEx.restype = wt.BOOL
            handle = wt.HANDLE(msvcrt.get_osfhandle(lock_fd))
            ov = _Overlapped()
            k32.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(ov))
        else:
            import fcntl

            fcntl.flock(lock_fd, fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        try:
            os.close(lock_fd)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Evidence validation
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class EvidenceValidationResult:
    """Result of validating an entry's backing evidence."""

    knowledge_tier: str
    valid: bool
    reasons: tuple[str, ...]


def validate_memory_evidence(
    *,
    task_id: str,
    source_run_ids: list[str],
    source_sha256s: list[str],
    independent_verification: bool,
    invalid_self_review: bool,
    evaluator_version: str | None,
    metric_definition_version: str | None,
    is_agent_prose_claim: bool = False,
) -> EvidenceValidationResult:
    """Classify proposed memory strictly into verified_knowledge / unverified / rejected."""
    if is_agent_prose_claim:
        return EvidenceValidationResult(
            knowledge_tier="rejected_claim",
            valid=False,
            reasons=("Agent-written prose claims cannot become verified engineering memory.",),
        )
    if invalid_self_review:
        return EvidenceValidationResult(
            knowledge_tier="rejected_claim",
            valid=False,
            reasons=("Invalid self-review evidence cannot establish verified knowledge.",),
        )

    missing: list[str] = []
    if not task_id.strip():
        missing.append("missing_task_id")
    if not source_run_ids or not all(isinstance(r, str) and r.strip() for r in source_run_ids):
        missing.append("missing_source_run_ids")
    if not source_sha256s or not all(
        isinstance(s, str) and bool(_SHA_HEX_RE.fullmatch(s)) for s in source_sha256s
    ):
        missing.append("missing_or_invalid_source_sha256s")
    if not independent_verification:
        missing.append("missing_independent_verification")
    if not evaluator_version or not evaluator_version.strip():
        missing.append("missing_evaluator_version")
    if not metric_definition_version or not metric_definition_version.strip():
        missing.append("missing_metric_definition_version")

    if missing:
        return EvidenceValidationResult(
            knowledge_tier="unverified_observation",
            valid=False,
            reasons=tuple(missing),
        )
    return EvidenceValidationResult(
        knowledge_tier="verified_knowledge",
        valid=True,
        reasons=(),
    )


# ---------------------------------------------------------------------------
# Append-only Event-Sourced EngineeringMemoryStore
# ---------------------------------------------------------------------------

GENESIS_HASH = "GENESIS"


def compute_event_hash(event: dict[str, Any]) -> str:
    """Compute SHA-256 hash of an event excluding event_hash itself."""
    without_sig = {k: v for k, v in event.items() if k != "event_hash"}
    return hashlib.sha256(canonical_json(without_sig).encode()).hexdigest()


@dataclass(frozen=True)
class StoreSnapshot:
    """Derived state obtained by replaying immutable append-only events."""

    entries: dict[str, dict[str, Any]]
    statuses: dict[str, str]
    superseded_by: dict[str, str]
    retraction_reasons: dict[str, str]
    corrupted_lines: tuple[dict[str, Any], ...]
    event_count: int
    chain_integrity_ok: bool
    chain_errors: tuple[dict[str, Any], ...]
    last_event_hash: str


class EngineeringMemoryStore:
    """Append-only JSONL engineering memory store with OS-level locking."""

    def __init__(
        self,
        store_dir: str | pathlib.Path | None = None,
        *,
        allowed_root: pathlib.Path | None = None,
    ) -> None:
        target = store_dir if store_dir is not None else default_store_dir()
        self.store_dir = validate_store_dir(target, allowed_root=allowed_root)
        self.events_path = self.store_dir / "events.jsonl"

    def _append_event_locked(self, event: dict[str, Any]) -> None:
        snap = self.replay()
        chained = dict(event)
        chained["prev_event_hash"] = snap.last_event_hash
        chained["event_hash"] = compute_event_hash(chained)

        prefix = ""
        if self.events_path.is_file() and self.events_path.stat().st_size > 0:
            with self.events_path.open("rb") as rf:
                rf.seek(-1, os.SEEK_END)
                if rf.read(1) != b"\n":
                    # Never fuse a valid event onto a truncated prior line.
                    prefix = "\n"

        line = prefix + canonical_json(chained) + "\n"
        fd = os.open(str(self.events_path), os.O_CREAT | os.O_APPEND | os.O_WRONLY)
        try:
            data = line.encode("utf-8")
            written = os.write(fd, data)
            if written != len(data):
                raise OSError("Incomplete JSONL write detected.")
            os.fsync(fd)
        finally:
            os.close(fd)

    def read_events(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Read events strictly read-only, reporting corrupted/incomplete lines."""
        if not self.events_path.is_file():
            return [], []
        events: list[dict[str, Any]] = []
        corrupted: list[dict[str, Any]] = []
        raw_text = self.events_path.read_text(encoding="utf-8", errors="replace")
        for line_no, line in enumerate(raw_text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError as exc:
                corrupted.append({"line": line_no, "reason": f"json_decode_error: {exc}"})
                continue
            if not isinstance(parsed, dict) or "event_type" not in parsed:
                corrupted.append({"line": line_no, "reason": "missing_event_type"})
                continue
            events.append(parsed)
        return events, corrupted

    def replay(self) -> StoreSnapshot:
        """Derive current memory state deterministically and verify event hash chain."""
        events, corrupted = self.read_events()
        entries: dict[str, dict[str, Any]] = {}
        statuses: dict[str, str] = {}
        superseded_by: dict[str, str] = {}
        retraction_reasons: dict[str, str] = {}
        chain_errors: list[dict[str, Any]] = []
        expected_prev = GENESIS_HASH

        for idx, ev in enumerate(events, start=1):
            recorded_prev = ev.get("prev_event_hash")
            recorded_hash = ev.get("event_hash")
            missing_fields: list[str] = []
            if not isinstance(recorded_prev, str) or not recorded_prev:
                missing_fields.append("prev_event_hash")
            if not isinstance(recorded_hash, str) or not recorded_hash:
                missing_fields.append("event_hash")
            if missing_fields:
                chain_errors.append(
                    {
                        "event_index": idx,
                        "reason": "missing_event_hash",
                        "missing_fields": missing_fields,
                    }
                )
            else:
                if recorded_prev != expected_prev:
                    chain_errors.append(
                        {
                            "event_index": idx,
                            "reason": "prev_event_hash_mismatch",
                            "expected": expected_prev,
                            "found": recorded_prev,
                        }
                    )
                computed = compute_event_hash(ev)
                if computed != recorded_hash:
                    chain_errors.append(
                        {
                            "event_index": idx,
                            "reason": "event_hash_tampered",
                            "expected": computed,
                            "found": recorded_hash,
                        }
                    )
                if isinstance(recorded_hash, str):
                    expected_prev = recorded_hash

            etype = ev.get("event_type")
            if etype == "entry_added":
                eid = ev.get("entry_id")
                payload = ev.get("payload")
                if isinstance(eid, str) and isinstance(payload, dict):
                    entries[eid] = dict(payload)
                    statuses[eid] = "active"
            elif etype == "entry_superseded":
                old_id = ev.get("target_entry_id")
                new_id = ev.get("new_entry_id")
                if isinstance(old_id, str) and isinstance(new_id, str) and old_id in entries:
                    statuses[old_id] = "superseded"
                    superseded_by[old_id] = new_id
            elif etype == "entry_retracted":
                target_id = ev.get("target_entry_id")
                reason = str(ev.get("reason", ""))
                if isinstance(target_id, str) and target_id in entries:
                    statuses[target_id] = "retracted"
                    retraction_reasons[target_id] = reason

        return StoreSnapshot(
            entries=entries,
            statuses=statuses,
            superseded_by=superseded_by,
            retraction_reasons=retraction_reasons,
            corrupted_lines=tuple(corrupted),
            event_count=len(events),
            chain_integrity_ok=not chain_errors,
            chain_errors=tuple(chain_errors),
            last_event_hash=expected_prev,
        )

    def add_entry(
        self,
        *,
        entry_type: str,
        task_id: str,
        task_category: str,
        complexity_tier: str,
        summary: str,
        source_run_ids: list[str],
        source_sha256s: list[str],
        independent_verification: bool,
        invalid_self_review: bool = False,
        evaluator_version: str | None = None,
        metric_definition_version: str | None = None,
        root_cause: str | None = None,
        is_agent_prose_claim: bool = False,
        ingested_at_utc: str | None = None,
    ) -> dict[str, Any]:
        """Validate, redact secrets, content-address, and append a new immutable entry."""
        if entry_type not in VALID_ENTRY_TYPES:
            raise ValueError(f"Unsupported entry_type: {entry_type!r}")

        validation = validate_memory_evidence(
            task_id=task_id,
            source_run_ids=source_run_ids,
            source_sha256s=source_sha256s,
            independent_verification=independent_verification,
            invalid_self_review=invalid_self_review,
            evaluator_version=evaluator_version,
            metric_definition_version=metric_definition_version,
            is_agent_prose_claim=is_agent_prose_claim,
        )
        safe_summary = redact_secrets(summary)[:1000]
        safe_root = redact_secrets(root_cause)[:500] if root_cause is not None else None

        canonical_payload: dict[str, Any] = {
            "schema_version": STORE_SCHEMA_VERSION,
            "entry_type": entry_type,
            "task_id": task_id.strip(),
            "task_category": task_category.strip(),
            "complexity_tier": complexity_tier.strip(),
            "summary": safe_summary,
            "root_cause": safe_root,
            "source_run_ids": sorted(set(source_run_ids)),
            "source_sha256s": sorted(set(source_sha256s)),
            "knowledge_tier": validation.knowledge_tier,
            "validation_reasons": list(validation.reasons),
            "evaluator_version": evaluator_version,
            "metric_definition_version": metric_definition_version,
        }
        entry_id = compute_content_id(canonical_payload)
        ts = ingested_at_utc if ingested_at_utc is not None else datetime.now(UTC).isoformat()

        lock_fd = _acquire_store_lock(self.store_dir)
        try:
            snap = self.replay()
            if entry_id in snap.entries:
                existing_fp = compute_content_id(snap.entries[entry_id])
                if existing_fp == entry_id:
                    return {
                        "entry_id": entry_id,
                        "status": "duplicate",
                        "knowledge_tier": validation.knowledge_tier,
                    }
                raise ValueError(f"Conflicting memory record detected for entry_id={entry_id}")

            event: dict[str, Any] = {
                "event_type": "entry_added",
                "entry_id": entry_id,
                "ingested_at_utc": ts,
                "payload": canonical_payload,
            }
            self._append_event_locked(event)
            return {
                "entry_id": entry_id,
                "status": "appended",
                "knowledge_tier": validation.knowledge_tier,
                "validation_reasons": list(validation.reasons),
            }
        finally:
            _release_store_lock(lock_fd)

    def supersede_entry(
        self,
        *,
        target_entry_id: str,
        new_entry_id: str,
        reason: str = "",
        ingested_at_utc: str | None = None,
    ) -> dict[str, Any]:
        """Append an immutable entry_superseded event without modifying prior lines."""
        ts = ingested_at_utc if ingested_at_utc is not None else datetime.now(UTC).isoformat()
        lock_fd = _acquire_store_lock(self.store_dir)
        try:
            snap = self.replay()
            if target_entry_id not in snap.entries:
                raise ValueError(f"Target entry not found: {target_entry_id}")
            if new_entry_id not in snap.entries:
                raise ValueError(f"Replacement entry not found: {new_entry_id}")
            event = {
                "event_type": "entry_superseded",
                "target_entry_id": target_entry_id,
                "new_entry_id": new_entry_id,
                "reason": redact_secrets(reason)[:500],
                "ingested_at_utc": ts,
            }
            self._append_event_locked(event)
            return {"status": "superseded", "target_entry_id": target_entry_id,
                    "new_entry_id": new_entry_id}
        finally:
            _release_store_lock(lock_fd)

    def retract_entry(
        self,
        *,
        target_entry_id: str,
        reason: str,
        ingested_at_utc: str | None = None,
    ) -> dict[str, Any]:
        """Append an immutable entry_retracted event without modifying prior lines."""
        if not reason.strip():
            raise ValueError("Retraction reason is required.")
        ts = ingested_at_utc if ingested_at_utc is not None else datetime.now(UTC).isoformat()
        lock_fd = _acquire_store_lock(self.store_dir)
        try:
            snap = self.replay()
            if target_entry_id not in snap.entries:
                raise ValueError(f"Target entry not found: {target_entry_id}")
            event = {
                "event_type": "entry_retracted",
                "target_entry_id": target_entry_id,
                "reason": redact_secrets(reason)[:500],
                "ingested_at_utc": ts,
            }
            self._append_event_locked(event)
            return {"status": "retracted", "target_entry_id": target_entry_id}
        finally:
            _release_store_lock(lock_fd)

    def query_entries(
        self,
        *,
        knowledge_tier: str | None = None,
        status: str | None = None,
        task_category: str | None = None,
        include_historical: bool = True,
    ) -> list[dict[str, Any]]:
        """Read-only deterministic retrieval ordered by entry_id."""
        snap = self.replay()
        results: list[dict[str, Any]] = []
        for eid in sorted(snap.entries.keys()):
            payload = snap.entries[eid]
            cur_status = snap.statuses.get(eid, "active")
            if not include_historical and cur_status != "active":
                continue
            if status is not None and cur_status != status:
                continue
            if knowledge_tier is not None and payload.get("knowledge_tier") != knowledge_tier:
                continue
            if task_category is not None and payload.get("task_category") != task_category:
                continue
            results.append(
                {
                    "entry_id": eid,
                    "status": cur_status,
                    "superseded_by": snap.superseded_by.get(eid),
                    "retraction_reason": snap.retraction_reasons.get(eid),
                    **payload,
                }
            )
        return results


# ---------------------------------------------------------------------------
# Failure Intelligence, Cluster-Safe Split, Advisory Delegation & Proposals
# ---------------------------------------------------------------------------

def classify_failure(record: dict[str, Any], *, task_category: str = "unknown") -> dict[str, Any]:
    """Deterministically classify a failure record into root-cause taxonomy."""
    exit_code = record.get("exit_code")
    reason = str(record.get("failure_reason") or "").lower()
    tail = redact_secrets(str(record.get("error_tail") or "")).lower()

    if (
        exit_code == 3
        or "quota" in reason
        or "429" in tail
        or "rate limit" in tail
    ):
        failure_class = "quota_or_rate_limit"
    elif exit_code == 5 or "allowlist" in reason:
        failure_class = "boundary_violation"
    elif (
        reason in ("containment_unavailable", "launch_failed", "invalid_harness_json")
        or "eperm" in tail
        or "winerr=" in tail
        or (exit_code == 4 and record.get("cleanup_status") == "cleanup_timeout")
    ):
        failure_class = "infrastructure_error"
    elif exit_code == 1 or "verification_failed" in reason:
        failure_class = "verification_failure"
    elif "needs_reconciliation" in reason or reason == "task_not_found":
        failure_class = "contract_ambiguity"
    else:
        failure_class = "model_limitation"

    sig_payload = {
        "failure_class": failure_class,
        "failure_reason": reason or "unspecified",
        "exit_code": exit_code,
        "task_category": task_category,
    }
    signature = hashlib.sha256(canonical_json(sig_payload).encode()).hexdigest()
    return {
        "failure_signature": signature,
        "failure_class": failure_class,
        "failure_reason": reason or "unspecified",
        "exit_code": exit_code,
        "task_category": task_category,
    }


def cluster_failures(
    records: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Group recurring failures deterministically by failure_signature."""
    buckets: dict[str, dict[str, Any]] = {}
    for rec in records:
        if rec.get("exit_code") == 0:
            continue
        cls = classify_failure(rec, task_category=str(rec.get("task_category", "unknown")))
        sig = cls["failure_signature"]
        bucket = buckets.setdefault(
            sig,
            {
                **cls,
                "occurrence_count": 0,
                "run_ids": set(),
            },
        )
        bucket["occurrence_count"] += 1
        rid = rec.get("run_id")
        if isinstance(rid, str) and rid:
            bucket["run_ids"].add(rid)

    out: list[dict[str, Any]] = []
    for sig, b in buckets.items():
        run_ids = sorted(b["run_ids"])
        out.append(
            {
                "failure_signature": sig,
                "failure_class": b["failure_class"],
                "failure_reason": b["failure_reason"],
                "exit_code": b["exit_code"],
                "task_category": b["task_category"],
                "occurrence_count": b["occurrence_count"],
                "unique_clusters": len(run_ids),
                "run_ids": run_ids,
            }
        )
    out.sort(key=lambda x: (-x["occurrence_count"], -x["unique_clusters"], x["failure_signature"]))
    return out


def split_train_holdout_by_cluster(
    cluster_ids: list[str],
    *,
    holdout_fraction: float = 0.25,
) -> dict[str, list[str]]:
    """Deterministic cluster-grouped train/holdout split (zero cross-split leakage)."""
    unique = sorted(set(cluster_ids))
    if not unique:
        return {"train_clusters": [], "holdout_clusters": []}
    ranked = sorted(
        unique,
        key=lambda cid: hashlib.sha256(cid.encode()).hexdigest(),
    )
    holdout_n = max(1, round(len(ranked) * holdout_fraction)) if len(ranked) > 1 else 0
    return {
        "train_clusters": sorted(ranked[holdout_n:]),
        "holdout_clusters": sorted(ranked[:holdout_n]),
    }


def advise_delegation(
    profiles: list[dict[str, Any]],
    *,
    target_category: str,
    target_complexity: str,
    min_clusters: int = DEFAULT_MIN_CLUSTERS_FOR_ADVICE,
) -> dict[str, Any]:
    """Return read-only advisory delegation recommendation; never modifies routing."""
    eligible = [
        p
        for p in profiles
        if p.get("task_category") == target_category
        and p.get("complexity_tier") == target_complexity
        and int(p.get("unique_clusters", 0)) >= min_clusters
    ]
    if not eligible:
        return {
            "recommendation": "insufficient_evidence",
            "advisory_only": True,
            "causal_claim": False,
            "evidence_label": "observational_association",
            "reason": (
                f"No profile meets >= {min_clusters} independent clusters for "
                f"{target_category}:{target_complexity}."
            ),
        }
    ranked = sorted(
        eligible,
        key=lambda p: (
            -float(p.get("final_verified_success_rate", 0.0)),
            -int(p.get("unique_clusters", 0)),
            str(p.get("model_used", "")),
        ),
    )
    return {
        "recommendation": "advisory_candidate",
        "advisory_only": True,
        "causal_claim": False,
        "evidence_label": "observational_association",
        "candidate": ranked[0],
        "alternatives": ranked[1:],
    }


def create_proposal(
    *,
    proposal_kind: str,
    target_artifact: str,
    rationale: str,
    evidence_entry_ids: list[str],
    status: str = "DRAFT_PROPOSAL",
    evaluation_id: str | None = None,
) -> dict[str, Any]:
    """Build an immutable proposal record that cannot self-approve or auto-promote."""
    if status not in VALID_PROPOSAL_STATUSES:
        raise ValueError(
            f"Proposal status {status!r} is forbidden; evolution engine cannot self-approve."
        )
    payload = {
        "proposal_kind": proposal_kind,
        "target_artifact": target_artifact,
        "rationale": redact_secrets(rationale)[:1000],
        "evidence_entry_ids": sorted(set(evidence_entry_ids)),
        "evaluation_id": evaluation_id,
        "status": status,
        "requires_human_approval": True,
        "auto_promoted": False,
    }
    proposal_id = compute_content_id(payload)
    return {"proposal_id": proposal_id, **payload}
