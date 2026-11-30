"""Regression tests for GitHub Action manifest consistency and packaging."""

from __future__ import annotations

import pathlib


def test_action_manifests_are_synchronized() -> None:
    root = pathlib.Path(__file__).resolve().parent.parent.parent
    root_action = (root / "action.yml").read_text(encoding="utf-8")
    comp_path = root / ".github" / "actions" / "patchproof-action" / "action.yml"
    composite_action = comp_path.read_text(encoding="utf-8")

    # Both action files must remain 100% synchronized
    msg = "Root action.yml and patchproof-action/action.yml must have identical content"
    assert root_action == composite_action, msg


def test_action_manifests_install_from_action_directory() -> None:
    root = pathlib.Path(__file__).resolve().parent.parent.parent
    action_content = (root / "action.yml").read_text(encoding="utf-8")

    # Verify action resolves its own action_path directory rather than consumer workspace
    assert "github.action_path" in action_content
    assert "pip install \"$PKG_DIR\"" in action_content
    assert "INPUT_IN_TOTO: ${{ inputs.in_toto }}" in action_content
