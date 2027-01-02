"""Subcommand handler for unified `patchproof check` trust gate."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
from argparse import Namespace
from types import ModuleType

from patchproof.core.check_service import CheckReport, run_patchproof_check
from patchproof.core.verification_service import VerificationConfigurationError
from patchproof.exceptions import (
    DockerUnavailableError,
    GitRepositoryError,
    NoChangesDetectedError,
    SandboxSecurityError,
    UnsupportedDockerEngineError,
)
from patchproof.models.sandbox import RegressionClassification
from patchproof.reporting.certificate import export_certificate, generate_certificate
from patchproof.reporting.tty_card import (
    LiveGateCard,
    _supports_unicode_box,
    format_check_tty_summary,
    should_use_tty_card,
)


def _format_check_text(report: CheckReport) -> str:
    lines = [
        "=" * 78,
        "                      PATCHPROOF CHECK REPORT",
        "=" * 78,
        f"Verdict:       {report.verdict.value.upper()}",
        f"Summary:       {report.summary}",
        f"Gates Run:     {', '.join(report.gates_run) if report.gates_run else 'none'}",
        f"Gates Skipped: {', '.join(report.gates_skipped) if report.gates_skipped else 'none'}",
        f"Files Touched: {len(report.changed_files)}",
    ]
    if report.findings:
        lines.append("-" * 78)
        lines.append("Findings:")
        for f in report.findings:
            loc = f"{f.path}:{f.line}" if f.path and f.line else (f.path or "<diff>")
            lines.append(f"  [{f.gate.upper()}] {loc} - {f.message}")
    lines.append("=" * 78)
    return "\n".join(lines) + "\n"


def handle_check(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof check`."""
    target_repo = pathlib.Path(args.repo).resolve()
    if not target_repo.is_dir():
        sys.stderr.write(f"patchproof: error: target directory not found: {args.repo}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)

    modes = sum(
        1
        for flag in (
            bool(args.staged),
            bool(args.git),
            bool(args.head),
            bool(args.patch),
        )
        if flag
    )
    if modes > 1:
        sys.stderr.write(
            "patchproof: error: specify only one of patch file, --staged, --git, or --head\n"
        )
        return int(cli_mod.ExitCode.CLI_ERROR)

    if args.cert is not None:
        if not str(args.cert).strip():
            sys.stderr.write("patchproof: error: --cert path cannot be empty\n")
            return int(cli_mod.ExitCode.CLI_ERROR)
        if pathlib.Path(args.cert).is_dir():
            sys.stderr.write("patchproof: error: --cert path must be a file, not a directory\n")
            return int(cli_mod.ExitCode.CLI_ERROR)
        if args.skip_sandbox:
            sys.stderr.write(
                "patchproof: error: --cert cannot be used together with --skip-sandbox\n"
            )
            return int(cli_mod.ExitCode.CLI_ERROR)
        if not os.environ.get("PATCHPROOF_HMAC_SECRET"):
            sys.stderr.write(
                "patchproof: error: PATCHPROOF_HMAC_SECRET is required for --cert\n"
            )
            return int(cli_mod.ExitCode.CLI_ERROR)

    try:
        if args.staged:
            patch_content = cli_mod.get_staged_diff(target_repo)
        elif args.head:
            patch_content = cli_mod.get_head_diff(target_repo)
        elif args.git or not args.patch:
            patch_content = cli_mod.get_uncommitted_diff(target_repo)
        elif args.patch == "-":
            patch_content = sys.stdin.read()
        else:
            p_file = pathlib.Path(args.patch)
            if not p_file.is_file():
                sys.stderr.write(f"patchproof: error: patch file not found: {args.patch}\n")
                return int(cli_mod.ExitCode.CLI_ERROR)
            patch_content = p_file.read_text(encoding="utf-8")
    except NoChangesDetectedError:
        if args.json:
            sys.stdout.write(
                json.dumps(
                    {
                        "verdict": "accepted",
                        "summary": "No changes detected; nothing to check",
                        "changed_files": [],
                        "gates_run": [],
                        "gates_skipped": [],
                        "findings": [],
                    },
                    indent=2,
                )
                + "\n"
            )
        else:
            sys.stdout.write("patchproof: no changes detected; nothing to check.\n")
        return int(cli_mod.ExitCode.ACCEPTED)
    except GitRepositoryError as err:
        sys.stderr.write(f"patchproof: error: {err}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)

    baseline_ref = "HEAD~1" if args.head else "HEAD"
    use_tty_card = should_use_tty_card(sys.stdout, json_mode=bool(args.json))
    live_card = LiveGateCard(sys.stdout) if use_tty_card else None
    if live_card is not None:
        live_card.render_initial()
    try:
        report = run_patchproof_check(
            target_repo,
            patch_content,
            slice_tests=not args.no_slice,
            run_lint=not args.no_lint,
            run_mypy=not args.no_mypy,
            run_secrets=not args.no_secrets,
            strict=bool(args.strict),
            timeout_seconds=float(args.timeout),
            baseline_ref=baseline_ref,
            allow_test_edits=bool(args.allow_test_edits),
            skip_sandbox=bool(args.skip_sandbox),
            python_hash_seed=getattr(args, "python_hash_seed", None),
            on_gate_event=live_card.update if live_card is not None else None,
        )
    except VerificationConfigurationError as err:
        if live_card is not None:
            live_card.update("sandbox", "fail", 0.0, "configuration error")
        sys.stderr.write(f"patchproof: error: {err}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)
    except SandboxSecurityError as err:
        if live_card is not None:
            live_card.update("sandbox", "fail", 0.0, "security error")
        sys.stderr.write(f"patchproof: error: {err}\n")
        return int(cli_mod.ExitCode.REJECTED)
    except (
        DockerUnavailableError,
        UnsupportedDockerEngineError,
    ) as err:
        if live_card is not None:
            live_card.update("sandbox", "fail", 0.0, "infrastructure error")
        sys.stderr.write(f"patchproof: error: {err}\n")
        return int(cli_mod.ExitCode.INFRASTRUCTURE_FAILURE)

    if args.cert and report.verification is not None:
        base_commit: str | None = None
        try:
            rev_res = subprocess.run(
                ["git", "rev-parse", baseline_ref],
                cwd=str(target_repo),
                capture_output=True,
                text=True,
                shell=False,
                timeout=5,
                check=False,
            )
            if rev_res.returncode == 0 and rev_res.stdout.strip():
                base_commit = rev_res.stdout.strip()
        except (subprocess.SubprocessError, OSError):
            base_commit = None
        try:
            cert = generate_certificate(
                report.verification.result,
                patch_content=patch_content,
                base_commit=base_commit,
                allow_unnonced_profile=False,
            )
            export_certificate(cert, pathlib.Path(args.cert))
        except (OSError, ValueError) as err:
            sys.stderr.write(f"patchproof: error: failed to write certificate: {err}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)

    if args.json:
        sys.stdout.write(json.dumps(report.to_dict(), indent=2) + "\n")
    elif use_tty_card:
        preserved: int | None = None
        regressions: int | None = None
        if report.verification is not None:
            res = report.verification.result
            preserved = sum(
                1
                for tc in res.test_comparisons
                if tc.classification == RegressionClassification.CLEAN_PRESERVATION
            )
            regressions = res.introduced_regressions_count
        finding_rows = tuple(
            (
                f.gate,
                f"{f.path}:{f.line}" if f.path and f.line else (f.path or "<diff>"),
                f.message,
            )
            for f in report.findings
        )
        sys.stdout.write(
            format_check_tty_summary(
                verdict=report.verdict,
                summary=report.summary,
                files_touched=len(report.changed_files),
                findings=finding_rows,
                preserved_tests=preserved,
                introduced_regressions=regressions,
                use_color=True,
                unicode_box=_supports_unicode_box(sys.stdout),
            )
        )
    else:
        sys.stdout.write(_format_check_text(report))

    return int(cli_mod.VERDICT_EXIT_CODES.get(report.verdict, cli_mod.ExitCode.REJECTED))
