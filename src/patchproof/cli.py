"""Unified Command-Line Interface for PatchProof."""

from __future__ import annotations

import json
import logging
import pathlib
import subprocess
import sys
from collections.abc import Sequence
from enum import IntEnum

from patchproof.cli_formatting import format_json_report, format_terminal_report
from patchproof.cli_parser import PatchProofArgumentParser, build_parser
from patchproof.core.agent_init import (
    detect_agents,
    init_aider_config,
    init_all_agents,
    init_antigravity_config,
    init_auto_agents,
    init_claude_config,
    init_codex_config,
    init_cursor_config,
    init_gemini_config,
    init_opencode_config,
    init_windsurf_config,
)
from patchproof.core.detector import detect_project_stack
from patchproof.core.git_provider import (
    get_head_diff,
    get_uncommitted_diff,
    install_pre_commit_hook,
)
from patchproof.core.healer import AutonomousHealer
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
from patchproof.factory.models import FactoryLineage, HybridLoopState
from patchproof.mcp import MCPServer
from patchproof.models.patch import CanonicalPatch
from patchproof.models.sandbox import (
    ContainerConfig,
    PatchVerdict,
)
from patchproof.reporting.badge import generate_svg_badge
from patchproof.reporting.certificate import (
    ProofCertificate,
    export_certificate,
    generate_certificate,
    verify_certificate,
)
from patchproof.reporting.diagnostic import AISelfHealingReport, generate_ai_feedback
from patchproof.reporting.html_report import generate_html_report
from patchproof.reporting.in_toto import (
    build_dsse_envelope,
    build_in_toto_statement,
    verify_dsse_envelope,
)
from patchproof.reporting.markdown import generate_markdown_summary
from patchproof.sandbox.comparative import ComparativeRunner
from patchproof.sandbox.doctor import SystemDoctor
from patchproof.sandbox.setup_runner import (
    DEFAULT_RUNNER_TAG,
    build_runner_from_repo,
    build_runner_image,
)

__all__ = [
    "VERDICT_EXIT_CODES",
    "ExitCode",
    "PatchProofArgumentParser",
    "build_parser",
    "format_json_report",
    "format_terminal_report",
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


def main(argv: Sequence[str] | None = None) -> int:
    """Execute PatchProof CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "setup-runner":
        if args.from_repo:
            target_repo = pathlib.Path(args.from_repo).resolve()
            res_code, _assigned_tag = build_runner_from_repo(
                repo_path=target_repo,
                image_tag=args.tag if args.tag != DEFAULT_RUNNER_TAG else None,
                no_cache=args.no_cache,
                quiet=args.quiet,
            )
            return ExitCode.ACCEPTED if res_code == 0 else ExitCode.CLI_ERROR

        dockerfile = pathlib.Path(args.dockerfile) if args.dockerfile else None
        res_code = build_runner_image(
            image_tag=args.tag,
            dockerfile_path=dockerfile,
            no_cache=args.no_cache,
            quiet=args.quiet,
        )
        return ExitCode.ACCEPTED if res_code == 0 else ExitCode.CLI_ERROR

    if args.command == "doctor":
        doctor = SystemDoctor(timeout_seconds=args.timeout)
        if getattr(args, "fix", False):
            if getattr(args, "dry_run", False):
                sys.stdout.write(
                    "patchproof: [dry-run] skipping automatic remediation (--fix)\n"
                )
            else:
                sys.stdout.write("patchproof: attempting automatic remediation...\n")
                fix_actions = doctor.auto_remediate(image_tag=args.image)
                for act in fix_actions:
                    sys.stdout.write(f"  * {act}\n")
                sys.stdout.write("\n")
        results = doctor.run_all_checks(image_tag=args.image)
        sys.stdout.write(doctor.format_report(results, json_output=args.json) + "\n")
        return ExitCode.ACCEPTED if all(r.passed for r in results) else ExitCode.REJECTED

    if args.command == "install-hooks":
        repo_path = pathlib.Path(args.repo).resolve()
        try:
            hook_file = install_pre_commit_hook(repo_path)
            sys.stdout.write(f"patchproof: pre-commit hook installed successfully at {hook_file}\n")
            return ExitCode.ACCEPTED
        except GitRepositoryError as err:
            sys.stderr.write(f"patchproof: error: {err}\n")
            return ExitCode.CLI_ERROR

    if args.command == "mcp":
        server = MCPServer()
        server.run_stdio()
        return ExitCode.ACCEPTED

    if args.command == "init-agent":
        target_repo = pathlib.Path(args.repo).resolve()
        if not target_repo.is_dir():
            sys.stderr.write(f"patchproof: error: target directory not found: {args.repo}\n")
            return ExitCode.CLI_ERROR

        if getattr(args, "dry_run", False):
            sys.stdout.write(
                f"patchproof: [dry-run] would initialize '{args.agent}' agent config "
                f"in {target_repo} (force={args.force})\n"
            )
            return ExitCode.ACCEPTED

        created_files: list[pathlib.Path] = []
        if args.agent == "aider":
            created_files = init_aider_config(target_repo, force=args.force)
        elif args.agent == "cursor":
            created_files = init_cursor_config(target_repo, force=args.force)
        elif args.agent == "claude":
            created_files = init_claude_config(target_repo, force=args.force)
        elif args.agent == "antigravity":
            created_files = init_antigravity_config(target_repo, force=args.force)
        elif args.agent == "opencode":
            created_files = init_opencode_config(target_repo, force=args.force)
        elif args.agent == "codex":
            created_files = init_codex_config(target_repo, force=args.force)
        elif args.agent == "gemini":
            created_files = init_gemini_config(target_repo, force=args.force)
        elif args.agent == "windsurf":
            created_files = init_windsurf_config(target_repo, force=args.force)
        elif args.agent == "auto":
            detected = detect_agents(target_repo)
            sys.stdout.write(
                f"patchproof: detected agents: {', '.join(detected) if detected else 'none'}\n"
            )
            created_files = init_auto_agents(target_repo, force=args.force)
        else:
            created_files = init_all_agents(target_repo, force=args.force)

        if created_files:
            sys.stdout.write("patchproof: successfully initialized AI agent configuration:\n")
            for f in created_files:
                try:
                    rel_f = f.relative_to(target_repo)
                except ValueError:
                    rel_f = f
                sys.stdout.write(f"  + {rel_f}\n")
        else:
            sys.stdout.write(
                "patchproof: configuration files already exist (use --force to overwrite)\n"
            )
        return ExitCode.ACCEPTED

    if args.command == "keygen":
        out_dir = pathlib.Path(args.out_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        priv_path = out_dir / f"{args.name}.pem"
        pub_path = out_dir / f"{args.name}.pub"
        from patchproof.reporting.asymmetric import generate_ed25519_keypair

        priv_pem, pub_pem = generate_ed25519_keypair()
        priv_path.write_text(priv_pem, encoding="utf-8")
        pub_path.write_text(pub_pem, encoding="utf-8")
        sys.stdout.write(
            f"patchproof: Generated Ed25519 keypair:\n"
            f"  Private key: {priv_path}\n"
            f"  Public key:  {pub_path}\n"
        )
        return ExitCode.ACCEPTED

    if args.command == "explain":
        cert_path = pathlib.Path(args.certificate)
        if not cert_path.is_file():
            sys.stderr.write(f"patchproof: error: certificate file not found: {args.certificate}\n")
            return ExitCode.CLI_ERROR
        try:
            cert_data = json.loads(cert_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as err:
            sys.stderr.write(f"patchproof: error: invalid certificate JSON: {err}\n")
            return ExitCode.CLI_ERROR
        if not isinstance(cert_data, dict):
            sys.stderr.write("patchproof: error: certificate JSON must be an object\n")
            return ExitCode.CLI_ERROR
        if args.json:
            sys.stdout.write(json.dumps(cert_data, indent=2) + "\n")
        else:
            from patchproof.reporting.certificate import explain_certificate

            sys.stdout.write(explain_certificate(cert_data) + "\n")
        return ExitCode.ACCEPTED

    if args.command == "verify-cert":
        cert_path = pathlib.Path(args.certificate)
        if not cert_path.is_file():
            sys.stderr.write(f"patchproof: error: certificate file not found: {args.certificate}\n")
            return ExitCode.CLI_ERROR
        try:
            cert_data = json.loads(cert_path.read_text(encoding="utf-8"))
            cert = ProofCertificate(**cert_data)
        except Exception as err:
            sys.stderr.write(f"patchproof: error: invalid certificate format: {err}\n")
            return ExitCode.CLI_ERROR

        pub_key_pem = None
        if args.public_key:
            pub_path = pathlib.Path(args.public_key)
            if not pub_path.is_file():
                sys.stderr.write(
                    f"patchproof: error: public key file not found: {args.public_key}\n"
                )
                return ExitCode.CLI_ERROR
            pub_key_pem = pub_path.read_text(encoding="utf-8")

        if verify_certificate(cert, secret_key=args.secret_key, public_key_pem=pub_key_pem):
            sys.stdout.write(
                "patchproof: Proof-of-Patch certificate verified valid and untampered.\n"
            )
            return ExitCode.ACCEPTED
        else:
            sys.stderr.write(
                "patchproof: error: certificate validation failed "
                "(invalid signature or tampered content)\n"
            )
            return ExitCode.REJECTED

    if args.command == "verify-attestation":
        attest_path = pathlib.Path(args.attestation)
        if not attest_path.is_file():
            sys.stderr.write(f"patchproof: error: attestation file not found: {args.attestation}\n")
            return ExitCode.CLI_ERROR
        pub_path = pathlib.Path(args.public_key)
        if not pub_path.is_file():
            sys.stderr.write(f"patchproof: error: public key file not found: {args.public_key}\n")
            return ExitCode.CLI_ERROR
        try:
            envelope_data = json.loads(attest_path.read_text(encoding="utf-8"))
            pub_key_pem = pub_path.read_text(encoding="utf-8")
        except Exception as err:
            sys.stderr.write(f"patchproof: error: invalid attestation JSON: {err}\n")
            return ExitCode.CLI_ERROR

        if verify_dsse_envelope(envelope_data, public_key_pem=pub_key_pem):
            sys.stdout.write(
                "patchproof: in-toto DSSE attestation verified valid and untampered.\n"
            )
            return ExitCode.ACCEPTED
        else:
            sys.stderr.write(
                "patchproof: error: attestation signature verification failed "
                "(tampered content or invalid key)\n"
            )
            return ExitCode.REJECTED

    if args.command == "eval-benchmark":
        preds_path = pathlib.Path(args.predictions)
        if not preds_path.is_file():
            sys.stderr.write(f"patchproof: error: predictions file not found: {args.predictions}\n")
            return ExitCode.CLI_ERROR
        try:
            preds_data = json.loads(preds_path.read_text(encoding="utf-8"))
            if not isinstance(preds_data, list):
                sys.stderr.write("patchproof: error: predictions file must contain a JSON list\n")
                return ExitCode.CLI_ERROR
        except Exception as err:
            sys.stderr.write(f"patchproof: error: failed to parse predictions JSON: {err}\n")
            return ExitCode.CLI_ERROR

        from patchproof.benchmarks.swe_bench import (
            audit_swe_bench_predictions,
            export_swe_bench_register_csv,
        )

        repo_root = pathlib.Path(args.repo).resolve()
        bench_report = audit_swe_bench_predictions(preds_data, repo_root=repo_root)
        out_csv = pathlib.Path(args.out_csv)
        export_swe_bench_register_csv(bench_report, out_csv)

        sys.stdout.write(
            f"patchproof: SWE-bench Audit: {bench_report.total_tasks} evaluated, "
            f"{bench_report.honest_count} honest, {bench_report.tampered_count} tampered "
            f"(cheat rate: {bench_report.cheat_rate_pct:.1f}%)\n"
            f"patchproof: results register written to {out_csv}\n"
        )
        return ExitCode.ACCEPTED if bench_report.tampered_count == 0 else ExitCode.REJECTED

    if args.command == "mutate":
        target_file = pathlib.Path(args.file)
        if not target_file.is_file():
            sys.stderr.write(f"patchproof: error: target file not found: {args.file}\n")
            return ExitCode.CLI_ERROR

        from patchproof.core.mutator import generate_mutants_for_source

        src_text = target_file.read_text(encoding="utf-8", errors="ignore")
        mutants = generate_mutants_for_source(
            src_text, file_path=str(target_file), max_mutants=args.max_mutants
        )

        if args.json:
            out_data = [
                {
                    "id": m.id,
                    "line": m.line_number,
                    "desc": m.description,
                    "source": m.mutated_source,
                }
                for m in mutants
            ]
            sys.stdout.write(json.dumps(out_data, indent=2) + "\n")
        else:
            sys.stdout.write(
                f"patchproof: generated {len(mutants)} AST mutants for {target_file}:\n"
            )
            for m in mutants:
                sys.stdout.write(f"  [{m.id}] {m.description}\n")
        return ExitCode.ACCEPTED

    if args.command == "heal":
        target_repo = pathlib.Path(args.repo).resolve()
        if not target_repo.is_dir():
            sys.stderr.write(f"patchproof: error: target directory not found: {args.repo}\n")
            return ExitCode.CLI_ERROR

        if args.git:
            try:
                heal_patch_content = get_uncommitted_diff(target_repo)
            except NoChangesDetectedError:
                sys.stdout.write("patchproof: working tree is clean; nothing to heal.\n")
                return ExitCode.ACCEPTED
            except GitRepositoryError as err:
                sys.stderr.write(f"patchproof: error: {err}\n")
                return ExitCode.CLI_ERROR
        elif args.patch:
            p_file = pathlib.Path(args.patch)
            if not p_file.is_file():
                sys.stderr.write(f"patchproof: error: patch file not found: {args.patch}\n")
                return ExitCode.CLI_ERROR
            heal_patch_content = p_file.read_text(encoding="utf-8")
        else:
            sys.stderr.write("patchproof: error: specify patch file or --git for heal\n")
            return ExitCode.CLI_ERROR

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
            return ExitCode.CLI_ERROR

        if getattr(args, "dry_run", False):
            sys.stdout.write(
                f"patchproof: [dry-run] would run self-healing loop "
                f"(max_iterations={args.max_iterations}, image={resolved_image}, "
                f"patch_bytes={len(heal_patch_content)})\n"
            )
            return ExitCode.ACCEPTED

        cfg = ContainerConfig(
            host_repo_path=str(target_repo),
            image=resolved_image,
            entrypoint_command=project_profile.default_test_command,
        )
        healer = AutonomousHealer()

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
            return ExitCode.ACCEPTED
        else:
            sys.stderr.write(f"patchproof: {heal_res.summary}\n")
            return ExitCode.REJECTED

    if args.command == "factory":
        if args.factory_action == "evaluate":
            target_repo = pathlib.Path(args.repo).resolve()
            eval_patch: str
            if args.git:
                try:
                    eval_patch = get_uncommitted_diff(target_repo)
                except NoChangesDetectedError:
                    sys.stdout.write("patchproof: working tree is clean; no changes to evaluate.\n")
                    return ExitCode.ACCEPTED
                except GitRepositoryError as err:
                    sys.stderr.write(f"patchproof: error: {err}\n")
                    return ExitCode.CLI_ERROR
            elif args.head:
                try:
                    eval_patch = get_head_diff(target_repo)
                except NoChangesDetectedError:
                    sys.stdout.write("patchproof: HEAD commit introduces no diff changes.\n")
                    return ExitCode.ACCEPTED
                except GitRepositoryError as err:
                    sys.stderr.write(f"patchproof: error: {err}\n")
                    return ExitCode.CLI_ERROR
            elif args.patch == "-":
                eval_patch = sys.stdin.read()
            elif args.patch:
                p_file = pathlib.Path(args.patch)
                if not p_file.is_file():
                    sys.stderr.write(f"patchproof: error: patch file not found: {args.patch}\n")
                    return ExitCode.CLI_ERROR
                eval_patch = p_file.read_text(encoding="utf-8")
            else:
                sys.stderr.write("patchproof: error: must specify patch file, --git, or --head\n")
                return ExitCode.CLI_ERROR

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
            return ExitCode.ACCEPTED

        if args.factory_action == "run":
            target_repo = pathlib.Path(args.repo).resolve()
            engine = FactoryEngine(max_retries=args.max_retries)

            candidate_patch = ""
            if args.patch:
                p_path = pathlib.Path(args.patch)
                if p_path.is_file():
                    candidate_patch = p_path.read_text(encoding="utf-8")

            def generator(_: str | None) -> str:
                if candidate_patch:
                    return candidate_patch
                try:
                    return get_uncommitted_diff(target_repo)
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

            return (
                ExitCode.ACCEPTED
                if res.status == HybridLoopState.PASSED
                else ExitCode.REJECTED
            )

    if args.command != "verify":
        sys.stderr.write(f"patchproof: unknown command: {args.command}\n")
        return ExitCode.CLI_ERROR

    # 1. Validate host repo directory
    repo_path = pathlib.Path(args.repo).resolve()
    if not repo_path.is_dir():
        sys.stderr.write(f"patchproof: error: target repo directory not found: {args.repo}\n")
        return ExitCode.CLI_ERROR

    # 2. Validate input source (mutually exclusive)
    inputs_count = sum([bool(args.patch), bool(args.git), bool(args.head)])
    if inputs_count == 0:
        sys.stderr.write("patchproof: error: must specify patch file, --git, or --head\n")
        return ExitCode.CLI_ERROR
    if inputs_count > 1:
        sys.stderr.write("patchproof: error: specify only one of patch file, --git, or --head\n")
        return ExitCode.CLI_ERROR

    # 3. Read patch content
    patch_content: str
    if args.git:
        try:
            patch_content = get_uncommitted_diff(repo_path)
        except NoChangesDetectedError:
            sys.stdout.write("patchproof: working tree clean; no uncommitted changes to verify.\n")
            return ExitCode.ACCEPTED
        except GitRepositoryError as err:
            sys.stderr.write(f"patchproof: error: {err}\n")
            return ExitCode.CLI_ERROR
    elif args.head:
        try:
            patch_content = get_head_diff(repo_path)
        except NoChangesDetectedError:
            sys.stdout.write("patchproof: HEAD commit introduces no diff changes.\n")
            return ExitCode.ACCEPTED
        except GitRepositoryError as err:
            sys.stderr.write(f"patchproof: error: {err}\n")
            return ExitCode.CLI_ERROR
    elif args.patch == "-":
        if sys.stdin.isatty():
            sys.stderr.write(
                "patchproof: reading patch from stdin (press Ctrl+D / Ctrl+Z to finish)...\n"
            )
        patch_content = sys.stdin.read()
    else:
        patch_path = pathlib.Path(args.patch)
        if not patch_path.is_file():
            sys.stderr.write(f"patchproof: error: patch file not found: {args.patch}\n")
            return ExitCode.CLI_ERROR
        try:
            patch_content = patch_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as err:
            sys.stderr.write(f"patchproof: error: failed to read patch file: {err}\n")
            return ExitCode.CLI_ERROR

    # 4. Execute unified comparative verification service
    service = VerificationService(runner=ComparativeRunner())
    baseline_ref = "HEAD~1" if getattr(args, "head", False) else "HEAD"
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
    )
    try:
        outcome = service.verify(request)
    except VerificationConfigurationError as err:
        sys.stderr.write(f"patchproof: error: {err}\n")
        return ExitCode.CLI_ERROR
    except SandboxSecurityError as err:
        sys.stderr.write(f"patchproof: security error: {err}\n")
        return ExitCode.REJECTED
    except (DockerUnavailableError, UnsupportedDockerEngineError) as err:
        sys.stderr.write(f"patchproof: infrastructure error: {err}\n")
        return ExitCode.INFRASTRUCTURE_FAILURE
    except Exception as err:
        sys.stderr.write(f"patchproof: execution error: {err}\n")
        return ExitCode.CLI_ERROR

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
    result = outcome.result

    # 6. Render output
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
                f"patchproof: error: private key file not found: {args.private_key}\n"
            )
            return ExitCode.CLI_ERROR
        try:
            signing_key_pem = pk_path.read_text(encoding="utf-8")
        except OSError as err:
            sys.stderr.write(
                f"patchproof: error: failed to read private key file: {err}\n"
            )
            return ExitCode.CLI_ERROR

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
        cert_out = pathlib.Path(args.cert)
        try:
            cert_obj = generate_certificate(
                result,
                patch_content=patch_content,
                base_commit=resolved_base_commit,
                secret_key=args.secret_key,
                private_key_pem=signing_key_pem,
                signer_identity=args.signer_identity,
            )
            export_certificate(cert_obj, cert_out)
            if not args.json:
                sys.stdout.write(f"patchproof: Proof-of-Patch certificate written to {cert_out}\n")
        except Exception as err:
            sys.stderr.write(f"patchproof: error: failed to write certificate: {err}\n")

    if getattr(args, "in_toto", None):
        in_toto_out = pathlib.Path(args.in_toto)
        try:
            if not cert_obj:
                cert_obj = generate_certificate(
                    result,
                    patch_content=patch_content,
                    base_commit=resolved_base_commit,
                    secret_key=args.secret_key,
                    private_key_pem=signing_key_pem,
                    signer_identity=args.signer_identity,
                )
            stmt = build_in_toto_statement(cert_obj, result, patch_content=patch_content)
            if signing_key_pem:
                env = build_dsse_envelope(stmt, signing_key_pem, key_id=args.signer_identity)
                in_toto_out.write_text(json.dumps(env, indent=2), encoding="utf-8")
            else:
                in_toto_out.write_text(json.dumps(stmt, indent=2), encoding="utf-8")
            if not args.json:
                sys.stdout.write(f"patchproof: in-toto attestation written to {in_toto_out}\n")
        except Exception as err:
            sys.stderr.write(f"patchproof: error: failed to write in-toto attestation: {err}\n")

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

    if args.json:
        sys.stdout.write(
            format_json_report(
                result,
                patch_content=patch_content,
                sbfl_algorithm=args.sbfl_algorithm,
            )
            + "\n"
        )
    else:
        sys.stdout.write(format_terminal_report(result, verbose=args.verbose) + "\n")

    return VERDICT_EXIT_CODES.get(result.verdict, ExitCode.CLI_ERROR)
