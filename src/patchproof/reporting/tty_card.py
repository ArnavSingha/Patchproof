"""Zero-dependency TTY live 4-gate pipeline card for `patchproof check`.

Renders live ANSI status rows when connected to an interactive terminal and
automatically degrades to plain text when piped, under `--json`, or when
`NO_COLOR` is set.
"""

from __future__ import annotations

import os
import re
import sys
import threading
from typing import TextIO

from patchproof.models.sandbox import PatchVerdict

_GATE_ORDER: tuple[tuple[str, str], ...] = (
    ("secrets", "Secrets"),
    ("ruff", "Ruff lint"),
    ("mypy", "mypy types"),
    ("sandbox", "Docker sandbox"),
)

_RESET = "\033[0m"
_BOLD = "\033[1m"
_DIM = "\033[2m"
_GREEN = "\033[32m"
_RED = "\033[31m"
_YELLOW = "\033[33m"
_CYAN = "\033[36m"
_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

_VERDICT_COLORS: dict[PatchVerdict, str] = {
    PatchVerdict.ACCEPTED: _GREEN,
    PatchVerdict.REJECTED: _RED,
    PatchVerdict.SUSPICIOUS: _YELLOW,
    PatchVerdict.INCONCLUSIVE: _YELLOW,
    PatchVerdict.INFRASTRUCTURE_FAILURE: _RED,
}


def _strip_control_sequences(text: str) -> str:
    """Remove ANSI escapes and newlines from untrusted card text."""
    return _ANSI_ESCAPE_RE.sub("", text).replace("\r", " ").replace("\n", " ")


def _supports_unicode_box(stream: TextIO) -> bool:
    """Return True if the target stream encoding supports Unicode box-drawing."""
    encoding = getattr(stream, "encoding", None) or "utf-8"
    try:
        "┌─┐│├┤└┘—".encode(encoding)
        return True
    except (LookupError, UnicodeEncodeError):
        return False


def _ensure_windows_vt_enabled() -> bool:
    """Enable VT100 processing on Windows stdout when running in a console."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        if handle in (0, -1):
            return False
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)) == 0:
            return False
        enable_vt = 0x0004
        if mode.value & enable_vt:
            return True
        return bool(kernel32.SetConsoleMode(handle, mode.value | enable_vt))
    except (AttributeError, OSError, ValueError):
        return False


def should_use_tty_card(
    stream: TextIO | None = None,
    *,
    json_mode: bool = False,
) -> bool:
    """Return True only when rendering rich ANSI output is safe."""
    if json_mode:
        return False
    if os.environ.get("NO_COLOR"):
        return False
    term = os.environ.get("TERM", "")
    if term.lower() == "dumb":
        return False
    target = sys.stdout if stream is None else stream
    isatty = getattr(target, "isatty", None)
    if not (callable(isatty) and isatty()):
        return False
    if target is sys.stdout and not _ensure_windows_vt_enabled():
        return False
    return True


def format_duration(duration_ms: float) -> str:
    """Format milliseconds concisely for gate status rows."""
    if duration_ms < 1000.0:
        return f"{duration_ms:.0f}ms"
    return f"{duration_ms / 1000.0:.2f}s"


def _status_badge(status: str) -> str:
    if status == "pass":
        return f"{_GREEN}PASS{_RESET}"
    if status == "fail":
        return f"{_RED}FAIL{_RESET}"
    if status == "warn":
        return f"{_YELLOW}WARN{_RESET}"
    if status == "skip":
        return f"{_DIM}SKIP{_RESET}"
    if status == "running":
        return f"{_CYAN}RUN {_RESET}"
    return f"{_DIM}WAIT{_RESET}"


def _verdict_badge(verdict: PatchVerdict) -> str:
    color = _VERDICT_COLORS.get(verdict, _YELLOW)
    return f"{_BOLD}{color}{verdict.value.upper()}{_RESET}"


class LiveGateCard:
    """Renders live in-place progress for PatchProof's 4 verification gates."""

    def __init__(self, stream: TextIO | None = None) -> None:
        self._stream: TextIO = sys.stdout if stream is None else stream
        self._lock = threading.Lock()
        self._unicode = _supports_unicode_box(self._stream)
        self._states: dict[str, tuple[str, float, str]] = {
            gate: ("pending", 0.0, "") for gate, _ in _GATE_ORDER
        }
        self._rendered_lines = 0

    def render_initial(self) -> None:
        """Draw the initial pending 4-gate card."""
        with self._lock:
            lines = self._build_lines()
            self._stream.write("\n".join(lines) + "\n")
            self._stream.flush()
            self._rendered_lines = len(lines)

    def update(self, gate: str, status: str, duration_ms: float = 0.0, detail: str = "") -> None:
        """Update a gate's state and redraw the card in place."""
        clean_detail = _strip_control_sequences(detail)[:48]
        with self._lock:
            self._states[gate] = (status, duration_ms, clean_detail)
            lines = self._build_lines()
            prefix = f"\033[{self._rendered_lines}A" if self._rendered_lines > 0 else ""
            cleared = "\n".join(f"\033[2K{line}" for line in lines)
            self._stream.write(f"{prefix}{cleared}\n")
            self._stream.flush()
            self._rendered_lines = len(lines)

    def _build_lines(self) -> list[str]:
        width = 68
        if self._unicode:
            tl, tr, bl, br, lsep, rsep, h, v, dash = "┌", "┐", "└", "┘", "├", "┤", "─", "│", "—"
        else:
            tl, tr, bl, br, lsep, rsep, h, v, dash = "+", "+", "+", "+", "+", "+", "-", "|", "-"
        rule = h * width
        title = f"  PATCHPROOF CHECK {dash} LIVE VERIFICATION GATES"
        lines = [
            f"{_BOLD}{tl}{rule}{tr}{_RESET}",
            f"{_BOLD}{v}{title}{' ' * (width - len(title))}{v}{_RESET}",
            f"{_BOLD}{lsep}{rule}{rsep}{_RESET}",
        ]
        total = len(_GATE_ORDER)
        for idx, (gate_id, label) in enumerate(_GATE_ORDER, start=1):
            status, duration_ms, detail = self._states.get(gate_id, ("pending", 0.0, ""))
            badge = _status_badge(status)
            timing = format_duration(duration_ms) if status in ("pass", "fail", "warn") else ""
            suffix = f"  {_DIM}{detail}{_RESET}" if detail else ""
            lines.append(f"  [{idx}/{total}] {label:<16} {badge}  {timing:>7}{suffix}")
        lines.append(f"{_BOLD}{bl}{rule}{br}{_RESET}")
        return lines


def format_check_tty_summary(
    *,
    verdict: PatchVerdict,
    summary: str,
    files_touched: int,
    findings: tuple[tuple[str, str, str], ...] = (),
    preserved_tests: int | None = None,
    introduced_regressions: int | None = None,
    use_color: bool = True,
    unicode_box: bool = True,
) -> str:
    """Render the final verdict footer card after live gates complete."""
    verdict_text = _verdict_badge(verdict) if use_color else verdict.value.upper()
    bold = _BOLD if use_color else ""
    reset = _RESET if use_color else ""
    dim = _DIM if use_color else ""
    tl, tr, bl, br, h, dash = ("┌", "┐", "└", "┘", "─", "—") if unicode_box else (
        "+",
        "+",
        "+",
        "+",
        "-",
        "-",
    )
    rule = h * 68
    lines = [
        f"{bold}{tl}{rule}{tr}{reset}",
        f"  Verdict:       {verdict_text}",
        f"  Summary:       {_strip_control_sequences(summary)}",
        f"  Files Touched: {files_touched}",
    ]
    if preserved_tests is not None and introduced_regressions is not None:
        lines.append(
            f"  Sandbox:       {preserved_tests} preserved, {introduced_regressions} regressions"
        )
    if findings:
        lines.append(f"  {dim}Findings:{reset}")
        for gate, loc, message in findings:
            clean_loc = _strip_control_sequences(loc)
            clean_msg = _strip_control_sequences(message)
            lines.append(f"    [{gate.upper()}] {clean_loc} {dash} {clean_msg}")
    lines.append(f"{bold}{bl}{rule}{br}{reset}")
    return "\n".join(lines) + "\n"
