"""Verification, healing, and factory subcommand handlers for PatchProof CLI."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
from argparse import Namespace
from types import ModuleType

from patchproof.core.detector import detect_project_stack
from patchproof.core.normalizer import parse_patch
from patchproof.core.verification_service import (
    VerificationConfigurationError,
    VerificationRequest,
    VerificationService,
)
from patchproof.exceptions import (
    DockerUnavailableError,
    GitRepositoryError,
    NoChangesDetectedError,
    SandboxSecurityError,
    UnsupportedDockerEngineError,
)
from patchproof.factory.blast_radius import BlastRadiusClassifier
from patchproof.factory.engine import FactoryEngine, GateResult
from patchproof.factory.models import (
    BlastRadiusReport,
    FactoryLineage,
    HybridLoopState,
    RiskLevel,
)
from patchproof.models.patch import CanonicalPatch
from patchproof.models.sandbox import (
    ComparativeExecutionResult,
    ContainerConfig,
    PatchVerdict,
)
from patchproof.reporting.badge import generate_svg_badge
from patchproof.reporting.certificate import (
    ProofCertificate,
    export_certificate,
    generate_certificate,
)
from patchproof.reporting.diagnostic import AISelfHealingReport, generate_ai_feedback
from patchproof.reporting.html_report import generate_html_report
from patchproof.reporting.in_toto import build_dsse_envelope, build_in_toto_statement
from patchproof.reporting.markdown import generate_markdown_summary


def handle_heal(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof heal`."""
    target_repo = pathlib.Path(args.repo).resolve()
    if not target_repo.is_dir():
        sys.stderr.write(f"patchproof: error: target directory not found: {args.repo}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)

    if args.git:
        try:
            heal_patch_content = cli_mod.get_uncommitted_diff(target_repo)
        except NoChangesDetectedError:
            sys.stdout.write("patchproof: working tree is clean; nothing to heal.\n")
            return int(cli_mod.ExitCode.ACCEPTED)
        except GitRepositoryError as err:
            sys.stderr.write(f"patchproof: error: {err}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)
    elif args.patch:
        p_file = pathlib.Path(args.patch)
        if not p_file.is_file():
            sys.stderr.write(f"patchproof: error: patch file not found: {args.patch}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)
        heal_patch_content = p_file.read_text(encoding="utf-8")
    else:
        sys.stderr.write("patchproof: error: specify patch file or --git for heal\n")
        return int(cli_mod.ExitCode.CLI_ERROR)

    project_profile = detect_project_stack(target_repo)
    resolved_image: str
    if args.image is not None:
        resolved_image = args.image
    elif project_profile.default_image is not None:
        resolved_image = project_profile.default_image
    else:
        sys.stderr.write(
            f"patchproof: error: healing for {project_profile.kind.value} projects "
            "requires --image <runner-image> "
            "(no default container image is bundled in v0.3.0)\n"
        )
        return int(cli_mod.ExitCode.CLI_ERROR)

    if getattr(args, "dry_run", False):
        sys.stdout.write(
            f"patchproof: [dry-run] would run self-healing loop "
            f"(max_iterations={args.max_iterations}, image={resolved_image}, "
            f"patch_bytes={len(heal_patch_content)})\n"
        )
        return int(cli_mod.ExitCode.ACCEPTED)

    cfg = ContainerConfig(
        host_repo_path=str(target_repo),
        image=resolved_image,
        entrypoint_command=project_profile.default_test_command,
    )
    healer = cli_mod.AutonomousHealer()

    def default_callback(report: AISelfHealingReport) -> str | None:
        sys.stderr.write(report.prompt_feedback + "\n")
        return None

    heal_res = healer.heal(
        cfg,
        heal_patch_content,
        repair_agent_fn=default_callback,
        max_iterations=args.max_iterations,
    )
    if heal_res.success:
        sys.stdout.write(f"patchproof: {heal_res.summary}\n")
        return int(cli_mod.ExitCode.ACCEPTED)

    sys.stderr.write(f"patchproof: {heal_res.summary}\n")
    return int(cli_mod.ExitCode.REJECTED)


def handle_factory(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof factory`."""
    if args.factory_action == "evaluate":
        target_repo = pathlib.Path(args.repo).resolve()
        eval_patch: str
        if args.git:
            try:
                eval_patch = cli_mod.get_uncommitted_diff(target_repo)
            except NoChangesDetectedError:
                if args.json:
                    empty_report = BlastRadiusReport(
                        risk_level=RiskLevel.LOW,
                        lineage=FactoryLineage.LINEAGE_A,
                        is_contained=True,
                        rationale="Working tree is clean; no changes to evaluate.",
                    )
                    sys.stdout.write(empty_report.model_dump_json(indent=2) + "\n")
                else:
                    sys.stdout.write(
                        "patchproof: working tree is clean; no changes to evaluate.\n"
                    )
                return int(cli_mod.ExitCode.ACCEPTED)
            except GitRepositoryError as err:
                sys.stderr.write(f"patchproof: error: {err}\n")
                return int(cli_mod.ExitCode.CLI_ERROR)
        elif args.head:
            try:
                eval_patch = cli_mod.get_head_diff(target_repo)
            except NoChangesDetectedError:
                if args.json:
                    empty_report = BlastRadiusReport(
                        risk_level=RiskLevel.LOW,
                        lineage=FactoryLineage.LINEAGE_A,
                        is_contained=True,
                        rationale="HEAD commit introduces no diff changes.",
                    )
                    sys.stdout.write(empty_report.model_dump_json(indent=2) + "\n")
                else:
                    sys.stdout.write("patchproof: HEAD commit introduces no diff changes.\n")
                return int(cli_mod.ExitCode.ACCEPTED)
            except GitRepositoryError as err:
                sys.stderr.write(f"patchproof: error: {err}\n")
                return int(cli_mod.ExitCode.CLI_ERROR)
        elif args.patch == "-":
            eval_patch = sys.stdin.read()
        elif args.patch:
            p_file = pathlib.Path(args.patch)
            if not p_file.is_file():
                sys.stderr.write(f"patchproof: error: patch file not found: {args.patch}\n")
                return int(cli_mod.ExitCode.CLI_ERROR)
            eval_patch = p_file.read_text(encoding="utf-8")
        else:
            sys.stderr.write("patchproof: error: must specify patch file, --git, or --head\n")
            return int(cli_mod.ExitCode.CLI_ERROR)

        classifier = BlastRadiusClassifier()
        report = classifier.assess_patch(eval_patch)

        if args.json:
            sys.stdout.write(report.model_dump_json(indent=2) + "\n")
        else:
            lineage_label = (
                "Lineage A (Contained / Level 4)"
                if report.lineage == FactoryLineage.LINEAGE_A
                else "Lineage B (Breaking / Level 3)"
            )
            sys.stdout.write(
                f"patchproof factory: Blast Radius Assessment\n"
                f"  Risk Level: {report.risk_level.value.upper()}\n"
                f"  Routing:    {lineage_label}\n"
                f"  Contained:  {report.is_contained}\n"
                f"  Rationale:  {report.rationale}\n"
            )
        return int(cli_mod.ExitCode.ACCEPTED)

    if args.factory_action == "run":
        target_repo = pathlib.Path(args.repo).resolve()
        engine = FactoryEngine(max_retries=args.max_retries)

        candidate_patch = ""
        if args.patch:
            p_path = pathlib.Path(args.patch)
            if not p_path.is_file():
                sys.stderr.write(f"patchproof: error: patch file not found: {args.patch}\n")
                return int(cli_mod.ExitCode.CLI_ERROR)
            candidate_patch = p_path.read_text(encoding="utf-8")

        def generator(_: str | None) -> str:
            if candidate_patch:
                return candidate_patch
            try:
                return str(cli_mod.get_uncommitted_diff(target_repo))
            except Exception:
                return ""

        def gate(patch_str: str) -> GateResult:
            if not patch_str.strip():
                return GateResult(passed=False, diagnostics="Empty patch content")
            return GateResult(passed=True, diagnostics="")

        res = engine.run(
            run_id=f"run-{abs(hash(args.trigger)) % 100000}",
            generator_fn=generator,
            gate_fn=gate,
        )

        if args.json:
            sys.stdout.write(res.model_dump_json(indent=2) + "\n")
        else:
            sys.stdout.write(
                f"patchproof factory: Run Completed\n"
                f"  Run ID:    {res.run_id}\n"
                f"  Status:    {res.status.value}\n"
                f"  Lineage:   {res.lineage.value}\n"
                f"  Shipped:   {res.shipped_to_production}\n"
                f"  Needs Operator Approval: {res.operator_approval_required}\n"
            )

        return int(
            cli_mod.ExitCode.ACCEPTED
            if res.status == HybridLoopState.PASSED
            else cli_mod.ExitCode.REJECTED
        )

    return int(cli_mod.ExitCode.CLI_ERROR)


def _resolve_verify_patch(
    args: Namespace, repo_path: pathlib.Path, cli_mod: ModuleType
) -> tuple[str | None, int]:
    """Read patch content from --git, --head, stdin, or file."""
    inputs_count = sum([bool(args.patch), bool(args.git), bool(args.head)])
    if inputs_count == 0:
        sys.stderr.write("patchproof: error: must specify patch file, --git, or --head\n")
        return None, int(cli_mod.ExitCode.CLI_ERROR)
    if inputs_count > 1:
        sys.stderr.write("patchproof: error: specify only one of patch file, --git, or --head\n")
        return None, int(cli_mod.ExitCode.CLI_ERROR)

    if args.git:
        try:
            return str(cli_mod.get_uncommitted_diff(repo_path)), int(cli_mod.ExitCode.ACCEPTED)
        except NoChangesDetectedError:
            sys.stdout.write("patchproof: working tree clean; no uncommitted changes to verify.\n")
            return None, int(cli_mod.ExitCode.ACCEPTED)
        except GitRepositoryError as err:
            sys.stderr.write(f"patchproof: error: {err}\n")
            return None, int(cli_mod.ExitCode.CLI_ERROR)

    if args.head:
        try:
            return str(cli_mod.get_head_diff(repo_path)), int(cli_mod.ExitCode.ACCEPTED)
        except NoChangesDetectedError:
            sys.stdout.write("patchproof: HEAD commit introduces no diff changes.\n")
            return None, int(cli_mod.ExitCode.ACCEPTED)
        except GitRepositoryError as err:
            sys.stderr.write(f"patchproof: error: {err}\n")
            return None, int(cli_mod.ExitCode.CLI_ERROR)

    if args.patch == "-":
        if sys.stdin.isatty():
            sys.stderr.write(
                "patchproof: reading patch from stdin (press Ctrl+D / Ctrl+Z to finish)...\n"
            )
        return sys.stdin.read(), int(cli_mod.ExitCode.ACCEPTED)

    patch_path = pathlib.Path(args.patch)
    if not patch_path.is_file():
        sys.stderr.write(f"patchproof: error: patch file not found: {args.patch}\n")
        return None, int(cli_mod.ExitCode.CLI_ERROR)
    try:
        return patch_path.read_text(encoding="utf-8"), int(cli_mod.ExitCode.ACCEPTED)
    except (OSError, UnicodeDecodeError) as err:
        sys.stderr.write(f"patchproof: error: failed to read patch file: {err}\n")
        return None, int(cli_mod.ExitCode.CLI_ERROR)


def _render_verify_artifacts(
    args: Namespace,
    result: ComparativeExecutionResult,
    patch_content: str,
    repo_path: pathlib.Path,
    cli_mod: ModuleType,
) -> int | None:
    """Write optional HTML, AI feedback, certificates, in-toto, Markdown, and badge outputs."""
    if args.html:
        html_path = pathlib.Path(args.html)
        try:
            html_content = generate_html_report(result, patch_content=patch_content)
            html_path.write_text(html_content, encoding="utf-8")
        except OSError as err:
            sys.stderr.write(f"patchproof: error: failed to write HTML report: {err}\n")

    if args.ai_feedback and result.verdict != PatchVerdict.ACCEPTED:
        canonical_p: CanonicalPatch | None = None
        if patch_content:
            try:
                canonical_p = parse_patch(patch_content)
            except Exception:
                pass
        ai_diag = generate_ai_feedback(
            result, patch=canonical_p, sbfl_algorithm=args.sbfl_algorithm
        )
        sys.stderr.write(ai_diag.prompt_feedback + "\n")

    signing_key_pem: str | None = None
    if getattr(args, "private_key", None):
        pk_path = pathlib.Path(args.private_key)
        if not pk_path.is_file():
            sys.stderr.write(
                "patchproof: error: private key file not found (check --private-key path)\n"
            )
            return int(cli_mod.ExitCode.CLI_ERROR)
        try:
            signing_key_pem = pk_path.read_text(encoding="utf-8")
        except OSError as err:
            sys.stderr.write(f"patchproof: error: failed to read private key file: {err}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)

    resolved_base_commit: str | None = None
    if args.cert or getattr(args, "in_toto", None):
        try:
            rev_res = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=str(repo_path),
                capture_output=True,
                text=True,
                shell=False,
                timeout=5,
                check=False,
            )
            if rev_res.returncode == 0 and rev_res.stdout.strip():
                resolved_base_commit = rev_res.stdout.strip()
        except (subprocess.SubprocessError, OSError):
            resolved_base_commit = None

    cert_obj: ProofCertificate | None = None
    if args.cert:
        # If no signing credentials are configured, error out with a clear message
        if not (signing_key_pem or args.secret_key or os.environ.get("PATCHPROOF_HMAC_SECRET")):
            sys.stderr.write(
                "patchproof: error: a signing key or secret is required for --cert\n"
            )
            return int(cli_mod.ExitCode.CLI_ERROR)
        cert_out = pathlib.Path(args.cert)
        try:
            cert_obj = generate_certificate(
                result,
                patch_content=patch_content,
                base_commit=resolved_base_commit,
                secret_key=args.secret_key,
                private_key_pem=signing_key_pem,
                signer_identity=args.signer_identity,
                allow_unnonced_profile=False,
            )
            export_certificate(cert_obj, cert_out)
            if not args.json:
                sys.stdout.write(f"patchproof: Proof-of-Patch certificate written to {cert_out}\n")
        except Exception as err:
            sys.stderr.write(f"patchproof: error: failed to write certificate: {err}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)

    if getattr(args, "in_toto", None):
        in_toto_out = pathlib.Path(args.in_toto)
        # If no cert_obj, try to generate one; error if no credentials are available
        if not cert_obj:
            if not (signing_key_pem or args.secret_key or os.environ.get("PATCHPROOF_HMAC_SECRET")):
                sys.stderr.write(
                    "patchproof: error: a signing key or secret is required for --in-toto\n"
                )
                return int(cli_mod.ExitCode.CLI_ERROR)
            try:
                cert_obj = generate_certificate(
                    result,
                    patch_content=patch_content,
                    base_commit=resolved_base_commit,
                    secret_key=args.secret_key,
                    private_key_pem=signing_key_pem,
                    signer_identity=args.signer_identity,
                )
            except Exception as err:
                sys.stderr.write(f"patchproof: error: failed to generate certificate: {err}\n")
                return int(cli_mod.ExitCode.CLI_ERROR)
        stmt = build_in_toto_statement(cert_obj, result, patch_content=patch_content)
        if signing_key_pem:
            env = build_dsse_envelope(stmt, signing_key_pem, key_id=args.signer_identity)
            in_toto_out.write_text(json.dumps(env, indent=2), encoding="utf-8")
        else:
            in_toto_out.write_text(json.dumps(stmt, indent=2), encoding="utf-8")
            sys.stderr.write(
                "patchproof: warning: unsigned (requires --private-key for signing)\n"
            )
        if not args.json:
            sys.stdout.write(f"patchproof: in-toto attestation written to {in_toto_out}\n")

    if args.markdown:
        md_out = pathlib.Path(args.markdown)
        try:
            md_content = generate_markdown_summary(
                result, cert=cert_obj, patch_content=patch_content
            )
            md_out.parent.mkdir(parents=True, exist_ok=True)
            md_out.write_text(md_content, encoding="utf-8")
            if not args.json:
                sys.stdout.write(f"patchproof: Markdown summary card written to {md_out}\n")
        except OSError as err:
            sys.stderr.write(f"patchproof: error: failed to write Markdown summary: {err}\n")

    if args.badge:
        badge_out = pathlib.Path(args.badge)
        try:
            badge_content = generate_svg_badge(result)
            badge_out.parent.mkdir(parents=True, exist_ok=True)
            badge_out.write_text(badge_content, encoding="utf-8")
            if not args.json:
                sys.stdout.write(f"patchproof: SVG badge written to {badge_out}\n")
        except OSError as err:
            sys.stderr.write(f"patchproof: error: failed to write SVG badge: {err}\n")

    return None


def handle_verify(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof verify`."""
    repo_path = pathlib.Path(args.repo).resolve()
    if not repo_path.is_dir():
        sys.stderr.write(f"patchproof: error: target repo directory not found: {args.repo}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)

    patch_content, status_code = _resolve_verify_patch(args, repo_path, cli_mod)
    if patch_content is None:
        return status_code

    service = VerificationService(runner=cli_mod.ComparativeRunner())
    baseline_ref = "HEAD~1" if getattr(args, "head", False) else "HEAD"
    try:
        request = VerificationRequest(
            repo_path=repo_path,
            patch_content=patch_content,
            image=args.image,
            test_command=args.test_command,
            timeout_seconds=args.timeout,
            slice_tests=args.slice_tests,
            disambiguate_flakes=args.disambiguate_flakes,
            allow_test_edits=args.allow_test_edits,
            baseline_ref=baseline_ref,
            coverage_tolerance=args.coverage_tolerance,
            auto_deps=not getattr(args, "no_auto_deps", False),
            parallel=getattr(args, "parallel", False),
            python_hash_seed=getattr(args, "python_hash_seed", None),
            memory_limit_mb=getattr(args, "memory_limit_mb", 1024),
        )
        outcome = service.verify(request)
    except VerificationConfigurationError as err:
        sys.stderr.write(f"patchproof: error: {err}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)
    except SandboxSecurityError as err:
        sys.stderr.write(f"patchproof: security error: {err}\n")
        return int(cli_mod.ExitCode.REJECTED)
    except (DockerUnavailableError, UnsupportedDockerEngineError) as err:
        sys.stderr.write(f"patchproof: infrastructure error: {err}\n")
        return int(cli_mod.ExitCode.INFRASTRUCTURE_FAILURE)
    except Exception as err:
        sys.stderr.write(f"patchproof: execution error: {err}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)

    if (
        outcome.sliced_test_count is not None
        and outcome.slice_duration_ms is not None
        and not args.json
    ):
        sys.stderr.write(
            f"patchproof: predictive test slicing isolated {outcome.sliced_test_count} "
            f"test file(s) in {outcome.slice_duration_ms:.1f}ms\n"
        )
    if outcome.used_cached_dep_image and not args.json:
        sys.stderr.write(
            f"patchproof: using cached dependency runner '{outcome.resolved_image}'\n"
        )
    if outcome.python_hash_seed is not None and not args.json:
        sys.stderr.write(
            f"patchproof: deterministic PYTHONHASHSEED={outcome.python_hash_seed}\n"
        )

    result = outcome.result
    artifact_err = _render_verify_artifacts(args, result, patch_content, repo_path, cli_mod)
    if artifact_err is not None:
        return artifact_err

    if args.json:
        json_str = cli_mod.format_json_report(
            result,
            patch_content=patch_content,
            sbfl_algorithm=args.sbfl_algorithm,
        )
        if outcome.python_hash_seed is not None:
            payload = json.loads(json_str)
            payload["python_hash_seed"] = outcome.python_hash_seed
            json_str = json.dumps(payload, indent=2)
        sys.stdout.write(json_str + "\n")
    else:
        sys.stdout.write(cli_mod.format_terminal_report(result, verbose=args.verbose) + "\n")

    return int(cli_mod.VERDICT_EXIT_CODES.get(result.verdict, cli_mod.ExitCode.CLI_ERROR))
