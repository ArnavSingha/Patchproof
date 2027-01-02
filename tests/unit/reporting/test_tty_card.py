"""Unit tests for the zero-dependency TTY live 4-gate pipeline card."""

from __future__ import annotations

import io
import pathlib

from patchproof.core.check_service import run_patchproof_check
from patchproof.models.sandbox import PatchVerdict
from patchproof.reporting.tty_card import (
    LiveGateCard,
    format_check_tty_summary,
    format_duration,
    should_use_tty_card,
)


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


class _FakePipe(io.StringIO):
    def isatty(self) -> bool:
        return False


def test_should_use_tty_card_respects_tty_json_no_color_and_dumb_term(monkeypatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")

    assert should_use_tty_card(_FakeTTY(), json_mode=False) is True
    assert should_use_tty_card(_FakeTTY(), json_mode=True) is False
    assert should_use_tty_card(_FakePipe(), json_mode=False) is False

    monkeypatch.setenv("NO_COLOR", "1")
    assert should_use_tty_card(_FakeTTY(), json_mode=False) is False

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "dumb")
    assert should_use_tty_card(_FakeTTY(), json_mode=False) is False


def test_format_duration_switches_units() -> None:
    assert format_duration(4.2) == "4ms"
    assert format_duration(999.0) == "999ms"
    assert format_duration(1250.0) == "1.25s"


def test_live_gate_card_renders_and_updates_in_place() -> None:
    buf = _FakeTTY()
    card = LiveGateCard(buf)
    card.render_initial()
    card.update("secrets", "pass", 3.0, "clean")
    card.update("ruff", "skip", 0.0, "disabled")
    card.update("mypy", "fail", 420.0, "1 error(s)")
    card.update("sandbox", "skip", 0.0, "blocked by static gates")

    output = buf.getvalue()
    assert "PATCHPROOF CHECK" in output
    assert "WAIT" in output
    assert "PASS" in output
    assert "SKIP" in output
    assert "FAIL" in output
    assert "420ms" in output
    assert "\033[8A" in output


def test_format_check_tty_summary_plain_and_color() -> None:
    plain = format_check_tty_summary(
        verdict=PatchVerdict.ACCEPTED,
        summary="All checks green",
        files_touched=2,
        preserved_tests=14,
        introduced_regressions=0,
        use_color=False,
    )
    assert "ACCEPTED" in plain
    assert "14 preserved, 0 regressions" in plain
    assert "\033[" not in plain

    colored = format_check_tty_summary(
        verdict=PatchVerdict.REJECTED,
        summary="Static gate failed",
        files_touched=1,
        findings=(("secrets", "a.py:1", "Potential secret"),),
        use_color=True,
    )
    assert "REJECTED" in colored
    assert "\033[31m" in colored
    assert "[SECRETS] a.py:1" in colored


def test_run_patchproof_check_emits_gate_events_for_all_four_gates(tmp_path: pathlib.Path) -> None:
    events: list[tuple[str, str]] = []
    patch = (
        "diff --git a/README.md b/README.md\n"
        "--- a/README.md\n"
        "+++ b/README.md\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
    )
    report = run_patchproof_check(
        tmp_path,
        patch,
        run_lint=False,
        run_mypy=False,
        skip_sandbox=True,
        on_gate_event=lambda gate, status, _ms, _detail: events.append((gate, status)),
    )
    assert report.verdict == PatchVerdict.ACCEPTED
    assert ("secrets", "running") in events
    assert ("secrets", "pass") in events
    assert ("ruff", "skip") in events
    assert ("mypy", "skip") in events
    assert ("sandbox", "skip") in events


def test_secret_scan_catches_added_line_starting_with_double_plus() -> None:
    from patchproof.core.check_service import scan_added_lines_for_secrets

    fake_key = "AKIA" + "IOSFODNN7EXAMPLE"
    patch = (
        "diff --git a/a.py b/a.py\n"
        "--- a/a.py\n"
        "+++ b/a.py\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        f"+++{fake_key}\n"
    )
    findings = scan_added_lines_for_secrets(patch)
    assert len(findings) == 1
    assert findings[0].gate == "secrets"


def test_filter_repo_files_blocks_path_traversal(tmp_path: pathlib.Path) -> None:
    from patchproof.core.check_service import _filter_repo_files

    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    repo = tmp_path / "repo"
    repo.mkdir()
    inside = repo / "inside.py"
    inside.write_text("y = 2\n", encoding="utf-8")

    assert _filter_repo_files(repo, ("../outside.py", "inside.py", "-e.py")) == ["inside.py"]


def test_live_gate_card_ascii_fallback_and_ansi_stripping() -> None:
    class _AsciiTTY(io.StringIO):
        encoding = "ascii"

        def isatty(self) -> bool:
            return True

    buf = _AsciiTTY()
    card = LiveGateCard(buf)
    card.render_initial()
    card.update("secrets", "fail", 5.0, "\033[31mspoof\nline\033[0m")
    out = buf.getvalue()
    assert "+--" in out
    assert "spoof line" in out
    assert "\033[31mspoof" not in out
