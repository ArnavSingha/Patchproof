# Active Task Contract

- **Task ID:** `TASK-001`
- **Title:** Establish Reliable Antigravity + OpenCode Collaboration Infrastructure
- **Status:** `READY_FOR_OPENCODE`
- **Orchestrator:** Antigravity
- **Implementation Agent:** OpenCode
- **Protocol:** [docs/agent-collaboration/PROTOCOL.md](PROTOCOL.md)
- **Harness Reference:** [scripts/opencode_harness.py](../../scripts/opencode_harness.py)

---

## Objective

Establish the initial contract-first collaboration infrastructure between **Antigravity** (Engineering Orchestrator) and **OpenCode** (Implementation Agent) in PatchProof so future engineering tasks can be scoped, handed off, executed within strict file allowlists, independently verified, and escalated safely without risking pre-existing uncommitted work.

---

## Background

- Repository engineering rules live in [AGENTS.md](../../AGENTS.md) and require architecture/verification first, strict typing (`mypy --strict`), `ruff check`, `pytest -q`, explicit human approval for Git mutations, single-author-per-file discipline, and Generator-Verifier anti-tampering checks.
- [scripts/opencode_harness.py](../../scripts/opencode_harness.py) (currently untracked) already implements a contract-first runner with:
  - SHA-256 worktree snapshots via `git status --porcelain=v1 -z -uall`
  - Strict `--allow` file-allowlist enforcement (exit code `5` on violation)
  - Model fallback across `DEFAULT_MODELS` on quota/rate-limit errors (exit code `3` when exhausted)
  - Bounded retries (`--max-retries`, default `2`, clamped `0..4`) and per-attempt timeout (`--timeout`, default `240s`, clamped `30..900s`)
  - Deterministic gates: `ruff check <py_files>`, `mypy --strict <py_files>` (unless `--skip-mypy`), `pytest -q <test_targets>` (when `--test` is provided), and `git diff --check`
- **Current Git State (`HEAD` = `0ff0574`):** The repository contains substantial pre-existing uncommitted work (modified files in `docs/TEST_STRATEGY.md`, `src/patchproof/`, and `tests/unit/`; deleted legacy `docs/*.md`, `src/patchproof/cli.py`, and reorganized `tests/unit/test_*.py`; untracked `docs/audits/`, `docs/designs/`, `pytest_output.txt`, `scripts/opencode_harness.py`, `src/patchproof/cli/`, `src/patchproof/reporting/trust_store.py`, `tests/unit/benchmarks/`, `tests/unit/cli/`, `tests/unit/factory/`, `tests/unit/reporting/test_trust_store.py`). **All of this pre-existing work is protected and must remain untouched.**

---

## Scope

### In Scope
1. Author `docs/agent-collaboration/PROTOCOL.md` defining roles, lifecycle states, task contract format, explicit file ownership, handoff/feedback loops, independent verification gates, harness exit codes, failure reporting, and human approval for Git mutations.
2. Author `.agents/skills/prepare-opencode-task/SKILL.md` defining the repeatable orchestrator workflow for inspecting architecture/Git state, scoping tasks, deriving harness verification commands, and writing `ACTIVE_TASK.md`.
3. Author `docs/agent-collaboration/ACTIVE_TASK.md` (this file) capturing `TASK-001` with status `READY_FOR_OPENCODE`.
4. Author `docs/agent-collaboration/HANDOFF.md` providing the structured handoff, verification evidence, failure reporting, and orchestrator review log template initialized for `TASK-001`.

### Out of Scope
- Implementing or modifying any Python source code or test code.
- Modifying `scripts/opencode_harness.py`.
- Executing OpenCode against `TASK-001`.
- Modifying existing documentation, `AGENTS.md`, or existing skills in `.agents/skills/`.
- Staging, committing, pushing, or cleaning up pre-existing uncommitted changes.

---

## Allowed files

Only these four repository-relative files may be created or modified:

1. `docs/agent-collaboration/PROTOCOL.md`
2. `.agents/skills/prepare-opencode-task/SKILL.md`
3. `docs/agent-collaboration/ACTIVE_TASK.md`
4. `docs/agent-collaboration/HANDOFF.md`

---

## Forbidden operations

- Do **not** create, modify, move, or delete any file under:
  - `src/`
  - `tests/`
  - `scripts/`
  - Existing files under `docs/` (`docs/ARCHITECTURE.md`, `docs/TEST_STRATEGY.md`, `docs/audits/`, `docs/designs/`, etc.)
  - Existing skills under `.agents/skills/` (anything other than `.agents/skills/prepare-opencode-task/SKILL.md`)
  - `AGENTS.md`, `pyproject.toml`, or any root-level file (including `pytest_output.txt`)
- Do **not** run `git add`, `git commit`, `git push`, `git reset`, `git checkout`, `git clean`, `git stash`, or rewrite Git history.
- Do **not** weaken tests, alter assertions, or suppress verification errors.
- Do **not** execute OpenCode until explicitly instructed.

---

## Acceptance criteria

- [ ] `docs/agent-collaboration/PROTOCOL.md` exists and clearly establishes:
  - [ ] Antigravity as Engineering Orchestrator
  - [ ] OpenCode as Implementation Agent
  - [ ] Shared task contracts (all required sections)
  - [ ] Explicit file ownership and dirty-worktree protection
  - [ ] Handoff and feedback loops
  - [ ] Independent verification aligned with `scripts/opencode_harness.py`
  - [ ] Failure reporting format and harness exit codes (`0`–`5`)
  - [ ] Human approval requirement for commits, pushes, and destructive Git commands
- [ ] `.agents/skills/prepare-opencode-task/SKILL.md` exists with valid YAML frontmatter (`name`, `description`) and actionable steps referencing `AGENTS.md`, `PROTOCOL.md`, `ACTIVE_TASK.md`, `HANDOFF.md`, and `scripts/opencode_harness.py`.
- [ ] `docs/agent-collaboration/ACTIVE_TASK.md` contains Task ID, Objective, Background, Scope, Allowed files, Forbidden operations, Acceptance criteria, Verification commands, Expected deliverables, and `Status: READY_FOR_OPENCODE`.
- [ ] `docs/agent-collaboration/HANDOFF.md` exists and provides structured templates for OpenCode implementation handoff, verification evidence, failure reporting, and orchestrator review, initialized for `TASK-001`.
- [ ] Zero pre-existing modified, deleted, or untracked files are altered, reverted, or deleted.
- [ ] `git diff --check` exits with `0` (no whitespace issues or conflict markers).
- [ ] No source code was implemented and no Git staging/committing/pushing occurred.

---

## Verification commands

Inspected directly against [scripts/opencode_harness.py](../../scripts/opencode_harness.py):

1. **Harness dry-run contract validation (does not invoke OpenCode):**
   ```powershell
   python scripts/opencode_harness.py --dry-run `
     --task docs/agent-collaboration/ACTIVE_TASK.md `
     --allow docs/agent-collaboration/PROTOCOL.md .agents/skills/prepare-opencode-task/SKILL.md docs/agent-collaboration/ACTIVE_TASK.md docs/agent-collaboration/HANDOFF.md `
     --title "TASK-001: Agent Collaboration Infrastructure"
   ```
   > **Note:** Because all four allowed files are Markdown (`.md`) and no `--test` targets apply to this docs-only task, `scripts/opencode_harness.py` automatically runs only the SHA-256 allowlist guard and `git diff --check` (it skips `ruff`, `mypy --strict`, and `pytest` when no `.py` files are in `--allow` and `--test` is empty).

2. **Whitespace and conflict-marker gate:**
   ```powershell
   git diff --check
   ```

3. **File-ownership and dirty-worktree protection check:**
   ```powershell
   git status --short
   ```
   Verify only `docs/agent-collaboration/` and `.agents/skills/prepare-opencode-task/` were added, and all pre-existing entries match the pre-task snapshot.

4. **Expected four-file existence check:**
   ```powershell
   Test-Path docs/agent-collaboration/PROTOCOL.md, .agents/skills/prepare-opencode-task/SKILL.md, docs/agent-collaboration/ACTIVE_TASK.md, docs/agent-collaboration/HANDOFF.md
   ```

---

## Expected deliverables

1. `docs/agent-collaboration/PROTOCOL.md`
2. `.agents/skills/prepare-opencode-task/SKILL.md`
3. `docs/agent-collaboration/ACTIVE_TASK.md` (status `READY_FOR_OPENCODE`)
4. `docs/agent-collaboration/HANDOFF.md` (initialized for `TASK-001`)
5. Verification summary reporting exact files created, harness/diff check results, and confirmation that no pre-existing uncommitted work was touched.

---

## Notes for Execution

- OpenCode has **not** been executed for `TASK-001`.
- When ready to test or run future tasks through the harness, review `scripts/opencode_harness.py --dry-run` first and confirm `opencode` is installed and on `PATH`.
- All four files created in `TASK-001` remain uncommitted pending human review and approval.
