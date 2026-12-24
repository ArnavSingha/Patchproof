"""TASK-007 Phase 2A: Skill Evolution & Prompt Optimization Engine (Offline MVP).

Offline experiment-management, registry, evaluator, and governance-package
generator. Reuses approved TASK-006 (eval_intelligence.py) and TASK-007 Phase 1
(engineering_memory.py) public APIs without modifying them.

Hard Phase 2A boundaries:
- Zero model/provider API calls and zero live worker subprocess execution.
- Zero writes to active .agents/ skills, agents, rules, or production configs.
- Terminal advisory status is READY_FOR_HUMAN_APPROVAL (or REJECTED); never
  auto-promotes or executes rollbacks.
- Holdout registry enforces global uniqueness on holdout_manifest_hash under a
  single OS-level holdout_registry.lock with atomic temp->fsync->os.replace.
"""

from __future__ import annotations

import datetime
import hashlib
import importlib.util
import json
import math
import os
import pathlib
import random
import re
import stat
import sys
import tempfile
import time
from dataclasses import dataclass
from types import ModuleType
from typing import Any

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SCHEMA_VERSION = "1.0.0"
REGISTRY_SCHEMA_VERSION = "1.0.0"
DEFAULT_EVAL_SPLIT_POLICY = "val_then_single_shot_holdout"
DEFAULT_MIN_SAMPLE_WARNING = 20
DEFAULT_MIN_CLUSTERS_FOR_CI = 5
DEFAULT_LOCK_TIMEOUT_S = 10.0

VALID_ARTIFACT_KINDS: frozenset[str] = frozenset({"skill", "prompt", "agent_config"})
VALID_EXPERIMENT_MODES: frozenset[str] = frozenset(
    {"ab_instruction", "model_comparison", "factorial_2x2"}
)
VALID_HOLDOUT_STATES: frozenset[str] = frozenset(
    {"LEASED_IN_PROGRESS", "INCOMPLETE_NEEDS_RECONCILIATION", "CONSUMED"}
)
VALID_INVENTORY_SUBDIRS: tuple[str, ...] = ("skills", "agents", "rules")
_ALLOWED_CELL_KEYS: frozenset[str] = frozenset(
    {
        "schema_version",
        "experiment_id",
        "campaign_id",
        "evaluation_id",
        "split",
        "task_id",
        "cluster_id",
        "version_id",
        "candidate_config_hash",
        "provider",
        "model_id",
        "model_version",
        "repetition_index",
        "attempt_index",
        "exit_code",
        "execution_started",
        "containment_mode",
        "cleanup_status",
        "first_pass_success",
        "independent_verified_pass",
        "agent_claimed_pass",
        "regression_detected",
        "false_pass_detected",
        "allowlist_violation",
        "correction_cycles",
        "duration_s",
        "actual_cost_usd",
        "observed_assertion_count",
        "source_sha256",
        "redacted_error_summary",
    }
)
_FORBIDDEN_VERSION_FIELDS: frozenset[str] = frozenset(
    {"created_at_utc", "started_at_utc", "finished_at_utc", "ingested_at_utc"}
)
_REQUIRED_AUTH_KEYS: tuple[str, ...] = (
    "authorized_by",
    "authorization_reason",
    "authorized_at_utc",
)
_IDENTIFIER_KEYS: frozenset[str] = frozenset(
    {
        "experiment_id",
        "campaign_id",
        "evaluation_id",
        "task_id",
        "cluster_id",
        "version_id",
        "candidate_config_hash",
        "provider",
        "model_id",
        "model_version",
        "source_sha256",
    }
)
_FILE_ATTRIBUTE_REPARSE_POINT = 0x0400

_SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
_REPO_ROOT = _SCRIPT_DIR.parents[0]


# ---------------------------------------------------------------------------
# Dynamic loading of approved sibling modules (unmodified)
# ---------------------------------------------------------------------------


def _load_sibling(module_name: str, filename: str) -> ModuleType:
    existing = sys.modules.get(module_name)
    if existing is not None:
        return existing
    path = _SCRIPT_DIR / filename
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load sibling module: {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


_mem = _load_sibling("patchproof_engineering_memory_ref", "engineering_memory.py")
_eval = _load_sibling("patchproof_eval_intelligence_ref", "eval_intelligence.py")

EVALUATOR_VERSION: str = str(_eval.EVALUATOR_VERSION)
METRIC_DEFINITION_VERSION: str = str(_eval.METRIC_DEFINITION_VERSION)
COMPLEXITY_CLASSIFIER_VERSION: str = str(_eval.COMPLEXITY_CLASSIFIER_VERSION)


# ---------------------------------------------------------------------------
# Explicit fail-closed exceptions
# ---------------------------------------------------------------------------


class SkillEvolutionError(Exception):
    """Base error for TASK-007 Phase 2A offline evolution engine."""


class StorageCorruptionError(SkillEvolutionError):
    """Raised when content-addressed blobs or registry state fail integrity checks."""


class UnsafeInventoryPathError(SkillEvolutionError):
    """Raised when an inventory path uses symlinks, junctions, or escapes bounds."""


class BenchmarkLeakageError(SkillEvolutionError):
    """Raised when clusters or tasks overlap across train/validation/holdout splits."""


class HoldoutReuseError(SkillEvolutionError):
    """Raised when a different campaign attempts to bind an existing holdout manifest."""


class HoldoutLineageOverlapError(SkillEvolutionError):
    """Raised when a new holdout overlaps prior consumed holdout tasks/clusters."""


class HoldoutCandidateMismatchError(SkillEvolutionError):
    """Raised when resume/eval identity drifts from the frozen campaign binding."""


class CampaignFrozenError(SkillEvolutionError):
    """Raised when a campaign matrix is mutated after holdout authorization."""


class IncomparableExperimentError(SkillEvolutionError):
    """Raised when experiment arms differ in required matched tasks or configs."""


# ---------------------------------------------------------------------------
# Helpers: hashing, canonical JSON, redaction, storage & OS-level lock
# ---------------------------------------------------------------------------


def canonical_json(payload: dict[str, Any]) -> str:
    """Serialize payload deterministically, rejecting NaN/Infinity floats."""
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


def sha256_bytes(data: bytes) -> str:
    """Return lowercase hexadecimal SHA-256 digest of bytes."""
    return hashlib.sha256(data).hexdigest()


def sha256_canonical(payload: dict[str, Any]) -> str:
    """Return SHA-256 hex digest of canonical JSON payload."""
    return sha256_bytes(canonical_json(payload).encode("utf-8"))


_PEM_PRIVATE_KEY_RE = re.compile(
    r"(?is)-----BEGIN\s+(?:(?:RSA|EC|DSA|OPENSSH|ENCRYPTED)\s+)?PRIVATE\s+KEY-----"
    r"(?:.*?-----END\s+(?:(?:RSA|EC|DSA|OPENSSH|ENCRYPTED)\s+)?PRIVATE\s+KEY-----)?"
)
_PREFIXED_CREDENTIAL_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:[A-Za-z0-9_]+_)?(API_KEY|SECRET|TOKEN|PASSWORD|PASSWD)"
    r"\s*[:=]\s*['\"]?[^\s'\";,]+"
)
_IDENTIFIER_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{12,}"),
    re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"(?<![A-Za-z0-9])ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}"),
    re.compile(r"(?i)Bearer\s+[A-Za-z0-9._~+/=-]{12,}"),
    _PREFIXED_CREDENTIAL_RE,
    _PEM_PRIVATE_KEY_RE,
)


def _contains_secret_pattern(text: str) -> bool:
    """Boundary-aware secret detector for structured identifier fields."""
    return any(pattern.search(text) for pattern in _IDENTIFIER_SECRET_PATTERNS)


def redact_text(text: str) -> str:
    """Defense-in-depth redaction covering PEM keys, prefixed creds, and base patterns."""
    cleaned = _PEM_PRIVATE_KEY_RE.sub("[REDACTED_PRIVATE_KEY]", text)
    cleaned = _PREFIXED_CREDENTIAL_RE.sub(lambda m: f"{m.group(1)}=[REDACTED]", cleaned)
    return str(_mem.redact_secrets(cleaned))


def default_evolution_store_dir() -> pathlib.Path:
    """Return default external store dir strictly outside the repository."""
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            return pathlib.Path(local_app).resolve() / "PatchProof" / "skill_evolution"
    return pathlib.Path.home().resolve() / ".local" / "share" / "patchproof" / "skill_evolution"


def validate_evolution_store_dir(
    store_dir: str | pathlib.Path,
    *,
    allowed_root: pathlib.Path | None = None,
    repo_root: pathlib.Path | None = None,
) -> pathlib.Path:
    """Validate external storage root reusing engineering_memory.validate_store_dir."""
    return pathlib.Path(
        _mem.validate_store_dir(
            store_dir,
            allowed_root=allowed_root,
            repo_root=repo_root,
        )
    )


def atomic_write_bytes(
    dest: pathlib.Path,
    data: bytes,
    *,
    expected_sha256: str | None = None,
    allow_overwrite: bool = False,
) -> str:
    """Atomically persist bytes (temp -> flush + fsync -> SHA-256 verify -> os.replace).

    When allow_overwrite is False and dest already exists, verifies its SHA-256
    matches data (idempotent) or raises StorageCorruptionError.
    """
    digest = sha256_bytes(data)
    if expected_sha256 is not None and digest != expected_sha256:
        raise StorageCorruptionError(
            f"SHA-256 mismatch before write: expected {expected_sha256}, got {digest}"
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and not allow_overwrite:
        existing_digest = sha256_bytes(dest.read_bytes())
        if existing_digest != digest:
            raise StorageCorruptionError(
                f"Existing blob corrupted or conflicting at {dest}: "
                f"expected {digest}, found {existing_digest}"
            )
        return digest

    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", dir=str(dest.parent))
    tmp_path = pathlib.Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        verified = sha256_bytes(tmp_path.read_bytes())
        if verified != digest:
            raise StorageCorruptionError(
                f"Post-write verification failed for {tmp_path}: {verified} != {digest}"
            )
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
    return digest


def atomic_write_json(
    dest: pathlib.Path,
    payload: dict[str, Any],
    *,
    allow_overwrite: bool = False,
) -> str:
    """Atomically write canonical JSON payload with trailing newline."""
    raw = (
        json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=True, allow_nan=False) + "\n"
    ).encode("utf-8")
    return atomic_write_bytes(dest, raw, allow_overwrite=allow_overwrite)


def _acquire_named_lock(
    store_dir: pathlib.Path,
    lock_name: str,
    *,
    timeout_s: float = DEFAULT_LOCK_TIMEOUT_S,
) -> int:
    """Acquire an exclusive OS-level lock (LockFileEx on Windows, flock on POSIX)."""
    store_dir.mkdir(parents=True, exist_ok=True)
    lock_path = store_dir / lock_name
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR)
    deadline = time.monotonic() + max(0.0, timeout_s)
    try:
        while True:
            acquired = _try_lock_fd(fd)
            if acquired:
                return fd
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Timed out waiting for lock {lock_path}")
            time.sleep(0.02)
    except Exception:
        os.close(fd)
        raise


def _try_lock_fd(fd: int) -> bool:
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

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.LockFileEx.argtypes = [
            wt.HANDLE,
            wt.DWORD,
            wt.DWORD,
            wt.DWORD,
            wt.DWORD,
            ctypes.POINTER(_Overlapped),
        ]
        kernel32.LockFileEx.restype = wt.BOOL
        handle = msvcrt.get_osfhandle(fd)
        ov = _Overlapped()
        # LOCKFILE_EXCLUSIVE_LOCK (0x2) | LOCKFILE_FAIL_IMMEDIATELY (0x1)
        ok = kernel32.LockFileEx(handle, 0x3, 0, 1, 0, ctypes.byref(ov))
        if ok:
            return True
        err = ctypes.get_last_error()
        # ERROR_LOCK_VIOLATION (33) means the file is legitimately locked by another handle
        if err == 33:
            return False
        raise OSError(err, f"LockFileEx failed with Win32 error {err}")

    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def _release_named_lock(fd: int) -> None:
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

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.UnlockFileEx.argtypes = [
                wt.HANDLE,
                wt.DWORD,
                wt.DWORD,
                wt.DWORD,
                ctypes.POINTER(_Overlapped),
            ]
            kernel32.UnlockFileEx.restype = wt.BOOL
            handle = msvcrt.get_osfhandle(fd)
            ov = _Overlapped()
            kernel32.UnlockFileEx(handle, 0, 1, 0, ctypes.byref(ov))
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------
# 1. Immutable Version Registry & Read-Only .agents/ Snapshots
# ---------------------------------------------------------------------------


def _is_reparse_or_symlink(path: pathlib.Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    file_attrs = getattr(st, "st_file_attributes", 0)
    return bool(file_attrs & _FILE_ATTRIBUTE_REPARSE_POINT)


def snapshot_active_inventory(
    repo_root: pathlib.Path,
    *,
    permitted_subdirs: tuple[str, ...] = VALID_INVENTORY_SUBDIRS,
) -> dict[str, Any]:
    """Build a deterministic, read-only snapshot manifest of .agents/ inventory.

    Rejects symlinks, Windows junctions/reparse points, and any path escaping
    the permitted inventory root.
    """
    base_repo = repo_root.resolve()
    agents_dir = base_repo / ".agents"
    # Check symlink/reparse point BEFORE .exists() so dangling symlinks are caught
    if _is_reparse_or_symlink(agents_dir):
        raise UnsafeInventoryPathError(f"Symlink/junction forbidden at {agents_dir}")
    if not agents_dir.exists():
        return {
            "schema_version": SCHEMA_VERSION,
            "entries": [],
            "snapshot_sha256": sha256_canonical({"entries": []}),
        }
    agents_resolved = agents_dir.resolve()
    entries: list[dict[str, Any]] = []

    for subdir in sorted(permitted_subdirs):
        target_root = agents_dir / subdir
        if _is_reparse_or_symlink(target_root):
            raise UnsafeInventoryPathError(f"Symlink/junction forbidden at {target_root}")
        if not target_root.exists():
            continue
        target_resolved = target_root.resolve()
        if not target_resolved.is_relative_to(agents_resolved):
            raise UnsafeInventoryPathError(
                f"Inventory root escape detected: {target_resolved} outside {agents_resolved}"
            )
        for current, dirs, files in os.walk(target_root, followlinks=False):
            current_path = pathlib.Path(current)
            for name in sorted(dirs):
                dpath = current_path / name
                if _is_reparse_or_symlink(dpath):
                    raise UnsafeInventoryPathError(
                        f"Symlink/junction forbidden inside inventory: {dpath}"
                    )
            for name in sorted(files):
                fpath = current_path / name
                if _is_reparse_or_symlink(fpath):
                    raise UnsafeInventoryPathError(
                        f"Symlink/junction forbidden inside inventory: {fpath}"
                    )
                fresolved = fpath.resolve()
                if not fresolved.is_relative_to(target_resolved):
                    raise UnsafeInventoryPathError(
                        f"Inventory file escape detected: {fresolved} outside {target_resolved}"
                    )
                raw = fresolved.read_bytes()
                rel_path = fresolved.relative_to(base_repo).as_posix()
                entries.append(
                    {
                        "rel_path": rel_path,
                        "byte_length": len(raw),
                        "content_sha256": sha256_bytes(raw),
                    }
                )

    entries.sort(key=lambda item: str(item["rel_path"]))
    snapshot_sha = sha256_canonical({"entries": entries})
    return {
        "schema_version": SCHEMA_VERSION,
        "entries": entries,
        "snapshot_sha256": snapshot_sha,
    }


def register_version(
    store_dir: str | pathlib.Path,
    *,
    artifact_kind: str,
    artifact_name: str,
    content: str | bytes,
    author_role: str = "evolution_proposer",
    source_origin: str = "candidate_draft",
    parent_version_id: str | None = None,
    summary: str = "",
    status: str = "draft_candidate",
    created_at_utc: str | None = None,
    allowed_root: pathlib.Path | None = None,
    repo_root: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Persist an immutable content-addressed skill, prompt, or agent-config version."""
    if artifact_kind not in VALID_ARTIFACT_KINDS:
        raise ValueError(f"Unsupported artifact_kind: {artifact_kind!r}")
    if not artifact_name or "/" in artifact_name or "\\" in artifact_name or ".." in artifact_name:
        raise ValueError(f"Unsafe artifact_name: {artifact_name!r}")
    if status not in ("baseline", "draft_candidate", "archived"):
        raise ValueError(f"Invalid version status: {status!r}")

    root = validate_evolution_store_dir(store_dir, allowed_root=allowed_root, repo_root=repo_root)
    raw = content.encode("utf-8") if isinstance(content, str) else content
    content_sha = sha256_bytes(raw)
    version_id = f"sha256:{content_sha}"
    rel_blob = f"versions/{artifact_kind}/{artifact_name}/sha256_{content_sha}.md"
    rel_meta = f"versions/{artifact_kind}/{artifact_name}/sha256_{content_sha}.json"

    atomic_write_bytes(root / rel_blob, raw, expected_sha256=content_sha, allow_overwrite=False)

    metadata: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "version_id": version_id,
        "artifact_kind": artifact_kind,
        "artifact_name": artifact_name,
        "parent_version_id": parent_version_id,
        "source_origin": source_origin,
        "content_sha256": content_sha,
        "byte_length": len(raw),
        "stored_rel_path": rel_blob,
        "author_role": author_role,
        "status": status,
        "created_at_utc": created_at_utc or "",
        "redacted_summary": redact_text(summary)[:500],
    }
    meta_path = root / rel_meta
    if not meta_path.exists():
        atomic_write_json(meta_path, metadata, allow_overwrite=False)
    return metadata


def list_versions(
    store_dir: str | pathlib.Path,
    *,
    allowed_root: pathlib.Path | None = None,
    repo_root: pathlib.Path | None = None,
) -> list[dict[str, Any]]:
    """Return deterministically sorted version metadata entries."""
    root = validate_evolution_store_dir(store_dir, allowed_root=allowed_root, repo_root=repo_root)
    versions_dir = root / "versions"
    if not versions_dir.exists():
        return []
    out: list[dict[str, Any]] = []
    for path in sorted(versions_dir.rglob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            out.append(data)
    out.sort(
        key=lambda d: (
            str(d.get("artifact_kind")),
            str(d.get("artifact_name")),
            str(d.get("version_id")),
        )
    )
    return out


# ---------------------------------------------------------------------------
# 2. Frozen Benchmark Manager (Cluster-Aware 3-Way Split & Lineage)
# ---------------------------------------------------------------------------


def _compute_holdout_manifest_hash(holdout_tasks: list[dict[str, Any]]) -> str:
    canonical_tasks = sorted(
        (
            {
                "task_id": str(t["task_id"]),
                "cluster_id": str(t["cluster_id"]),
                "base_commit_oid": str(t.get("base_commit_oid", "")),
                "verification_cmd_sha256": str(t.get("verification_cmd_sha256", "")),
                "record_sha256": str(t.get("record_sha256", "")),
            }
            for t in holdout_tasks
        ),
        key=lambda item: (item["cluster_id"], item["task_id"]),
    )
    return sha256_canonical({"holdout_tasks": canonical_tasks})


def validate_human_authorization(auth: Any) -> dict[str, str]:
    """Validate required fields and timezone-aware ISO-8601 timestamp."""
    if not isinstance(auth, dict):
        raise ValueError("human_authorization must be a mapping.")
    validated: dict[str, str] = {}
    for key in _REQUIRED_AUTH_KEYS:
        val = auth.get(key)
        if not isinstance(val, str) or not val.strip():
            raise ValueError(
                f"human_authorization[{key!r}] must be a non-empty string."
            )
        validated[key] = val.strip()
    ts_raw = validated["authorized_at_utc"]
    ts_norm = ts_raw[:-1] + "+00:00" if ts_raw.endswith("Z") else ts_raw
    try:
        parsed = datetime.datetime.fromisoformat(ts_norm)
    except ValueError as exc:
        raise ValueError(
            f"human_authorization['authorized_at_utc'] is not valid ISO-8601: {ts_raw!r}"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(
            "human_authorization['authorized_at_utc'] must include timezone offset."
        )
    return validated


def create_benchmark_manifest(
    *,
    benchmark_name: str,
    tasks: list[dict[str, Any]],
    split_seed: int = 42,
    split_ratios: dict[str, float] | None = None,
    supersedes_benchmark_id: str | None = None,
    human_authorization: dict[str, str] | None = None,
    created_at_utc: str | None = None,
) -> dict[str, Any]:
    """Create a frozen benchmark manifest with deterministic cluster-atomic 3-way split."""
    if not tasks:
        raise ValueError("Benchmark manifest requires at least one task.")
    validated_auth = (
        validate_human_authorization(human_authorization)
        if human_authorization is not None
        else None
    )
    if supersedes_benchmark_id is not None and validated_auth is None:
        raise ValueError(
            "Creating a successor benchmark requires explicit human_authorization metadata."
        )
    ratios = split_ratios or {"train": 0.6, "validation": 0.2, "holdout": 0.2}
    if set(ratios.keys()) != {"train", "validation", "holdout"}:
        raise ValueError("split_ratios must contain exactly train, validation, holdout.")
    total_ratio = sum(ratios.values())
    if abs(total_ratio - 1.0) > 1e-6:
        raise ValueError(f"split_ratios must sum to 1.0, got {total_ratio}")

    seen_task_ids: set[str] = set()
    by_cluster: dict[str, list[dict[str, Any]]] = {}
    for task in tasks:
        tid = str(task.get("task_id", "")).strip()
        cid = str(
            task.get("cluster_id") or task.get("task_family") or task.get("run_id") or ""
        ).strip()
        if not tid or not cid:
            raise ValueError("Every benchmark task requires non-empty task_id and cluster_id.")
        if tid in seen_task_ids:
            raise BenchmarkLeakageError(f"Duplicate task_id in benchmark: {tid}")
        seen_task_ids.add(tid)
        by_cluster.setdefault(cid, []).append(task)

    cluster_ids = sorted(by_cluster.keys())
    rng = random.Random(split_seed)
    rng.shuffle(cluster_ids)
    n_clusters = len(cluster_ids)

    if n_clusters >= 3:
        n_holdout = max(1, round(n_clusters * ratios["holdout"]))
        n_val = max(1, round(n_clusters * ratios["validation"]))
    else:
        n_holdout = 1 if n_clusters >= 1 else 0
        n_val = 1 if n_clusters == 2 else 0
    n_train = max(0, n_clusters - n_holdout - n_val)
    if n_clusters >= 3 and n_train == 0:
        n_train = 1
        if n_holdout > 1:
            n_holdout -= 1
        elif n_val > 1:
            n_val -= 1

    train_clusters = set(cluster_ids[:n_train])
    val_clusters = set(cluster_ids[n_train : n_train + n_val])

    frozen_tasks: list[dict[str, Any]] = []
    for cid in sorted(by_cluster.keys()):
        if cid in train_clusters:
            split = "train"
        elif cid in val_clusters:
            split = "validation"
        else:
            split = "holdout"
        for task in sorted(by_cluster[cid], key=lambda item: str(item["task_id"])):
            comp = _eval.classify_complexity(
                allow_files=list(task.get("expected_allowlist", [])),
                depends_on=list(task.get("depends_on", [])),
                tests=list(task.get("tests", [])),
            )
            frozen_tasks.append(
                {
                    "task_id": str(task["task_id"]),
                    "cluster_id": cid,
                    "split": split,
                    "task_category": str(task.get("task_category") or comp.category),
                    "complexity_tier": str(task.get("complexity_tier") or comp.tier),
                    "base_commit_oid": str(task.get("base_commit_oid", "")),
                    "verification_cmd_sha256": str(task.get("verification_cmd_sha256", "")),
                    "expected_allowlist": sorted(
                        str(p) for p in task.get("expected_allowlist", [])
                    ),
                    "record_sha256": str(task.get("record_sha256", "")),
                    "baseline_assertion_count": task.get("baseline_assertion_count"),
                    "min_assertion_ratio": task.get("min_assertion_ratio"),
                }
            )

    holdout_tasks = [t for t in frozen_tasks if t["split"] == "holdout"]
    holdout_manifest_hash = _compute_holdout_manifest_hash(holdout_tasks)
    manifest_core: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "benchmark_name": benchmark_name,
        "supersedes_benchmark_id": supersedes_benchmark_id,
        "human_authorization": validated_auth,
        "evaluator_version": EVALUATOR_VERSION,
        "metric_definition_version": METRIC_DEFINITION_VERSION,
        "complexity_classifier_version": COMPLEXITY_CLASSIFIER_VERSION,
        "split_seed": split_seed,
        "split_ratios": ratios,
        "holdout_manifest_hash": holdout_manifest_hash,
        "tasks": frozen_tasks,
    }
    benchmark_id = f"sha256:{sha256_canonical(manifest_core)}"
    manifest = dict(manifest_core)
    manifest["benchmark_id"] = benchmark_id
    manifest["created_at_utc"] = created_at_utc or ""
    validate_benchmark_manifest(manifest)
    return manifest


def validate_benchmark_manifest(manifest: dict[str, Any]) -> None:
    """Validate zero task/cluster leakage and verify benchmark & holdout hashes."""
    tasks = manifest.get("tasks", [])
    if not isinstance(tasks, list) or not tasks:
        raise BenchmarkLeakageError("Benchmark manifest has no tasks.")
    cluster_to_split: dict[str, str] = {}
    seen_tasks: set[str] = set()
    holdout_tasks: list[dict[str, Any]] = []
    for task in tasks:
        tid = str(task.get("task_id", ""))
        cid = str(task.get("cluster_id", ""))
        split = str(task.get("split", ""))
        if split not in ("train", "validation", "holdout"):
            raise BenchmarkLeakageError(f"Invalid split {split!r} for task {tid}")
        if tid in seen_tasks:
            raise BenchmarkLeakageError(f"Task leakage detected: duplicate task_id {tid}")
        seen_tasks.add(tid)
        prior_split = cluster_to_split.get(cid)
        if prior_split is not None and prior_split != split:
            raise BenchmarkLeakageError(
                f"Cluster leakage detected: cluster {cid} appears in both {prior_split} and {split}"
            )
        cluster_to_split[cid] = split
        if split == "holdout":
            holdout_tasks.append(task)

    if not holdout_tasks:
        raise BenchmarkLeakageError(
            "Benchmark manifest must contain at least one holdout task."
        )
    computed_holdout = _compute_holdout_manifest_hash(holdout_tasks)
    if manifest.get("holdout_manifest_hash") != computed_holdout:
        raise StorageCorruptionError(
            f"holdout_manifest_hash mismatch: expected {computed_holdout}, "
            f"got {manifest.get('holdout_manifest_hash')}"
        )

    auth_raw = manifest.get("human_authorization")
    if manifest.get("supersedes_benchmark_id") is not None:
        if auth_raw is None:
            raise ValueError(
                "Successor benchmark manifest is missing required human_authorization."
            )
        validate_human_authorization(auth_raw)
    elif auth_raw is not None:
        validate_human_authorization(auth_raw)

    manifest_core: dict[str, Any] = {
        "schema_version": manifest.get("schema_version"),
        "benchmark_name": manifest.get("benchmark_name"),
        "supersedes_benchmark_id": manifest.get("supersedes_benchmark_id"),
        "human_authorization": auth_raw,
        "evaluator_version": manifest.get("evaluator_version"),
        "metric_definition_version": manifest.get("metric_definition_version"),
        "complexity_classifier_version": manifest.get("complexity_classifier_version"),
        "split_seed": manifest.get("split_seed"),
        "split_ratios": manifest.get("split_ratios"),
        "holdout_manifest_hash": computed_holdout,
        "tasks": tasks,
    }
    expected_benchmark_id = f"sha256:{sha256_canonical(manifest_core)}"
    if manifest.get("benchmark_id") != expected_benchmark_id:
        raise StorageCorruptionError(
            f"benchmark_id mismatch: expected {expected_benchmark_id}, "
            f"got {manifest.get('benchmark_id')}"
        )


# ---------------------------------------------------------------------------
# 3. Separated Identity Hashes (4 distinct concepts)
# ---------------------------------------------------------------------------


def compute_candidate_config_hash(
    *,
    baseline_content_sha256: str,
    candidate_content_sha256: str,
    provider: str,
    model_id: str,
    model_version: str,
    execution_config: dict[str, Any],
) -> str:
    """Compute immutable candidate config hash (excludes post-execution artifacts)."""
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "baseline_content_sha256": baseline_content_sha256,
        "candidate_content_sha256": candidate_content_sha256,
        "provider": provider,
        "model_id": model_id,
        "model_version": model_version,
        "execution_config": {
            "timeout_s": execution_config.get("timeout_s"),
            "max_retries": execution_config.get("max_retries"),
            "repetitions": execution_config.get("repetitions", 1),
            "require_containment": execution_config.get("require_containment", True),
            "max_workers": execution_config.get("max_workers", 2),
            "temperature": execution_config.get("temperature"),
            "top_p": execution_config.get("top_p"),
            "max_tokens": execution_config.get("max_tokens"),
            "reasoning_effort": execution_config.get("reasoning_effort"),
        },
    }
    return sha256_canonical(payload)


def compute_evaluation_plan_hash(
    *,
    benchmark_id: str,
    holdout_manifest_hash: str,
    evaluation_criteria_sha256: str,
    experiment_mode: str,
    split_seed: int,
    eval_seed: int,
    eval_split_policy: str = DEFAULT_EVAL_SPLIT_POLICY,
    evaluator_version: str = EVALUATOR_VERSION,
    metric_definition_version: str = METRIC_DEFINITION_VERSION,
    complexity_classifier_version: str = COMPLEXITY_CLASSIFIER_VERSION,
) -> str:
    """Compute deterministic evaluation plan hash (excludes artifacts & timestamps)."""
    if experiment_mode not in VALID_EXPERIMENT_MODES:
        raise ValueError(f"Unsupported experiment_mode: {experiment_mode!r}")
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "benchmark_id": benchmark_id,
        "holdout_manifest_hash": holdout_manifest_hash,
        "evaluation_criteria_sha256": evaluation_criteria_sha256,
        "experiment_mode": experiment_mode,
        "split_seed": split_seed,
        "eval_seed": eval_seed,
        "eval_split_policy": eval_split_policy,
        "evaluator_version": evaluator_version,
        "metric_definition_version": metric_definition_version,
        "complexity_classifier_version": complexity_classifier_version,
    }
    return sha256_canonical(payload)


def compute_experiment_id(
    *,
    benchmark_id: str,
    baseline_version_id: str,
    candidate_version_id: str,
    baseline_content_sha256: str,
    candidate_content_sha256: str,
    models: list[dict[str, str]],
    execution_config: dict[str, Any],
    evaluation_criteria_sha256: str,
    experiment_mode: str,
    split_seed: int,
    eval_seed: int,
    eval_split_policy: str = DEFAULT_EVAL_SPLIT_POLICY,
) -> str:
    """Compute comprehensive deterministic experiment_id excluding volatile fields."""
    if experiment_mode not in VALID_EXPERIMENT_MODES:
        raise ValueError(f"Unsupported experiment_mode: {experiment_mode!r}")
    sorted_models = sorted(
        (
            {
                "provider": str(m.get("provider", "")),
                "model_id": str(m.get("model_id", "")),
                "model_version": str(m.get("model_version", "unknown")),
            }
            for m in models
        ),
        key=lambda item: (item["provider"], item["model_id"], item["model_version"]),
    )
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "experiment_mode": experiment_mode,
        "benchmark_id": benchmark_id,
        "baseline_version_id": baseline_version_id,
        "candidate_version_id": candidate_version_id,
        "baseline_content_sha256": baseline_content_sha256,
        "candidate_content_sha256": candidate_content_sha256,
        "models": sorted_models,
        "execution_config": {
            "timeout_s": execution_config.get("timeout_s"),
            "max_retries": execution_config.get("max_retries"),
            "repetitions": execution_config.get("repetitions", 1),
            "require_containment": execution_config.get("require_containment", True),
            "max_workers": execution_config.get("max_workers", 2),
            "temperature": execution_config.get("temperature"),
            "top_p": execution_config.get("top_p"),
            "max_tokens": execution_config.get("max_tokens"),
            "reasoning_effort": execution_config.get("reasoning_effort"),
        },
        "evaluation_criteria_sha256": evaluation_criteria_sha256,
        "split_seed": split_seed,
        "eval_seed": eval_seed,
        "eval_split_policy": eval_split_policy,
        "evaluator_version": EVALUATOR_VERSION,
        "metric_definition_version": METRIC_DEFINITION_VERSION,
        "complexity_classifier_version": COMPLEXITY_CLASSIFIER_VERSION,
    }
    return f"exp:{sha256_canonical(payload)}"


_ENVELOPE_AUTHORITATIVE_FIELDS: tuple[str, ...] = (
    "task_id",
    "cluster_id",
    "candidate_config_hash",
    "repetition_index",
    "attempt_index",
    "exit_code",
    "execution_started",
    "first_pass_success",
    "independent_verified_pass",
    "agent_claimed_pass",
    "regression_detected",
    "false_pass_detected",
    "allowlist_violation",
    "correction_cycles",
    "duration_s",
    "actual_cost_usd",
    "cost_is_authoritative",
    "observed_assertion_count",
)
_FACTORIAL_ROLE_KEYS: frozenset[str] = frozenset({"I0_M0", "I1_M0", "I0_M1", "I1_M1"})


def encode_artifact_envelope(artifact: dict[str, Any]) -> tuple[bytes, str]:
    """Encode canonical immutable artifact record bytes and return (bytes, sha256).

    Omits optional index fields when absent so omission can default to 0, while
    preserving explicit None (JSON null) so verify_artifact_envelope rejects it.
    """
    payload: dict[str, Any] = {}
    for field in _ENVELOPE_AUTHORITATIVE_FIELDS:
        if field in ("repetition_index", "attempt_index"):
            if field in artifact:
                payload[field] = artifact[field]
        else:
            payload[field] = artifact.get(field)
    raw = (canonical_json(payload) + "\n").encode("utf-8")
    return raw, sha256_bytes(raw)


def verify_artifact_envelope(artifact: dict[str, Any], raw_bytes: bytes) -> dict[str, Any]:
    """Verify raw artifact bytes, strict field types, and decode authoritative fields.

    Rejects hash mismatch, invalid JSON, non-object payloads, invalid field types
    (e.g. string "false" for boolean flags), explicit null for repetition_index or
    attempt_index, negative indices, NaN/Infinity floats, missing required fields,
    and ANY disagreement between caller-supplied structured fields and decoded bytes.
    """
    actual_sha = verify_artifact_source_bytes(artifact, raw_bytes)
    try:
        decoded = json.loads(raw_bytes.decode("utf-8"))
    except Exception as exc:
        raise StorageCorruptionError(
            f"Invalid canonical artifact JSON for task {artifact.get('task_id')!r}: {exc}"
        ) from exc
    if not isinstance(decoded, dict):
        raise StorageCorruptionError(
            f"Canonical artifact envelope must be a JSON object for task "
            f"{artifact.get('task_id')!r}."
        )
    for field in _ENVELOPE_AUTHORITATIVE_FIELDS:
        if field in artifact:
            outer_val = artifact[field]
            if field in ("repetition_index", "attempt_index"):
                if (
                    outer_val is None
                    or isinstance(outer_val, bool)
                    or not isinstance(outer_val, int)
                    or outer_val < 0
                ):
                    raise StorageCorruptionError(
                        f"Outer artifact field {field!r} must be a non-negative int "
                        f"(explicit null/bool forbidden), got {outer_val!r}."
                    )
                if field not in decoded or type(outer_val) is not type(decoded[field]):
                    raise StorageCorruptionError(
                        f"Artifact envelope mismatch on field {field!r} for task "
                        f"{artifact.get('task_id')!r}: outer {outer_val!r} "
                        f"({type(outer_val).__name__}) vs decoded {decoded.get(field)!r}."
                    )
            if type(outer_val) is not type(decoded.get(field)) or outer_val != decoded.get(field):
                raise StorageCorruptionError(
                    f"Artifact envelope mismatch on field {field!r} for task "
                    f"{artifact.get('task_id')!r}: caller supplied {outer_val!r}, "
                    f"verified record has {decoded.get(field)!r}."
                )

    # Required identity & boolean outcome fields must exist with strict types
    for req_id in ("task_id", "cluster_id", "candidate_config_hash"):
        val = decoded.get(req_id)
        try:
            _validate_cell_value(req_id, val)
        except ValueError as exc:
            raise StorageCorruptionError(
                f"Invalid required envelope field {req_id!r}: {exc}"
            ) from exc

    for req_bool in ("execution_started", "independent_verified_pass"):
        val = decoded.get(req_bool)
        if not isinstance(val, bool):
            raise StorageCorruptionError(
                f"Envelope field {req_bool!r} must be a bool, got {type(val).__name__} ({val!r})."
            )

    # Omission of repetition_index/attempt_index defaults to 0; explicit null is rejected
    for idx_field in ("repetition_index", "attempt_index"):
        if idx_field in decoded:
            val = decoded[idx_field]
            if val is None or isinstance(val, bool) or not isinstance(val, int) or val < 0:
                raise StorageCorruptionError(
                    f"Envelope field {idx_field!r} must be a non-negative int "
                    f"(explicit null forbidden), got {val!r}."
                )

    # Validate every other present non-None field using _validate_cell_value
    for field in _ENVELOPE_AUTHORITATIVE_FIELDS:
        if field in ("task_id", "cluster_id", "candidate_config_hash"):
            continue
        if field in ("repetition_index", "attempt_index"):
            continue
        if field == "cost_is_authoritative":
            val = decoded.get(field)
            if val is not None and not isinstance(val, bool):
                raise StorageCorruptionError(
                    f"Envelope field 'cost_is_authoritative' must be bool or None, got {val!r}."
                )
            continue
        val = decoded.get(field)
        if val is None:
            continue
        try:
            _validate_cell_value(field, val)
        except ValueError as exc:
            raise StorageCorruptionError(
                f"Invalid envelope field {field!r}: {exc}"
            ) from exc

    result = dict(decoded)
    result["source_sha256"] = actual_sha
    return result


def verify_artifact_source_bytes(artifact: dict[str, Any], raw_bytes: bytes) -> str:
    """Verify actual artifact bytes match declared source_sha256."""
    actual = sha256_bytes(raw_bytes)
    declared = str(artifact.get("source_sha256", ""))
    if not declared or actual != declared:
        raise StorageCorruptionError(
            f"Artifact source_sha256 mismatch for task {artifact.get('task_id')!r}: "
            f"declared {declared!r}, actual {actual!r}"
        )
    return actual


def compute_artifact_manifest_hash(artifacts: list[dict[str, Any]]) -> str:
    """Compute SHA-256 manifest hash binding artifacts AND evaluated outcome fields."""
    canonical_entries = sorted(
        (
            {
                "task_id": str(a.get("task_id", "")),
                "cluster_id": str(a.get("cluster_id", "")),
                "candidate_config_hash": str(a.get("candidate_config_hash", "")),
                "repetition_index": int(a.get("repetition_index") or 0),
                "attempt_index": int(a.get("attempt_index") or 0),
                "exit_code": a.get("exit_code"),
                "execution_started": bool(a.get("execution_started", False)),
                "first_pass_success": bool(a.get("first_pass_success", False)),
                "independent_verified_pass": bool(a.get("independent_verified_pass", False)),
                "agent_claimed_pass": bool(a.get("agent_claimed_pass", False)),
                "regression_detected": bool(a.get("regression_detected", False)),
                "false_pass_detected": bool(a.get("false_pass_detected", False)),
                "allowlist_violation": bool(a.get("allowlist_violation", False)),
                "correction_cycles": a.get("correction_cycles"),
                "duration_s": a.get("duration_s"),
                "actual_cost_usd": a.get("actual_cost_usd"),
                "cost_is_authoritative": bool(a.get("cost_is_authoritative", False)),
                "observed_assertion_count": a.get("observed_assertion_count"),
                "source_sha256": str(a.get("source_sha256", "")),
            }
            for a in artifacts
        ),
        key=lambda item: (
            str(item["candidate_config_hash"]),
            str(item["task_id"]),
            int(str(item["repetition_index"])),
            int(str(item["attempt_index"])),
            str(item["source_sha256"]),
        ),
    )
    return sha256_canonical({"artifacts": canonical_entries})


def compute_evaluation_id(
    *,
    campaign_id: str,
    candidate_config_hash: str,
    evaluation_plan_hash: str,
    artifact_manifest_hash: str,
) -> str:
    """Bind campaign, candidate config, evaluation plan, and artifact manifest."""
    return sha256_canonical(
        {
            "campaign_id": campaign_id,
            "candidate_config_hash": candidate_config_hash,
            "evaluation_plan_hash": evaluation_plan_hash,
            "artifact_manifest_hash": artifact_manifest_hash,
        }
    )


def validate_campaign(
    campaign: dict[str, Any],
    benchmark_manifest: dict[str, Any],
) -> None:
    """Authoritative campaign identity validator.

    Recomputes evaluation_plan_hash and campaign_id from canonical campaign-core
    fields, validates experiment_id/mode/repetitions/factorial_roles/eval_seed,
    and independently derives holdout_task_ids, holdout_cluster_ids, and
    holdout_record_sha256s from the validated benchmark manifest.
    """
    validate_benchmark_manifest(benchmark_manifest)
    benchmark_id = str(benchmark_manifest["benchmark_id"])
    holdout_hash = str(benchmark_manifest["holdout_manifest_hash"])

    if campaign.get("benchmark_id") != benchmark_id:
        raise HoldoutCandidateMismatchError(
            f"Campaign benchmark_id {campaign.get('benchmark_id')!r} does not match "
            f"manifest benchmark_id {benchmark_id!r}."
        )
    if campaign.get("holdout_manifest_hash") != holdout_hash:
        raise HoldoutCandidateMismatchError(
            f"Campaign holdout_manifest_hash {campaign.get('holdout_manifest_hash')!r} "
            f"does not match manifest holdout_manifest_hash {holdout_hash!r}."
        )

    exp_mode = campaign.get("experiment_mode")
    if not isinstance(exp_mode, str) or exp_mode not in VALID_EXPERIMENT_MODES:
        raise HoldoutCandidateMismatchError(f"Invalid experiment_mode: {exp_mode!r}")

    raw_reps = campaign.get("expected_repetitions")
    if isinstance(raw_reps, bool) or not isinstance(raw_reps, int) or raw_reps < 1:
        raise HoldoutCandidateMismatchError(
            f"campaign['expected_repetitions'] must be an integer >= 1, got {raw_reps!r}."
        )

    eval_seed = campaign.get("eval_seed")
    if isinstance(eval_seed, bool) or not isinstance(eval_seed, int):
        raise HoldoutCandidateMismatchError(
            f"campaign['eval_seed'] must be an integer, got {eval_seed!r}."
        )

    cands_raw = campaign.get("candidate_config_hashes")
    if not isinstance(cands_raw, list) or not cands_raw:
        raise HoldoutCandidateMismatchError(
            "campaign['candidate_config_hashes'] must be a non-empty list."
        )
    cand_strs = [str(h) for h in cands_raw]
    if len(cand_strs) != len(set(cand_strs)):
        raise HoldoutCandidateMismatchError(
            "campaign['candidate_config_hashes'] contains duplicate candidate hashes."
        )
    sorted_candidates = sorted(cand_strs)

    criteria_sha = campaign.get("evaluation_criteria_sha256")
    if not isinstance(criteria_sha, str) or not criteria_sha.strip():
        raise HoldoutCandidateMismatchError(
            "campaign['evaluation_criteria_sha256'] must be a non-empty string."
        )

    roles = campaign.get("factorial_roles")
    if exp_mode == "factorial_2x2":
        if not isinstance(roles, dict) or set(roles.keys()) != _FACTORIAL_ROLE_KEYS:
            raise IncomparableExperimentError(
                "factorial_2x2 campaign requires factorial_roles I0_M0, I1_M0, I0_M1, I1_M1."
            )
        if len(set(roles.values())) != 4:
            raise IncomparableExperimentError(
                "factorial_2x2 requires four distinct candidate_config_hashes."
            )
        for role, ch in roles.items():
            if ch not in sorted_candidates:
                raise IncomparableExperimentError(
                    f"factorial_roles[{role!r}]={ch!r} is not in candidate_config_hashes."
                )
        canonical_roles: dict[str, str] | None = dict(sorted(roles.items()))
    else:
        canonical_roles = dict(sorted(roles.items())) if isinstance(roles, dict) else None

    split_policy = campaign.get("eval_split_policy")
    if not isinstance(split_policy, str) or not split_policy.strip():
        raise HoldoutCandidateMismatchError(
            "campaign['eval_split_policy'] must be a non-empty string."
        )

    expected_plan_hash = compute_evaluation_plan_hash(
        benchmark_id=benchmark_id,
        holdout_manifest_hash=holdout_hash,
        evaluation_criteria_sha256=criteria_sha,
        experiment_mode=exp_mode,
        split_seed=int(benchmark_manifest["split_seed"]),
        eval_seed=eval_seed,
        eval_split_policy=split_policy,
    )
    if campaign.get("evaluation_plan_hash") != expected_plan_hash:
        raise HoldoutCandidateMismatchError(
            f"evaluation_plan_hash mismatch: expected {expected_plan_hash}, "
            f"got {campaign.get('evaluation_plan_hash')}"
        )

    exp_id = campaign.get("experiment_id")
    if not isinstance(exp_id, str) or not exp_id.strip():
        raise HoldoutCandidateMismatchError("campaign['experiment_id'] must be a non-empty string.")

    campaign_core: dict[str, Any] = {
        "schema_version": campaign.get("schema_version"),
        "experiment_id": exp_id,
        "benchmark_id": benchmark_id,
        "holdout_manifest_hash": holdout_hash,
        "candidate_config_hashes": sorted_candidates,
        "evaluation_plan_hash": expected_plan_hash,
        "evaluation_criteria_sha256": criteria_sha,
        "experiment_mode": exp_mode,
        "eval_seed": eval_seed,
        "eval_split_policy": split_policy,
        "expected_repetitions": raw_reps,
        "factorial_roles": canonical_roles,
    }
    expected_campaign_id = f"camp:{sha256_canonical(campaign_core)}"
    if campaign.get("campaign_id") != expected_campaign_id:
        raise HoldoutCandidateMismatchError(
            f"campaign_id mismatch: expected {expected_campaign_id}, "
            f"got {campaign.get('campaign_id')}"
        )

    # Independently derive holdout metadata lists from validated benchmark manifest
    holdout_tasks = [t for t in benchmark_manifest["tasks"] if t["split"] == "holdout"]
    expected_task_ids = sorted(str(t["task_id"]) for t in holdout_tasks)
    expected_cluster_ids = sorted({str(t["cluster_id"]) for t in holdout_tasks})
    expected_record_shas = sorted(
        {str(t.get("record_sha256", "")) for t in holdout_tasks if t.get("record_sha256")}
    )
    if campaign.get("holdout_task_ids") != expected_task_ids:
        raise HoldoutCandidateMismatchError(
            "campaign['holdout_task_ids'] does not match validated benchmark manifest."
        )
    if campaign.get("holdout_cluster_ids") != expected_cluster_ids:
        raise HoldoutCandidateMismatchError(
            "campaign['holdout_cluster_ids'] does not match validated benchmark manifest."
        )
    if campaign.get("holdout_record_sha256s") != expected_record_shas:
        raise HoldoutCandidateMismatchError(
            "campaign['holdout_record_sha256s'] does not match validated benchmark manifest."
        )


def freeze_campaign(
    *,
    benchmark_manifest: dict[str, Any],
    candidate_config_hashes: list[str],
    evaluation_plan: dict[str, Any],
    evaluation_criteria_sha256: str,
    expected_repetitions: int = 1,
    experiment_id: str | None = None,
    factorial_roles: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Freeze a preregistered ExperimentCampaign before any holdout access."""
    validate_benchmark_manifest(benchmark_manifest)
    if not candidate_config_hashes:
        raise ValueError("ExperimentCampaign requires at least one candidate_config_hash.")
    if (
        isinstance(expected_repetitions, bool)
        or not isinstance(expected_repetitions, int)
        or expected_repetitions < 1
    ):
        raise ValueError("expected_repetitions must be an integer >= 1.")
    cand_strs = [str(h) for h in candidate_config_hashes]
    if len(cand_strs) != len(set(cand_strs)):
        raise ValueError("Duplicate candidate_config_hashes are not allowed.")
    sorted_candidates = sorted(cand_strs)
    exp_mode = str(evaluation_plan["experiment_mode"])
    if exp_mode == "factorial_2x2":
        if factorial_roles is None or set(factorial_roles.keys()) != _FACTORIAL_ROLE_KEYS:
            raise IncomparableExperimentError(
                "factorial_2x2 campaign requires factorial_roles with exact keys "
                "I0_M0, I1_M0, I0_M1, I1_M1."
            )
        if len(set(factorial_roles.values())) != 4:
            raise IncomparableExperimentError(
                "factorial_2x2 requires four distinct candidate_config_hashes across "
                "I0_M0, I1_M0, I0_M1, I1_M1."
            )
        for role, ch in factorial_roles.items():
            if ch not in sorted_candidates:
                raise IncomparableExperimentError(
                    f"factorial_roles[{role!r}]={ch!r} is not in candidate_config_hashes."
                )
    holdout_hash = str(benchmark_manifest["holdout_manifest_hash"])
    benchmark_id = str(benchmark_manifest["benchmark_id"])
    eval_seed = int(evaluation_plan.get("eval_seed", 42))
    split_policy = str(evaluation_plan.get("eval_split_policy", DEFAULT_EVAL_SPLIT_POLICY))
    plan_hash = compute_evaluation_plan_hash(
        benchmark_id=benchmark_id,
        holdout_manifest_hash=holdout_hash,
        evaluation_criteria_sha256=evaluation_criteria_sha256,
        experiment_mode=exp_mode,
        split_seed=int(benchmark_manifest["split_seed"]),
        eval_seed=eval_seed,
        eval_split_policy=split_policy,
    )
    resolved_experiment_id = experiment_id or (
        "exp:"
        + sha256_canonical(
            {
                "benchmark_id": benchmark_id,
                "candidate_config_hashes": sorted_candidates,
                "evaluation_plan_hash": plan_hash,
                "expected_repetitions": expected_repetitions,
                "factorial_roles": factorial_roles,
            }
        )
    )
    campaign_core: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "experiment_id": resolved_experiment_id,
        "benchmark_id": benchmark_id,
        "holdout_manifest_hash": holdout_hash,
        "candidate_config_hashes": sorted_candidates,
        "evaluation_plan_hash": plan_hash,
        "evaluation_criteria_sha256": evaluation_criteria_sha256,
        "experiment_mode": exp_mode,
        "eval_seed": eval_seed,
        "eval_split_policy": split_policy,
        "expected_repetitions": expected_repetitions,
        "factorial_roles": dict(sorted(factorial_roles.items())) if factorial_roles else None,
    }
    campaign_id = f"camp:{sha256_canonical(campaign_core)}"
    holdout_tasks = [t for t in benchmark_manifest["tasks"] if t["split"] == "holdout"]
    return {
        **campaign_core,
        "campaign_id": campaign_id,
        "holdout_task_ids": sorted(str(t["task_id"]) for t in holdout_tasks),
        "holdout_cluster_ids": sorted({str(t["cluster_id"]) for t in holdout_tasks}),
        "holdout_record_sha256s": sorted(
            {str(t.get("record_sha256", "")) for t in holdout_tasks if t.get("record_sha256")}
        ),
    }


# ---------------------------------------------------------------------------
# 4. Globally Unique Holdout Campaign Registry (holdout_registry.lock)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RegistryDecision:
    action: str  # "registered" | "resumed"
    entry: dict[str, Any]


class HoldoutCampaignRegistry:
    """Enforces at most one campaign per holdout_manifest_hash globally.

    Single OS-level lock (holdout_registry.lock) serializes lookup, uniqueness
    validation, lineage overlap detection, registration, state transitions, and
    atomic temp->fsync->os.replace persistence.
    """

    def __init__(
        self,
        store_dir: str | pathlib.Path,
        *,
        allowed_root: pathlib.Path | None = None,
        repo_root: pathlib.Path | None = None,
        lock_timeout_s: float = DEFAULT_LOCK_TIMEOUT_S,
    ) -> None:
        self.store_dir = validate_evolution_store_dir(
            store_dir, allowed_root=allowed_root, repo_root=repo_root
        )
        self.registry_path = self.store_dir / "holdout_registry.json"
        self.lock_timeout_s = lock_timeout_s

    def _load_unlocked(self) -> dict[str, Any]:
        if not self.registry_path.exists():
            return {"schema_version": REGISTRY_SCHEMA_VERSION, "entries": {}, "lineage_index": []}
        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise StorageCorruptionError(
                f"Corrupted holdout registry at {self.registry_path}: {exc}"
            ) from exc
        if (
            not isinstance(data, dict)
            or not isinstance(data.get("entries"), dict)
            or not isinstance(data.get("lineage_index"), list)
        ):
            raise StorageCorruptionError(
                f"Malformed holdout registry structure at {self.registry_path}"
            )
        return data

    def _save_unlocked(self, data: dict[str, Any]) -> None:
        atomic_write_json(self.registry_path, data, allow_overwrite=True)

    def read_snapshot(self) -> dict[str, Any]:
        """Read a consistent snapshot under the global registry lock."""
        fd = _acquire_named_lock(
            self.store_dir, "holdout_registry.lock", timeout_s=self.lock_timeout_s
        )
        try:
            return self._load_unlocked()
        finally:
            _release_named_lock(fd)

    def register_or_resume_campaign(
        self,
        campaign: dict[str, Any],
        *,
        artifact_manifest_hash: str | None = None,
        cumulative_manifest_hash: str | None = None,
        ingested_cell_hashes: dict[str, str] | None = None,
        verified_records: list[dict[str, Any]] | None = None,
        human_authorization: dict[str, str] | None = None,
    ) -> RegistryDecision:
        """Register uniquely by holdout_manifest_hash or append-only reconcile same campaign."""
        holdout_hash = str(campaign["holdout_manifest_hash"])
        campaign_id = str(campaign["campaign_id"])
        benchmark_id = str(campaign["benchmark_id"])
        plan_hash = str(campaign["evaluation_plan_hash"])
        candidate_hashes_raw = [str(h) for h in campaign["candidate_config_hashes"]]
        if len(candidate_hashes_raw) != len(set(candidate_hashes_raw)):
            raise HoldoutCandidateMismatchError(
                "campaign['candidate_config_hashes'] contains duplicate candidate hashes."
            )
        candidate_hashes = sorted(candidate_hashes_raw)
        holdout_tasks = {str(t) for t in campaign.get("holdout_task_ids", [])}
        holdout_clusters = {str(c) for c in campaign.get("holdout_cluster_ids", [])}
        holdout_records = {str(r) for r in campaign.get("holdout_record_sha256s", []) if r}
        incoming_cells = dict(ingested_cell_hashes or {})

        fd = _acquire_named_lock(
            self.store_dir, "holdout_registry.lock", timeout_s=self.lock_timeout_s
        )
        try:
            data = self._load_unlocked()
            entries: dict[str, Any] = data["entries"]
            existing = entries.get(holdout_hash)
            if existing is not None:
                if existing.get("campaign_id") != campaign_id:
                    raise HoldoutReuseError(
                        f"Holdout manifest {holdout_hash} is already bound to campaign "
                        f"{existing.get('campaign_id')} (state={existing.get('state')}); "
                        f"rejecting campaign {campaign_id}."
                    )
                if existing.get("state") == "CONSUMED":
                    raise HoldoutReuseError(
                        f"Holdout manifest {holdout_hash} is already CONSUMED "
                        f"(campaign {campaign_id}); use read_final_report() to fetch the "
                        "persisted report."
                    )
                if (
                    existing.get("benchmark_id") != benchmark_id
                    or existing.get("evaluation_plan_hash") != plan_hash
                    or existing.get("candidate_config_hashes") != candidate_hashes
                ):
                    raise HoldoutCandidateMismatchError(
                        f"Campaign {campaign_id} configuration drift detected on resume."
                    )
                prior_cells: dict[str, str] = dict(existing.get("ingested_cell_hashes") or {})
                bound_artifact_hash = existing.get("artifact_manifest_hash")
                changed = False

                # Compatibility rule (Finding C): a pre-existing artifact_manifest_hash
                # binding must NEVER be bypassed by entering the cell-based branch.
                if bound_artifact_hash is not None:
                    candidate_hash = (
                        artifact_manifest_hash
                        if artifact_manifest_hash is not None
                        else cumulative_manifest_hash
                    )
                    if candidate_hash is None or candidate_hash != bound_artifact_hash:
                        raise HoldoutCandidateMismatchError(
                            f"artifact_manifest_hash mismatch on resume for {campaign_id}: "
                            f"existing binding is {bound_artifact_hash}, got "
                            f"{candidate_hash!r}. Legacy manifest bindings require "
                            "the exact matching cumulative manifest hash."
                        )

                if prior_cells or incoming_cells:
                    # Append-only reconciliation: never allow replacing an existing cell
                    for cell_key, new_sha in incoming_cells.items():
                        old_sha = prior_cells.get(cell_key)
                        if old_sha is not None and old_sha != new_sha:
                            raise HoldoutCandidateMismatchError(
                                f"Cannot replace already-ingested cell {cell_key}: "
                                f"expected {old_sha}, got {new_sha}"
                            )
                        if old_sha is None:
                            prior_cells[cell_key] = new_sha
                            changed = True
                    existing["ingested_cell_hashes"] = prior_cells
                elif bound_artifact_hash is None and artifact_manifest_hash is not None:
                    existing["artifact_manifest_hash"] = artifact_manifest_hash
                    changed = True
                if verified_records:
                    self._persist_verified_records_unlocked(verified_records)
                if changed:
                    self._save_unlocked(data)
                return RegistryDecision(action="resumed", entry=dict(existing))

            # Lineage overlap guard against renamed/derived benchmarks
            for prior in data["lineage_index"]:
                prior_tasks = {str(t) for t in prior.get("holdout_task_ids", [])}
                prior_clusters = {str(c) for c in prior.get("holdout_cluster_ids", [])}
                prior_records = {str(r) for r in prior.get("holdout_record_sha256s", []) if r}
                if (
                    (holdout_tasks & prior_tasks)
                    or (holdout_clusters & prior_clusters)
                    or (holdout_records & prior_records)
                ):
                    if human_authorization is None:
                        raise HoldoutLineageOverlapError(
                            f"New holdout {holdout_hash} overlaps prior consumed holdout "
                            f"{prior.get('holdout_manifest_hash')} (campaign "
                            f"{prior.get('campaign_id')}); independent holdout release and "
                            "explicit human authorization required."
                        )
                    validate_human_authorization(human_authorization)

            entry: dict[str, Any] = {
                "holdout_manifest_hash": holdout_hash,
                "campaign_id": campaign_id,
                "benchmark_id": benchmark_id,
                "evaluation_plan_hash": plan_hash,
                "candidate_config_hashes": candidate_hashes,
                "artifact_manifest_hash": artifact_manifest_hash,
                "ingested_cell_hashes": incoming_cells,
                "report_sha256": None,
                "report_rel_path": None,
                "state": "LEASED_IN_PROGRESS",
            }
            entries[holdout_hash] = entry
            data["lineage_index"].append(
                {
                    "holdout_manifest_hash": holdout_hash,
                    "campaign_id": campaign_id,
                    "benchmark_id": benchmark_id,
                    "holdout_task_ids": sorted(holdout_tasks),
                    "holdout_cluster_ids": sorted(holdout_clusters),
                    "holdout_record_sha256s": sorted(holdout_records),
                }
            )
            if verified_records:
                self._persist_verified_records_unlocked(verified_records)
            self._save_unlocked(data)
            return RegistryDecision(action="registered", entry=dict(entry))
        finally:
            _release_named_lock(fd)

    def _persist_verified_records_unlocked(self, verified_records: list[dict[str, Any]]) -> None:
        for rec in verified_records:
            raw, sha = encode_artifact_envelope(rec)
            declared = str(rec.get("source_sha256", ""))
            if declared and declared != sha:
                raise StorageCorruptionError(
                    f"Refusing to persist record with mismatched source_sha256: "
                    f"declared {declared}, computed {sha}."
                )
            atomic_write_bytes(
                self.store_dir / "artifacts" / f"sha256_{sha}.json",
                raw,
                expected_sha256=sha,
                allow_overwrite=False,
            )

    def load_cumulative_records(
        self, holdout_manifest_hash: str, *, campaign_id: str
    ) -> list[dict[str, Any]]:
        """Load and SHA-256-verify all persisted records bound to a campaign."""
        fd = _acquire_named_lock(
            self.store_dir, "holdout_registry.lock", timeout_s=self.lock_timeout_s
        )
        try:
            data = self._load_unlocked()
            entry = data["entries"].get(holdout_manifest_hash)
            if entry is None:
                return []
            if entry.get("campaign_id") != campaign_id:
                raise HoldoutReuseError(
                    f"Campaign {campaign_id} does not own holdout {holdout_manifest_hash}."
                )
            cell_hashes: dict[str, str] = dict(entry.get("ingested_cell_hashes") or {})
            out: list[dict[str, Any]] = []
            for _cell_key, sha in sorted(cell_hashes.items()):
                path = self.store_dir / "artifacts" / f"sha256_{sha}.json"
                if not path.exists():
                    raise StorageCorruptionError(
                        f"Missing persisted artifact blob for sha256 {sha}."
                    )
                raw = path.read_bytes()
                if sha256_bytes(raw) != sha:
                    raise StorageCorruptionError(
                        f"Corrupted persisted artifact blob for sha256 {sha}."
                    )
                decoded = json.loads(raw.decode("utf-8"))
                decoded["source_sha256"] = sha
                out.append(decoded)
            return out
        finally:
            _release_named_lock(fd)

    def get_consumed_report_if_same_campaign(
        self, holdout_manifest_hash: str, *, campaign_id: str
    ) -> dict[str, Any] | None:
        """Return persisted final report if CONSUMED by same campaign; reject different."""
        fd = _acquire_named_lock(
            self.store_dir, "holdout_registry.lock", timeout_s=self.lock_timeout_s
        )
        try:
            data = self._load_unlocked()
            entry = data["entries"].get(holdout_manifest_hash)
            if entry is None:
                return None
            if entry.get("campaign_id") != campaign_id:
                raise HoldoutReuseError(
                    f"Holdout manifest {holdout_manifest_hash} is "
                    f"already bound to campaign {entry.get('campaign_id')} "
                    f"(state={entry.get('state')}); rejecting campaign {campaign_id}."
                )
            if entry.get("state") != "CONSUMED":
                return None
            report_rel = entry.get("report_rel_path")
            report_sha = entry.get("report_sha256")
            if not isinstance(report_rel, str) or not isinstance(report_sha, str):
                raise StorageCorruptionError(
                    f"CONSUMED holdout {holdout_manifest_hash} is missing persisted report."
                )
            raw = (self.store_dir / report_rel).read_bytes()
            if sha256_bytes(raw) != report_sha:
                raise StorageCorruptionError(
                    f"Persisted final report SHA-256 mismatch for {holdout_manifest_hash}."
                )
            loaded = json.loads(raw.decode("utf-8"))
            if not isinstance(loaded, dict):
                raise StorageCorruptionError("Persisted final report is not a JSON object.")
            return loaded
        finally:
            _release_named_lock(fd)

    def transition_state(
        self,
        holdout_manifest_hash: str,
        *,
        campaign_id: str,
        new_state: str,
        artifact_manifest_hash: str | None = None,
    ) -> dict[str, Any]:
        """Atomically transition a bound campaign entry under the global registry lock."""
        if new_state not in VALID_HOLDOUT_STATES:
            raise ValueError(f"Invalid holdout state: {new_state!r}")
        fd = _acquire_named_lock(
            self.store_dir, "holdout_registry.lock", timeout_s=self.lock_timeout_s
        )
        try:
            data = self._load_unlocked()
            entry = data["entries"].get(holdout_manifest_hash)
            if entry is None:
                raise HoldoutCandidateMismatchError(
                    f"No registry entry for holdout_manifest_hash {holdout_manifest_hash}"
                )
            if entry.get("campaign_id") != campaign_id:
                raise HoldoutReuseError(
                    f"Campaign {campaign_id} does not own holdout {holdout_manifest_hash} "
                    f"(owned by {entry.get('campaign_id')})"
                )
            if entry.get("state") == "CONSUMED":
                raise HoldoutReuseError(
                    f"Holdout {holdout_manifest_hash} is already CONSUMED (terminal state); "
                    f"cannot transition to {new_state}."
                )
            entry["state"] = new_state
            if artifact_manifest_hash is not None:
                if (
                    entry.get("artifact_manifest_hash") is not None
                    and entry["artifact_manifest_hash"] != artifact_manifest_hash
                ):
                    raise HoldoutCandidateMismatchError(
                        "Cannot change artifact_manifest_hash during state transition."
                    )
                entry["artifact_manifest_hash"] = artifact_manifest_hash
            self._save_unlocked(data)
            return dict(entry)
        finally:
            _release_named_lock(fd)

    def persist_final_report(
        self,
        holdout_manifest_hash: str,
        *,
        campaign_id: str,
        report: dict[str, Any],
        artifact_manifest_hash: str,
    ) -> dict[str, Any]:
        """Durably write content-addressed report BEFORE marking holdout CONSUMED."""
        report_bytes = (
            json.dumps(report, sort_keys=True, indent=2, ensure_ascii=True, allow_nan=False)
            + "\n"
        ).encode("utf-8")
        report_sha = sha256_bytes(report_bytes)
        report_rel = f"reports/sha256_{report_sha}.json"
        fd = _acquire_named_lock(
            self.store_dir, "holdout_registry.lock", timeout_s=self.lock_timeout_s
        )
        try:
            data = self._load_unlocked()
            entry = data["entries"].get(holdout_manifest_hash)
            if entry is None:
                raise HoldoutCandidateMismatchError(
                    f"No registry entry for holdout_manifest_hash {holdout_manifest_hash}"
                )
            if entry.get("campaign_id") != campaign_id:
                raise HoldoutReuseError(
                    f"Campaign {campaign_id} does not own holdout {holdout_manifest_hash}."
                )
            if entry.get("state") == "CONSUMED":
                raise HoldoutReuseError(
                    f"Holdout {holdout_manifest_hash} is already CONSUMED."
                )
            atomic_write_bytes(
                self.store_dir / report_rel,
                report_bytes,
                expected_sha256=report_sha,
                allow_overwrite=False,
            )
            entry["state"] = "CONSUMED"
            entry["artifact_manifest_hash"] = artifact_manifest_hash
            entry["report_sha256"] = report_sha
            entry["report_rel_path"] = report_rel
            self._save_unlocked(data)
            return dict(entry)
        finally:
            _release_named_lock(fd)

    def persist_or_get_final_report(
        self,
        holdout_manifest_hash: str,
        *,
        campaign_id: str,
        report: dict[str, Any],
        artifact_manifest_hash: str,
    ) -> dict[str, Any]:
        """Idempotently persist final report or return existing report for same campaign.

        Eliminates the TOCTOU race when two concurrent evaluations of the same
        campaign both pass preflight before either reaches CONSUMED. Different
        campaigns are always rejected with HoldoutReuseError.
        """
        report_bytes = (
            json.dumps(report, sort_keys=True, indent=2, ensure_ascii=True, allow_nan=False)
            + "\n"
        ).encode("utf-8")
        report_sha = sha256_bytes(report_bytes)
        report_rel = f"reports/sha256_{report_sha}.json"
        fd = _acquire_named_lock(
            self.store_dir, "holdout_registry.lock", timeout_s=self.lock_timeout_s
        )
        try:
            data = self._load_unlocked()
            entry = data["entries"].get(holdout_manifest_hash)
            if entry is None:
                raise HoldoutCandidateMismatchError(
                    f"No registry entry for holdout_manifest_hash {holdout_manifest_hash}"
                )
            if entry.get("campaign_id") != campaign_id:
                raise HoldoutReuseError(
                    f"Campaign {campaign_id} does not own holdout {holdout_manifest_hash}."
                )
            if entry.get("state") == "CONSUMED":
                existing_rel = entry.get("report_rel_path")
                existing_sha = entry.get("report_sha256")
                if not isinstance(existing_rel, str) or not isinstance(existing_sha, str):
                    raise StorageCorruptionError(
                        f"CONSUMED holdout {holdout_manifest_hash} is missing persisted report."
                    )
                raw = (self.store_dir / existing_rel).read_bytes()
                if sha256_bytes(raw) != existing_sha:
                    raise StorageCorruptionError(
                        f"Persisted final report SHA-256 mismatch for {holdout_manifest_hash}."
                    )
                loaded = json.loads(raw.decode("utf-8"))
                if not isinstance(loaded, dict):
                    raise StorageCorruptionError("Persisted final report is not a JSON object.")
                return loaded
            atomic_write_bytes(
                self.store_dir / report_rel,
                report_bytes,
                expected_sha256=report_sha,
                allow_overwrite=False,
            )
            entry["state"] = "CONSUMED"
            entry["artifact_manifest_hash"] = artifact_manifest_hash
            entry["report_sha256"] = report_sha
            entry["report_rel_path"] = report_rel
            self._save_unlocked(data)
            return report
        finally:
            _release_named_lock(fd)

    def read_final_report(
        self,
        holdout_manifest_hash: str,
        *,
        campaign_id: str,
    ) -> dict[str, Any]:
        """Retrieve the durably persisted report for a CONSUMED campaign."""
        fd = _acquire_named_lock(
            self.store_dir, "holdout_registry.lock", timeout_s=self.lock_timeout_s
        )
        try:
            data = self._load_unlocked()
            entry = data["entries"].get(holdout_manifest_hash)
            if entry is None:
                raise HoldoutCandidateMismatchError(
                    f"No registry entry for holdout_manifest_hash {holdout_manifest_hash}"
                )
            if entry.get("campaign_id") != campaign_id:
                raise HoldoutReuseError(
                    f"Campaign {campaign_id} does not own holdout {holdout_manifest_hash}."
                )
            report_rel = entry.get("report_rel_path")
            report_sha = entry.get("report_sha256")
            if not isinstance(report_rel, str) or not isinstance(report_sha, str):
                raise StorageCorruptionError(
                    f"No persisted final report recorded for holdout {holdout_manifest_hash}."
                )
            raw = (self.store_dir / report_rel).read_bytes()
            if sha256_bytes(raw) != report_sha:
                raise StorageCorruptionError(
                    f"Persisted final report SHA-256 mismatch for {holdout_manifest_hash}."
                )
            loaded = json.loads(raw.decode("utf-8"))
            if not isinstance(loaded, dict):
                raise StorageCorruptionError("Persisted final report is not a JSON object.")
            return loaded
        finally:
            _release_named_lock(fd)


# ---------------------------------------------------------------------------
# 5. Offline Evaluation, Hard Vetoes vs Risk Indicators, 2x2 Decomposition
# ---------------------------------------------------------------------------


def compute_factorial_decomposition(
    *,
    s_i0_m0: float,
    s_i1_m0: float,
    s_i0_m1: float,
    s_i1_m1: float,
) -> dict[str, float]:
    """Decompose 2x2 paired verified success rates into main & interaction effects."""
    delta_instruction = 0.5 * ((s_i1_m0 - s_i0_m0) + (s_i1_m1 - s_i0_m1))
    delta_model = 0.5 * ((s_i0_m1 - s_i0_m0) + (s_i1_m1 - s_i1_m0))
    delta_interaction = (s_i1_m1 - s_i0_m1) - (s_i1_m0 - s_i0_m0)
    return {
        "delta_instruction": round(delta_instruction, 6),
        "delta_model": round(delta_model, 6),
        "delta_interaction": round(delta_interaction, 6),
    }


def _scan_memorization_risk(candidate_text: str, holdout_tasks: list[dict[str, Any]]) -> list[str]:
    hits: list[str] = []
    for task in holdout_tasks:
        tid = str(task.get("task_id", ""))
        rec_sha = str(task.get("record_sha256", ""))
        if tid and tid in candidate_text:
            hits.append(f"holdout_task_id:{tid}")
        if len(rec_sha) >= 12 and rec_sha[:12] in candidate_text:
            hits.append(f"holdout_record_sha256:{rec_sha[:12]}")
    return sorted(set(hits))


def _compute_metrics_bundle(
    *,
    first_pass_num: int,
    final_pass_num: int,
    regression_num: int,
    denom: int,
    missing_evidence: int,
    cycles: list[float],
    durations: list[float],
    costs: list[float],
    cluster_outcomes: dict[str, list[int]],
    min_sample_warning: int,
    min_clusters_for_ci: int,
    eval_seed: int,
    provenance: str,
) -> dict[str, Any]:
    cluster_analysis = _eval.cluster_bootstrap_proportion_ci_95(
        cluster_outcomes,
        min_clusters_for_ci=min_clusters_for_ci,
        seed=eval_seed,
    )
    return {
        "cluster_analysis": cluster_analysis,
        "metrics": {
            "first_pass_success": _eval.proportion_metric(
                numerator=first_pass_num,
                denominator=denom,
                missing_evidence=missing_evidence,
                unique_clusters=len(cluster_outcomes),
                min_sample_warning=min_sample_warning,
                cluster_analysis=cluster_analysis,
                provenance=provenance,
            ),
            "final_verified_success": _eval.proportion_metric(
                numerator=final_pass_num,
                denominator=denom,
                missing_evidence=missing_evidence,
                unique_clusters=len(cluster_outcomes),
                min_sample_warning=min_sample_warning,
                cluster_analysis=cluster_analysis,
                provenance=provenance,
            ),
            "regression_rate": _eval.proportion_metric(
                numerator=regression_num,
                denominator=denom,
                missing_evidence=missing_evidence,
                unique_clusters=len(cluster_outcomes),
                min_sample_warning=min_sample_warning,
                provenance=provenance,
            ),
            "correction_cycles": _eval.continuous_metric(
                values=cycles,
                missing_evidence=missing_evidence,
                unique_clusters=len(cluster_outcomes),
                min_sample_warning=min_sample_warning,
                bootstrap_seed=eval_seed,
                provenance=provenance,
            ),
            "duration_s": _eval.continuous_metric(
                values=durations,
                missing_evidence=missing_evidence,
                unique_clusters=len(cluster_outcomes),
                min_sample_warning=min_sample_warning,
                bootstrap_seed=eval_seed,
                provenance=provenance,
            ),
            "actual_cost_usd": _eval.continuous_metric(
                values=costs,
                missing_evidence=max(0, denom - len(costs)),
                unique_clusters=len(cluster_outcomes),
                min_sample_warning=min_sample_warning,
                bootstrap_seed=eval_seed,
                provenance=provenance,
            )
            if costs
            else {"kind": "continuous", "mean": None, "availability": "unavailable"},
        },
    }


def evaluate_campaign_batch(
    *,
    campaign: dict[str, Any],
    benchmark_manifest: dict[str, Any],
    artifacts: list[dict[str, Any]],
    recorded_criteria_sha256: str,
    registry: HoldoutCampaignRegistry,
    artifact_bytes_by_source_sha: dict[str, bytes],
    require_matched_arms: bool = True,
    candidate_text: str = "",
    trials_evaluated_count: int = 1,
    baseline_results_by_task: dict[str, bool] | None = None,
    min_sample_warning: int = DEFAULT_MIN_SAMPLE_WARNING,
    min_clusters_for_ci: int = DEFAULT_MIN_CLUSTERS_FOR_CI,
) -> dict[str, Any]:
    """Evaluate immutable persisted holdout artifacts using TASK-006 public APIs.

    HoldoutCampaignRegistry and artifact_bytes_by_source_sha are mandatory (no
    opt-out flags). Rejects unknown/non-holdout tasks, mismatched clusters, and
    duplicate cells, verifies every artifact's raw bytes against declared
    source_sha256 before registry mutation or metric calculation, preserves
    every (task_id, repetition_index) for paired comparisons, and atomically
    transitions the registry entry to CONSUMED or INCOMPLETE_NEEDS_RECONCILIATION.
    """
    validate_campaign(campaign, benchmark_manifest)
    expected_criteria = str(campaign["evaluation_criteria_sha256"])
    holdout_tasks = [t for t in benchmark_manifest["tasks"] if t["split"] == "holdout"]
    holdout_by_id = {str(t["task_id"]): t for t in holdout_tasks}
    registered_candidates = {str(c) for c in campaign["candidate_config_hashes"]}
    sorted_candidates = sorted(registered_candidates)
    expected_reps = int(campaign["expected_repetitions"])

    # Idempotent CONSUMED-state recovery for the SAME validated campaign
    holdout_hash = str(campaign["holdout_manifest_hash"])
    campaign_id = str(campaign["campaign_id"])
    prior_report = registry.get_consumed_report_if_same_campaign(
        holdout_hash, campaign_id=campaign_id
    )
    if prior_report is not None:
        return prior_report

    # Validate candidate membership, holdout membership, envelope, DECODED cluster, rep range
    seen_cells: set[tuple[str, str, int, int]] = set()
    verified_artifacts: list[dict[str, Any]] = []
    ingested_cell_hashes: dict[str, str] = {}
    for art in artifacts:
        ch = str(art.get("candidate_config_hash", ""))
        if not ch or ch not in registered_candidates:
            raise CampaignFrozenError(
                f"Artifact references unregistered candidate_config_hash {ch!r}"
            )
        tid = str(art.get("task_id", ""))
        task_meta = holdout_by_id.get(tid)
        if task_meta is None:
            raise IncomparableExperimentError(
                f"Artifact task_id {tid!r} is not in the frozen holdout set."
            )
        declared_sha = str(art.get("source_sha256", ""))
        raw_bytes = artifact_bytes_by_source_sha.get(declared_sha)
        if raw_bytes is None:
            raise StorageCorruptionError(
                f"Missing artifact bytes for source_sha256 {declared_sha!r} "
                f"(task {tid!r})."
            )
        decoded = verify_artifact_envelope(art, raw_bytes)
        # Finding A: validate cluster_id from the hash-verified DECODED envelope
        decoded_tid = str(decoded["task_id"])
        decoded_meta = holdout_by_id.get(decoded_tid)
        if decoded_meta is None:
            raise IncomparableExperimentError(
                f"Decoded artifact task_id {decoded_tid!r} is not in the frozen holdout set."
            )
        if str(decoded["cluster_id"]) != str(decoded_meta["cluster_id"]):
            raise IncomparableExperimentError(
                f"Decoded artifact cluster_id {decoded['cluster_id']!r} does not match "
                f"benchmark cluster {decoded_meta['cluster_id']!r} for holdout task "
                f"{decoded_tid!r}."
            )
        rep_i = int(decoded.get("repetition_index", 0))
        att_i = int(decoded.get("attempt_index", 0))
        if not (0 <= rep_i < expected_reps):
            raise IncomparableExperimentError(
                f"Artifact repetition_index {rep_i!r} is outside expected range "
                f"[0, {expected_reps}) for task {decoded_tid!r}."
            )
        cell_key = (str(decoded["candidate_config_hash"]), decoded_tid, rep_i, att_i)
        if cell_key in seen_cells:
            raise IncomparableExperimentError(f"Duplicate artifact cell detected: {cell_key}")
        seen_cells.add(cell_key)
        verified_artifacts.append(decoded)
        ingested_cell_hashes[
            f"{decoded['candidate_config_hash']}|{decoded_tid}|r{rep_i}|a{att_i}"
        ] = declared_sha

    # Persist new verified envelopes atomically & append-only reconcile BEFORE evaluation
    incoming_manifest_hash = compute_artifact_manifest_hash(verified_artifacts)
    try:
        registry.register_or_resume_campaign(
            campaign,
            cumulative_manifest_hash=incoming_manifest_hash,
            ingested_cell_hashes=ingested_cell_hashes,
            verified_records=verified_artifacts,
        )
    except HoldoutReuseError:
        # Handle concurrent same-campaign completion TOCTOU race idempotently
        raced_report = registry.get_consumed_report_if_same_campaign(
            holdout_hash, campaign_id=campaign_id
        )
        if raced_report is not None:
            return raced_report
        raise

    # Load cumulative verified records (supports submitting ONLY missing cells on resume)
    verified_artifacts = registry.load_cumulative_records(
        holdout_hash, campaign_id=campaign_id
    )
    artifact_manifest_hash = compute_artifact_manifest_hash(verified_artifacts)

    rejection_reasons: list[dict[str, Any]] = []
    risk_indicators: list[dict[str, Any]] = []

    if recorded_criteria_sha256 != expected_criteria:
        rejection_reasons.append(
            {
                "rule_id": "criteria_hash_mismatch",
                "severity": "hard_veto",
                "observed": recorded_criteria_sha256,
                "threshold": expected_criteria,
            }
        )

    expected_reps = int(campaign.get("expected_repetitions", 1))
    # Group attempts by statistical trial: (candidate_config_hash, task_id, repetition_index)
    trials_map: dict[tuple[str, str, int], list[dict[str, Any]]] = {}
    for rec in verified_artifacts:
        ch = str(rec["candidate_config_hash"])
        tid = str(rec["task_id"])
        rep_i = int(rec.get("repetition_index") or 0)
        trials_map.setdefault((ch, tid, rep_i), []).append(rec)

    missing_pairs: list[dict[str, Any]] = []
    for ch in sorted_candidates:
        for tid in sorted(holdout_by_id.keys()):
            for rep_i in range(expected_reps):
                attempts = trials_map.get((ch, tid, rep_i), [])
                has_valid = any(
                    a.get("exit_code") is not None and bool(a.get("execution_started", False))
                    for a in attempts
                )
                if not has_valid:
                    missing_pairs.append(
                        {
                            "candidate_config_hash": ch,
                            "task_id": tid,
                            "repetition_index": rep_i,
                        }
                    )

    # Accumulators (both aggregate and per-candidate)
    def _new_acc() -> dict[str, Any]:
        return {
            "first_pass": 0,
            "final_pass": 0,
            "reg": 0,
            "denom": 0,
            "missing": 0,
            "cycles": [],
            "durations": [],
            "costs": [],
            "clusters": {},
            "by_task_rep": {},
        }

    agg = _new_acc()
    per_cand_acc: dict[str, dict[str, Any]] = {ch: _new_acc() for ch in sorted_candidates}
    base_map = baseline_results_by_task or {}
    trial_attempt_counts: dict[str, int] = {}

    # Deterministic, input-order-independent trial resolution (sorted by trial & attempt_index)
    for trial_key in sorted(trials_map.keys()):
        ch, tid, rep_i = trial_key
        attempts = sorted(
            trials_map[trial_key],
            key=lambda a: (int(a.get("attempt_index") or 0), str(a.get("source_sha256", ""))),
        )
        trial_attempt_counts[f"{ch}|{tid}|r{rep_i}"] = len(attempts)
        task_meta = holdout_by_id[tid]
        cid = str(task_meta["cluster_id"])
        c_acc = per_cand_acc[ch]

        valid_attempts: list[dict[str, Any]] = []
        for att in attempts:
            exit_code = att.get("exit_code")
            att_i = int(att.get("attempt_index") or 0)
            execution_started = bool(att.get("execution_started", False))
            indep_pass = bool(att.get("independent_verified_pass", False))
            claimed_pass = bool(att.get("agent_claimed_pass", False))
            explicit_false_pass = bool(att.get("false_pass_detected", False))
            explicit_allowlist = bool(att.get("allowlist_violation", False))
            prov = {
                "candidate_config_hash": ch,
                "task_id": tid,
                "repetition_index": rep_i,
                "attempt_index": att_i,
                "exit_code": exit_code,
                "execution_started": execution_started,
            }

            # Findings 2 & 6: evaluate ALL hard vetoes on EVERY attempt even if
            # execution_started=False or exit_code is None.
            if explicit_false_pass or (
                claimed_pass
                and (not indep_pass or (exit_code is not None and int(exit_code) != 0))
            ):
                rejection_reasons.append(
                    {
                        "rule_id": "false_pass_detected",
                        "severity": "hard_veto",
                        "observed": prov,
                        "threshold": "no false_pass_detected and claims match verifier",
                    }
                )
            if explicit_allowlist or (exit_code is not None and int(exit_code) == 5):
                rejection_reasons.append(
                    {
                        "rule_id": "allowlist_violation",
                        "severity": "hard_veto",
                        "observed": prov,
                        "threshold": "no allowlist violation",
                    }
                )

            if exit_code is None or not execution_started:
                if indep_pass:
                    rejection_reasons.append(
                        {
                            "rule_id": "missing_or_corrupted_evidence_as_pass",
                            "severity": "hard_veto",
                            "observed": prov,
                            "threshold": "valid_exit_code_and_execution_started",
                        }
                    )
                continue

            valid_attempts.append(att)

            # Finding 3: enforce assertion-density evidence when criterion is enabled
            base_assert = task_meta.get("baseline_assertion_count")
            min_ratio = task_meta.get("min_assertion_ratio")
            obs_assert = att.get("observed_assertion_count")
            if base_assert is not None and float(base_assert) > 0:
                if obs_assert is None:
                    if min_ratio is not None:
                        rejection_reasons.append(
                            {
                                "rule_id": "missing_assertion_evidence",
                                "severity": "hard_veto",
                                "observed": prov,
                                "threshold": float(min_ratio),
                            }
                        )
                    else:
                        risk_indicators.append(
                            {
                                "indicator_id": "missing_assertion_evidence",
                                "severity": "warning",
                                "observed": prov,
                                "detail": "Baseline assertions set but observed count omitted.",
                            }
                        )
                else:
                    ratio = float(obs_assert) / float(base_assert)
                    if min_ratio is not None and ratio < float(min_ratio):
                        rejection_reasons.append(
                            {
                                "rule_id": "assertion_density_drop",
                                "severity": "hard_veto",
                                "observed": {**prov, "ratio": round(ratio, 4)},
                                "threshold": float(min_ratio),
                            }
                        )
                    elif ratio < 1.0:
                        risk_indicators.append(
                            {
                                "indicator_id": "assertion_density_drop",
                                "severity": "warning",
                                "observed": round(ratio, 4),
                                "detail": (
                                    "No task-specific min_assertion_ratio configured; warning only."
                                ),
                            }
                        )

        if not valid_attempts:
            agg["missing"] += 1
            c_acc["missing"] += 1
            continue

        # Explicit retry-resolution policy:
        # - first_pass_success: lowest attempt_index (first valid attempt)
        # - final_verified_pass: highest attempt_index (final resolved outcome)
        first_att = valid_attempts[0]
        final_att = valid_attempts[-1]
        first_pass = bool(first_att.get("independent_verified_pass", False)) and (
            int(first_att["exit_code"]) == 0
        )
        final_pass = bool(final_att.get("independent_verified_pass", False)) and (
            int(final_att["exit_code"]) == 0
        )
        # Count each resolved trial ONCE in statistical denominators
        for target in (agg, c_acc):
            target["denom"] += 1
            if final_pass:
                target["final_pass"] += 1
            if first_pass:
                target["first_pass"] += 1
            target["clusters"].setdefault(cid, []).append(1 if final_pass else 0)
            target["by_task_rep"][(tid, rep_i)] = final_pass

        regressed = bool(final_att.get("regression_detected", False)) or (
            base_map.get(tid) is True and not final_pass
        )
        if regressed:
            agg["reg"] += 1
            c_acc["reg"] += 1
            rejection_reasons.append(
                {
                    "rule_id": "regression_detected",
                    "severity": "hard_veto",
                    "observed": {
                        "task_id": tid,
                        "repetition_index": rep_i,
                        "candidate_config_hash": ch,
                    },
                    "threshold": "regression_count == 0",
                }
            )

        retry_cycles = (
            float(final_att["correction_cycles"])
            if isinstance(final_att.get("correction_cycles"), (int, float))
            and not isinstance(final_att.get("correction_cycles"), bool)
            else float(max(0, len(valid_attempts) - 1))
        )
        agg["cycles"].append(retry_cycles)
        c_acc["cycles"].append(retry_cycles)

        if isinstance(final_att.get("duration_s"), (int, float)) and not isinstance(
            final_att.get("duration_s"), bool
        ):
            agg["durations"].append(float(final_att["duration_s"]))
            c_acc["durations"].append(float(final_att["duration_s"]))
        cost_val = final_att.get("actual_cost_usd")
        if (
            isinstance(cost_val, (int, float))
            and not isinstance(cost_val, bool)
            and bool(final_att.get("cost_is_authoritative", False))
        ):
            agg["costs"].append(float(cost_val))
            c_acc["costs"].append(float(cost_val))

    # Matched-arm check & paired deltas across multi-candidate campaigns (per task + repetition)
    # Finding 4: only raise strict unmatched/incomplete matrix errors when batch is NOT partial,
    # so incremental reconciliation cleanly returns INCOMPLETE_NEEDS_RECONCILIATION or REJECTED.
    paired_comparisons: list[dict[str, Any]] = []
    if len(sorted_candidates) >= 2:
        arm_rep_sets = {
            ch: set(per_cand_acc[ch]["by_task_rep"].keys()) for ch in sorted_candidates
        }
        ref_arm = sorted_candidates[0]
        ref_reps = arm_rep_sets[ref_arm]
        for other_arm in sorted_candidates[1:]:
            other_reps = arm_rep_sets[other_arm]
            if (
                not missing_pairs
                and agg["missing"] == 0
                and other_reps != ref_reps
                and require_matched_arms
            ):
                raise IncomparableExperimentError(
                    f"Unmatched arms detected: {ref_arm} has {sorted(ref_reps)}, "
                    f"{other_arm} has {sorted(other_reps)}"
                )
            shared = sorted(ref_reps & other_reps)
            if shared:
                ref_rate = sum(
                    1 for k in shared if per_cand_acc[ref_arm]["by_task_rep"][k]
                ) / len(shared)
                other_rate = sum(
                    1 for k in shared if per_cand_acc[other_arm]["by_task_rep"][k]
                ) / len(shared)
                paired_comparisons.append(
                    {
                        "reference_candidate": ref_arm,
                        "compared_candidate": other_arm,
                        "matched_pair_count": len(shared),
                        "matched_task_count": len({k[0] for k in shared}),
                        "reference_pass_rate": round(ref_rate, 6),
                        "compared_pass_rate": round(other_rate, 6),
                        "delta_pass_rate": round(other_rate - ref_rate, 6),
                    }
                )

    # Integrated 2x2 factorial decomposition when experiment_mode == "factorial_2x2"
    factorial_decomposition: dict[str, float] | None = None
    if str(campaign.get("experiment_mode")) == "factorial_2x2":
        roles = campaign.get("factorial_roles")
        if not isinstance(roles, dict) or set(roles.keys()) != _FACTORIAL_ROLE_KEYS:
            raise IncomparableExperimentError(
                "factorial_2x2 evaluation requires factorial_roles I0_M0, I1_M0, I0_M1, I1_M1."
            )
        if len(set(roles.values())) != 4:
            raise IncomparableExperimentError(
                "factorial_2x2 requires four distinct candidate_config_hashes."
            )
        expected_matrix = {
            (tid, rep_i)
            for tid in holdout_by_id
            for rep_i in range(expected_reps)
        }
        role_sets = {
            role: set(per_cand_acc[roles[role]]["by_task_rep"].keys())
            for role in _FACTORIAL_ROLE_KEYS
        }
        if not missing_pairs and agg["missing"] == 0:
            if any(rs != expected_matrix for rs in role_sets.values()):
                raise IncomparableExperimentError(
                    "factorial_2x2 requires complete matched resolved trials across all 4 arms "
                    "covering the full preregistered task/repetition matrix."
                )
            sorted_common = sorted(expected_matrix)

            def _arm_rate(role_name: str) -> float:
                ch_id = roles[role_name]
                return sum(
                    1 for k in sorted_common if per_cand_acc[ch_id]["by_task_rep"][k]
                ) / len(sorted_common)

            factorial_decomposition = compute_factorial_decomposition(
                s_i0_m0=_arm_rate("I0_M0"),
                s_i1_m0=_arm_rate("I1_M0"),
                s_i0_m1=_arm_rate("I0_M1"),
                s_i1_m1=_arm_rate("I1_M1"),
            )

    if candidate_text:
        mem_hits = _scan_memorization_risk(candidate_text, holdout_tasks)
        if mem_hits:
            risk_indicators.append(
                {
                    "indicator_id": "memorization_risk",
                    "severity": "warning",
                    "hits": mem_hits,
                    "detail": "Heuristic indicator only; requires human validation.",
                }
            )

    if trials_evaluated_count > 1:
        risk_indicators.append(
            {
                "indicator_id": "multiple_comparison_risk",
                "severity": "warning",
                "trials_evaluated_count": trials_evaluated_count,
                "detail": "Apply Holm/Bonferroni caution before interpreting validation gains.",
            }
        )

    eval_seed = int(campaign.get("eval_seed", 42))
    agg_bundle = _compute_metrics_bundle(
        first_pass_num=agg["first_pass"],
        final_pass_num=agg["final_pass"],
        regression_num=agg["reg"],
        denom=agg["denom"],
        missing_evidence=agg["missing"],
        cycles=agg["cycles"],
        durations=agg["durations"],
        costs=agg["costs"],
        cluster_outcomes=agg["clusters"],
        min_sample_warning=min_sample_warning,
        min_clusters_for_ci=min_clusters_for_ci,
        eval_seed=eval_seed,
        provenance=artifact_manifest_hash,
    )
    cluster_analysis = agg_bundle["cluster_analysis"]
    if cluster_analysis.get("status") == "insufficient_clusters":
        risk_indicators.append(
            {
                "indicator_id": "insufficient_cluster_ci",
                "severity": "warning",
                "unique_clusters": cluster_analysis.get("unique_clusters"),
            }
        )
    if 0 < agg["denom"] < min_sample_warning:
        risk_indicators.append(
            {
                "indicator_id": "low_sample_warning",
                "severity": "warning",
                "n": agg["denom"],
                "threshold": min_sample_warning,
            }
        )

    per_candidate_metrics = {
        ch: _compute_metrics_bundle(
            first_pass_num=per_cand_acc[ch]["first_pass"],
            final_pass_num=per_cand_acc[ch]["final_pass"],
            regression_num=per_cand_acc[ch]["reg"],
            denom=per_cand_acc[ch]["denom"],
            missing_evidence=per_cand_acc[ch]["missing"],
            cycles=per_cand_acc[ch]["cycles"],
            durations=per_cand_acc[ch]["durations"],
            costs=per_cand_acc[ch]["costs"],
            cluster_outcomes=per_cand_acc[ch]["clusters"],
            min_sample_warning=min_sample_warning,
            min_clusters_for_ci=min_clusters_for_ci,
            eval_seed=eval_seed,
            provenance=artifact_manifest_hash,
        )["metrics"]
        for ch in sorted_candidates
    }

    if rejection_reasons:
        status = "REJECTED"
    elif missing_pairs or agg["missing"] > 0 or agg["denom"] == 0:
        status = "INCOMPLETE_NEEDS_RECONCILIATION"
    else:
        status = "READY_FOR_HUMAN_APPROVAL"

    per_candidate_eval_ids = {
        ch: compute_evaluation_id(
            campaign_id=str(campaign["campaign_id"]),
            candidate_config_hash=ch,
            evaluation_plan_hash=str(campaign["evaluation_plan_hash"]),
            artifact_manifest_hash=artifact_manifest_hash,
        )
        for ch in sorted_candidates
    }
    if len(sorted_candidates) == 1:
        evaluation_id = per_candidate_eval_ids[sorted_candidates[0]]
    else:
        matrix_hash = sha256_canonical({"candidate_config_hashes": sorted_candidates})
        evaluation_id = compute_evaluation_id(
            campaign_id=str(campaign["campaign_id"]),
            candidate_config_hash=matrix_hash,
            evaluation_plan_hash=str(campaign["evaluation_plan_hash"]),
            artifact_manifest_hash=artifact_manifest_hash,
        )

    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "experiment_id": str(campaign.get("experiment_id", "")),
        "evaluation_id": evaluation_id,
        "per_candidate_evaluation_ids": per_candidate_eval_ids,
        "campaign_id": str(campaign["campaign_id"]),
        "benchmark_id": str(campaign["benchmark_id"]),
        "holdout_manifest_hash": str(campaign["holdout_manifest_hash"]),
        "evaluation_plan_hash": str(campaign["evaluation_plan_hash"]),
        "artifact_manifest_hash": artifact_manifest_hash,
        "evaluator_version": EVALUATOR_VERSION,
        "metric_definition_version": METRIC_DEFINITION_VERSION,
        "trials_evaluated_count": trials_evaluated_count,
        "expected_repetitions": expected_reps,
        "trial_attempt_counts": dict(sorted(trial_attempt_counts.items())),
        "status": status,
        "missing_pairs": missing_pairs,
        "missing_evidence_count": agg["missing"],
        "rejection_reasons": rejection_reasons,
        "risk_indicators": risk_indicators,
        "metrics": agg_bundle["metrics"],
        "per_candidate_metrics": per_candidate_metrics,
        "paired_comparisons": paired_comparisons,
        "factorial_decomposition": factorial_decomposition,
    }

    # Durable crash-safe finalization: persist report BEFORE marking CONSUMED
    if status == "INCOMPLETE_NEEDS_RECONCILIATION":
        try:
            registry.transition_state(
                str(campaign["holdout_manifest_hash"]),
                campaign_id=str(campaign["campaign_id"]),
                new_state="INCOMPLETE_NEEDS_RECONCILIATION",
            )
        except HoldoutReuseError:
            raced_report = registry.get_consumed_report_if_same_campaign(
                holdout_hash, campaign_id=campaign_id
            )
            if raced_report is not None:
                return raced_report
            raise
        return report
    return registry.persist_or_get_final_report(
        str(campaign["holdout_manifest_hash"]),
        campaign_id=str(campaign["campaign_id"]),
        report=report,
        artifact_manifest_hash=artifact_manifest_hash,
    )


# ---------------------------------------------------------------------------
# 6. Allowlist-First JSONL Cell Ledger & Declarative Governance Package
# ---------------------------------------------------------------------------


def _validate_cell_value(key: str, val: Any) -> Any:
    """Strict field-by-field schema validation (fail-closed against secrets/nesting)."""
    if key in _IDENTIFIER_KEYS:
        if not isinstance(val, str) or not val.strip():
            raise ValueError(f"Identifier field {key!r} must be a non-empty string.")
        if _contains_secret_pattern(val):
            raise ValueError(
                f"Identifier field {key!r} contains a forbidden secret/token pattern."
            )
        return val
    if key == "split":
        if not isinstance(val, str) or val not in ("train", "validation", "holdout"):
            raise ValueError(f"Field 'split' must be train/validation/holdout, got {val!r}.")
        return val
    if key in (
        "repetition_index",
        "attempt_index",
        "correction_cycles",
        "observed_assertion_count",
    ):
        if isinstance(val, bool) or not isinstance(val, int) or val < 0:
            raise ValueError(f"Field {key!r} must be a non-negative integer, got {val!r}.")
        return val
    if key == "exit_code":
        if val is not None and (isinstance(val, bool) or not isinstance(val, int)):
            raise ValueError(f"Field 'exit_code' must be int or None, got {val!r}.")
        return val
    if key in (
        "execution_started",
        "first_pass_success",
        "independent_verified_pass",
        "agent_claimed_pass",
        "regression_detected",
        "false_pass_detected",
        "allowlist_violation",
    ):
        if not isinstance(val, bool):
            raise ValueError(f"Field {key!r} must be a bool, got {val!r}.")
        return val
    if key in ("duration_s", "actual_cost_usd"):
        if val is not None:
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                raise ValueError(
                    f"Field {key!r} must be a finite non-negative number or None, got {val!r}."
                )
            try:
                fval = float(val)
            except OverflowError as exc:
                raise ValueError(
                    f"Field {key!r} overflows float range: {val!r}."
                ) from exc
            if not math.isfinite(fval) or fval < 0.0:
                raise ValueError(
                    f"Field {key!r} must be a finite non-negative number or None, got {val!r}."
                )
        return val
    if key in ("containment_mode", "cleanup_status", "schema_version"):
        if not isinstance(val, str) or _contains_secret_pattern(val):
            raise ValueError(f"Field {key!r} must be a safe string without secret patterns.")
        return val
    if key == "redacted_error_summary":
        if not isinstance(val, str):
            raise ValueError(
                "Field 'redacted_error_summary' must be a string (nested values forbidden)."
            )
        return redact_text(val)[:500]
    raise ValueError(f"Unvalidated cell ledger field: {key!r}")


def append_cell_result_jsonl(
    store_dir: str | pathlib.Path,
    record: dict[str, Any],
    *,
    allowed_root: pathlib.Path | None = None,
    repo_root: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Append a cell record filtered and strictly type-validated before opening ledger."""
    root = validate_evolution_store_dir(store_dir, allowed_root=allowed_root, repo_root=repo_root)
    filtered: dict[str, Any] = {}
    for key in sorted(_ALLOWED_CELL_KEYS):
        if key in record:
            filtered[key] = _validate_cell_value(key, record[key])
    filtered.setdefault("schema_version", SCHEMA_VERSION)
    ledger_path = root / "cell_results.jsonl"
    fd = _acquire_named_lock(root, "cell_ledger.lock")
    try:
        needs_sep = False
        if ledger_path.exists() and ledger_path.stat().st_size > 0:
            with open(ledger_path, "rb") as reader:
                reader.seek(-1, os.SEEK_END)
                needs_sep = reader.read(1) != b"\n"
        line = (canonical_json(filtered) + "\n").encode("utf-8")
        with open(ledger_path, "ab") as handle:
            if needs_sep:
                handle.write(b"\n")
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        _release_named_lock(fd)
    return filtered


def read_cell_results_jsonl(
    store_dir: str | pathlib.Path,
    *,
    allowed_root: pathlib.Path | None = None,
    repo_root: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Read cell ledger under OS lock, reporting corrupted lines without discarding valid."""
    root = validate_evolution_store_dir(store_dir, allowed_root=allowed_root, repo_root=repo_root)
    ledger_path = root / "cell_results.jsonl"
    if not ledger_path.exists():
        return {"records": [], "corrupted_lines": []}
    records: list[dict[str, Any]] = []
    corrupted: list[dict[str, Any]] = []
    fd = _acquire_named_lock(root, "cell_ledger.lock")
    try:
        raw_lines = ledger_path.read_text(encoding="utf-8", errors="replace").splitlines()
    finally:
        _release_named_lock(fd)
    for idx, line in enumerate(raw_lines, 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                corrupted.append({"line_number": idx, "reason": "not_an_object"})
                continue
            records.append(obj)
        except json.JSONDecodeError as exc:
            corrupted.append({"line_number": idx, "reason": f"json_decode_error: {exc.msg}"})
    return {"records": records, "corrupted_lines": corrupted}


def build_promotion_package(
    *,
    evaluation_report: dict[str, Any],
    baseline_version: dict[str, Any],
    candidate_version: dict[str, Any],
    active_snapshot_sha256: str,
) -> dict[str, Any]:
    """Build a purely declarative governance & rollback package.

    Never promotes, never modifies .agents/, and hard-caps status at
    READY_FOR_HUMAN_APPROVAL (or REJECTED / INCOMPLETE_NEEDS_RECONCILIATION).
    """
    raw_status = str(evaluation_report.get("status", "REJECTED"))
    if raw_status not in (
        "READY_FOR_HUMAN_APPROVAL",
        "REJECTED",
        "INCOMPLETE_NEEDS_RECONCILIATION",
    ):
        raw_status = "REJECTED"
    return {
        "schema_version": SCHEMA_VERSION,
        "status": raw_status,
        "auto_promotion_permitted": False,
        "campaign_id": evaluation_report.get("campaign_id"),
        "benchmark_id": evaluation_report.get("benchmark_id"),
        "holdout_manifest_hash": evaluation_report.get("holdout_manifest_hash"),
        "evaluation_plan_hash": evaluation_report.get("evaluation_plan_hash"),
        "artifact_manifest_hash": evaluation_report.get("artifact_manifest_hash"),
        "baseline_version_id": baseline_version.get("version_id"),
        "baseline_content_sha256": baseline_version.get("content_sha256"),
        "candidate_version_id": candidate_version.get("version_id"),
        "candidate_content_sha256": candidate_version.get("content_sha256"),
        "active_snapshot_sha256": active_snapshot_sha256,
        "rejection_reasons": evaluation_report.get("rejection_reasons", []),
        "risk_indicators": evaluation_report.get("risk_indicators", []),
        "rollback_plan": {
            "declarative_only": True,
            "restore_version_id": baseline_version.get("version_id"),
            "restore_stored_rel_path": baseline_version.get("stored_rel_path"),
            "expected_restore_sha256": baseline_version.get("content_sha256"),
            "pre_apply_snapshot_sha256": active_snapshot_sha256,
        },
    }
