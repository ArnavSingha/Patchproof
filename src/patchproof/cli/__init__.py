"""Unified Command-Line Interface for PatchProof."""

from __future__ import annotations

import logging
import sys
from argparse import Namespace
from collections.abc import Callable, Sequence
from enum import IntEnum
from types import ModuleType

from patchproof.cli.commands_admin import (
    handle_doctor,
    handle_eval_benchmark,
    handle_explain,
    handle_init_agent,
    handle_install_hooks,
    handle_keygen,
    handle_mcp,
    handle_mutate,
    handle_setup_runner,
    handle_trust,
    handle_verify_attestation,
    handle_verify_cert,
)
from patchproof.cli.commands_check import handle_check
from patchproof.cli.commands_verify import handle_factory, handle_heal, handle_verify
from patchproof.cli_formatting import format_json_report, format_terminal_report
from patchproof.cli_parser import PatchProofArgumentParser, build_parser
from patchproof.core.git_provider import (
    get_head_diff,
    get_staged_diff,
    get_uncommitted_diff,
    install_pre_commit_hook,
)
from patchproof.core.healer import AutonomousHealer
from patchproof.mcp import MCPServer
from patchproof.models.sandbox import PatchVerdict
from patchproof.sandbox.comparative import ComparativeRunner
from patchproof.sandbox.doctor import SystemDoctor
from patchproof.sandbox.setup_runner import build_runner_image

__all__ = [
    "VERDICT_EXIT_CODES",
    "AutonomousHealer",
    "ComparativeRunner",
    "ExitCode",
    "MCPServer",
    "PatchProofArgumentParser",
    "SystemDoctor",
    "build_parser",
    "build_runner_image",
    "format_json_report",
    "format_terminal_report",
    "get_head_diff",
    "get_staged_diff",
    "get_uncommitted_diff",
    "install_pre_commit_hook",
    "main",
]

logger = logging.getLogger(__name__)


class ExitCode(IntEnum):
    """Exit codes returned by PatchProof CLI."""

    ACCEPTED = 0
    REJECTED = 1
    SUSPICIOUS = 2
    INCONCLUSIVE = 3
    INFRASTRUCTURE_FAILURE = 4
    CLI_ERROR = 5


VERDICT_EXIT_CODES: dict[PatchVerdict, int] = {
    PatchVerdict.ACCEPTED: ExitCode.ACCEPTED,
    PatchVerdict.REJECTED: ExitCode.REJECTED,
    PatchVerdict.SUSPICIOUS: ExitCode.SUSPICIOUS,
    PatchVerdict.INCONCLUSIVE: ExitCode.INCONCLUSIVE,
    PatchVerdict.INFRASTRUCTURE_FAILURE: ExitCode.INFRASTRUCTURE_FAILURE,
}

CommandHandler = Callable[[Namespace, ModuleType], int]

COMMAND_HANDLERS: dict[str, CommandHandler] = {
    "setup-runner": handle_setup_runner,
    "doctor": handle_doctor,
    "install-hooks": handle_install_hooks,
    "mcp": handle_mcp,
    "init-agent": handle_init_agent,
    "keygen": handle_keygen,
    "explain": handle_explain,
    "trust": handle_trust,
    "verify-cert": handle_verify_cert,
    "verify-attestation": handle_verify_attestation,
    "eval-benchmark": handle_eval_benchmark,
    "mutate": handle_mutate,
    "heal": handle_heal,
    "factory": handle_factory,
    "verify": handle_verify,
    "check": handle_check,
}


def main(argv: Sequence[str] | None = None) -> int:
    """Execute PatchProof CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = COMMAND_HANDLERS.get(args.command)
    if handler is None:
        sys.stderr.write(f"patchproof: unknown command: {args.command}\n")
        return int(ExitCode.CLI_ERROR)
    return handler(args, sys.modules[__name__])
