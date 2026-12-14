"""Regression tests for GitHub Action manifest consistency and packaging."""

from __future__ import annotations

import pathlib


def test_root_action_manifest_is_valid() -> None:
    root = pathlib.Path(__file__).resolve().parent.parent.parent
    action_path = root / "action.yml"
    assert action_path.is_file()
    content = action_path.read_text(encoding="utf-8")
    assert "\ninputs:\n" in content
    assert "\noutputs:\n" in content
    assert "\nruns:\n" in content


def test_action_manifests_install_from_action_directory() -> None:
    root = pathlib.Path(__file__).resolve().parent.parent.parent
    action_content = (root / "action.yml").read_text(encoding="utf-8")

    # Verify action resolves its own action_path directory rather than consumer workspace
    assert "github.action_path" in action_content
    assert "pip install \"$PKG_DIR\"" in action_content
    assert "INPUT_IN_TOTO: ${{ inputs.in_toto }}" in action_content
