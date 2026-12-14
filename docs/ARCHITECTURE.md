# PatchProof Architecture

PatchProof is a deterministic, hermetic code-patch verification engine for AI-assisted engineering.

## High-Level Execution Flow

```mermaid
flowchart LR
    A["CLI / GitHub Action / MCP"] --> B["Patch Normalizer (core/normalizer.py)"]
    B --> C["Anti-Cheat AST Guard (core/anti_cheat.py)"]
    C --> D["Dependency Extractor & Cache (sandbox/deps.py, setup_runner.py)"]
    D --> E["Concurrent Staging: Baseline vs Patched (sandbox/comparative.py)"]
    E --> F["Hermetic Docker Sandbox (--network none, UID 10001)"]
    F --> G["Regression Classifier & SBFL"]
    G --> H["ProofCertificate & in-toto DSSE (reporting/)"]
```

## Core Subsystems

1. **Patch Normalization (`src/patchproof/core/normalizer.py`):** Parses unified diffs and search-replace blocks into immutable `CanonicalPatch` / `FileDelta` / `PatchHunk` models.
2. **Anti-Cheat Integrity Guard (`src/patchproof/core/anti_cheat.py`):** Audits test-file deltas in-memory before sandbox execution, flagging deleted tests, suppressed tests (`@pytest.mark.skip`, `pytest.skip`), assertion-count reductions, and tautological assertions (`assert True`, `assert 1 == 1`).
3. **Hermetic Sandbox & Airgapped Dependencies (`src/patchproof/sandbox/`):**
   - `deps.py`: Extracts PEP 508 dependencies from `git HEAD` manifests (`pyproject.toml`, `requirements*.txt`, `setup.cfg`) and rejects unsafe URLs/VCS/local paths (skipping self-referential `-e .`).
   - `setup_runner.py`: Downloads Linux binary wheels (`--only-binary=:all:`) and builds cached `patchproof-runner-deps:<hash16>` images with `docker build --network none`.
   - `comparative.py`: Exports clean `HEAD` (or `HEAD~1` in `--head` mode) concurrently into ephemeral staging directories, applies the patch to the patched workspace, and runs both in `--network none` containers as unprivileged UID `10001`.
4. **Cryptographic Attestation (`src/patchproof/reporting/`):**
   - `certificate.py`: Issues and verifies `ProofCertificate` objects signed with HMAC-SHA256 or Ed25519 (`explain_certificate()` renders plain-English summaries).
   - `in_toto.py`: Generates and verifies DSSE PAE in-toto v1.0 attestation envelopes.
