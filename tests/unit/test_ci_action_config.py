"""Regression checks for decoupled action.yml and patchproof-gate.yml config."""

from __future__ import annotations

import pathlib

_REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]


def test_action_yml_decouples_allow_test_edits_from_anti_cheat() -> None:
    content = (_REPO_ROOT / "action.yml").read_text(encoding="utf-8")
    assert "allow_test_edits:" in content
    assert 'INPUT_ALLOW_TEST_EDITS: ${{ inputs.allow_test_edits }}' in content
    assert '"$INPUT_ALLOW_TEST_EDITS" = "true"' in content
    assert '"$INPUT_ANTI_CHEAT" = "false"' in content
    assert "python_hash_seed:" in content
    assert 'ARGS+=("--python-hash-seed" "$INPUT_PYTHON_HASH_SEED")' in content


def test_patchproof_gate_workflow_enforces_same_repo_label_and_concurrency() -> None:
    content = (_REPO_ROOT / ".github" / "workflows" / "patchproof-gate.yml").read_text(
        encoding="utf-8"
    )
    assert "concurrency:" in content
    assert "cancel-in-progress: ${{ github.event_name == 'pull_request' }}" in content
    assert "labeled" in content
    assert "github.event.pull_request.head.repo.full_name == github.repository" in content
    assert "contains(github.event.pull_request.labels.*.name, 'allow-test-edits')" in content
    assert 'anti_cheat: "true"' in content
    assert 'python_hash_seed: "0"' in content
