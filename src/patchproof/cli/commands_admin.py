"""Administrative and security subcommand handlers for PatchProof CLI."""

from __future__ import annotations

import json
import os
import pathlib
import re
import sys
from argparse import Namespace
from types import ModuleType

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
from patchproof.exceptions import GitRepositoryError
from patchproof.reporting.certificate import ProofCertificate, verify_certificate
from patchproof.reporting.in_toto import verify_dsse_envelope
from patchproof.reporting.trust_store import TrustStore
from patchproof.sandbox.setup_runner import DEFAULT_RUNNER_TAG, build_runner_from_repo


def handle_setup_runner(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof setup-runner`."""
    if args.from_repo:
        target_repo = pathlib.Path(args.from_repo).resolve()
        res_code, _assigned_tag = build_runner_from_repo(
            repo_path=target_repo,
            image_tag=args.tag if args.tag != DEFAULT_RUNNER_TAG else None,
            no_cache=args.no_cache,
            quiet=args.quiet,
        )
        return int(cli_mod.ExitCode.ACCEPTED if res_code == 0 else cli_mod.ExitCode.CLI_ERROR)

    dockerfile = pathlib.Path(args.dockerfile) if args.dockerfile else None
    res_code = cli_mod.build_runner_image(
        image_tag=args.tag,
        dockerfile_path=dockerfile,
        no_cache=args.no_cache,
        quiet=args.quiet,
    )
    return int(cli_mod.ExitCode.ACCEPTED if res_code == 0 else cli_mod.ExitCode.CLI_ERROR)


def handle_doctor(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof doctor`."""
    doctor = cli_mod.SystemDoctor(timeout_seconds=args.timeout)
    if getattr(args, "fix", False):
        if getattr(args, "dry_run", False):
            sys.stdout.write("patchproof: [dry-run] skipping automatic remediation (--fix)\n")
        else:
            sys.stdout.write("patchproof: attempting automatic remediation...\n")
            fix_actions = doctor.auto_remediate(image_tag=args.image)
            for act in fix_actions:
                sys.stdout.write(f"  * {act}\n")
            sys.stdout.write("\n")
    results = doctor.run_all_checks(image_tag=args.image)
    sys.stdout.write(doctor.format_report(results, json_output=args.json) + "\n")
    return int(
        cli_mod.ExitCode.ACCEPTED if all(r.passed for r in results) else cli_mod.ExitCode.REJECTED
    )


def handle_install_hooks(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof install-hooks`."""
    repo_path = pathlib.Path(args.repo).resolve()
    try:
        hook_file = cli_mod.install_pre_commit_hook(repo_path)
        sys.stdout.write(f"patchproof: pre-commit hook installed successfully at {hook_file}\n")
        return int(cli_mod.ExitCode.ACCEPTED)
    except GitRepositoryError as err:
        sys.stderr.write(f"patchproof: error: {err}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)


def handle_mcp(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof mcp`."""
    del args
    server = cli_mod.MCPServer()
    server.run_stdio()
    return int(cli_mod.ExitCode.ACCEPTED)


def handle_init_agent(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof init-agent`."""
    target_repo = pathlib.Path(args.repo).resolve()
    if not target_repo.is_dir():
        sys.stderr.write(f"patchproof: error: target directory not found: {args.repo}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)

    if getattr(args, "dry_run", False):
        sys.stdout.write(
            f"patchproof: [dry-run] would initialize '{args.agent}' agent config "
            f"in {target_repo} (force={args.force})\n"
        )
        return int(cli_mod.ExitCode.ACCEPTED)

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
    return int(cli_mod.ExitCode.ACCEPTED)


def handle_keygen(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof keygen`."""
    key_name = str(args.name)
    if (
        not key_name
        or key_name in (".", "..")
        or not re.fullmatch(r"[A-Za-z0-9._-]+", key_name)
    ):
        sys.stderr.write(
            f"patchproof: error: invalid key name '{key_name}' "
            "(use only letters, digits, '.', '_', '-')\n"
        )
        return int(cli_mod.ExitCode.CLI_ERROR)

    out_dir = pathlib.Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    priv_path = out_dir / f"{key_name}.pem"
    pub_path = out_dir / f"{key_name}.pub"
    from patchproof.reporting.asymmetric import generate_ed25519_keypair

    priv_pem, pub_pem = generate_ed25519_keypair()
    priv_path.write_text(priv_pem, encoding="utf-8")
    try:
        os.chmod(priv_path, 0o600)
    except OSError:
        pass
    pub_path.write_text(pub_pem, encoding="utf-8")
    sys.stdout.write(
        f"patchproof: Generated Ed25519 keypair:\n"
        f"  Private key: {priv_path}\n"
        f"  Public key:  {pub_path}\n"
    )
    return int(cli_mod.ExitCode.ACCEPTED)


def handle_explain(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof explain`."""
    cert_path = pathlib.Path(args.certificate)
    if not cert_path.is_file():
        sys.stderr.write(f"patchproof: error: certificate file not found: {args.certificate}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)
    try:
        cert_data = json.loads(cert_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        sys.stderr.write(f"patchproof: error: invalid certificate JSON: {err}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)
    if not isinstance(cert_data, dict):
        sys.stderr.write("patchproof: error: certificate JSON must be an object\n")
        return int(cli_mod.ExitCode.CLI_ERROR)
    if args.json:
        sys.stdout.write(json.dumps(cert_data, indent=2) + "\n")
    else:
        from patchproof.reporting.certificate import explain_certificate

        sys.stdout.write(explain_certificate(cert_data) + "\n")
    return int(cli_mod.ExitCode.ACCEPTED)


def handle_trust(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof trust`."""
    store = TrustStore(args.store)
    if args.trust_action == "add":
        pub_path = pathlib.Path(args.public_key)
        if not pub_path.is_file():
            sys.stderr.write(f"patchproof: error: public key file not found: {args.public_key}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)
        try:
            pem = pub_path.read_text(encoding="utf-8")
            record = store.add_key(
                signer_identity=args.identity,
                public_key_pem=pem,
                key_id=args.key_id,
            )
        except Exception as err:
            sys.stderr.write(f"patchproof: error: {err}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)
        sys.stdout.write(
            f"patchproof: added trusted key '{record.key_id}' for '{record.signer_identity}'\n"
        )
        return int(cli_mod.ExitCode.ACCEPTED)

    if args.trust_action == "list":
        try:
            keys = store.list_keys(include_revoked=args.all)
        except Exception as err:
            sys.stderr.write(f"patchproof: error: {err}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)
        if args.json:
            sys.stdout.write(json.dumps([k.model_dump() for k in keys], indent=2) + "\n")
        elif not keys:
            sys.stdout.write("patchproof: trust store is empty.\n")
        else:
            for k in keys:
                status = "REVOKED" if k.revoked else "ACTIVE"
                sys.stdout.write(
                    f"  [{status}] {k.key_id} | {k.signer_identity} | "
                    f"sha256:{k.fingerprint_sha256[:16]}...\n"
                )
        return int(cli_mod.ExitCode.ACCEPTED)

    if args.trust_action == "revoke":
        try:
            revoked = store.revoke_key(args.key_id)
        except Exception as err:
            sys.stderr.write(f"patchproof: error: {err}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)
        if revoked:
            sys.stdout.write(f"patchproof: revoked trusted key '{args.key_id}'\n")
            return int(cli_mod.ExitCode.ACCEPTED)
        sys.stderr.write(f"patchproof: error: key ID not found: {args.key_id}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)

    if args.trust_action == "remove":
        try:
            removed = store.remove_key(args.key_id)
        except Exception as err:
            sys.stderr.write(f"patchproof: error: {err}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)
        if removed:
            sys.stdout.write(f"patchproof: removed trusted key '{args.key_id}'\n")
            return int(cli_mod.ExitCode.ACCEPTED)
        sys.stderr.write(f"patchproof: error: key ID not found: {args.key_id}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)

    return int(cli_mod.ExitCode.CLI_ERROR)


def handle_verify_cert(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof verify-cert`."""
    cert_path = pathlib.Path(args.certificate)
    if not cert_path.is_file():
        sys.stderr.write(f"patchproof: error: certificate file not found: {args.certificate}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)
    try:
        cert_data = json.loads(cert_path.read_text(encoding="utf-8"))
        cert = ProofCertificate(**cert_data)
    except Exception as err:
        sys.stderr.write(f"patchproof: error: invalid certificate format: {err}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)

    pub_key_pem = None
    if args.public_key:
        pub_path = pathlib.Path(args.public_key)
        if not pub_path.is_file():
            sys.stderr.write(f"patchproof: error: public key file not found: {args.public_key}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)
        try:
            pub_key_pem = pub_path.read_text(encoding="utf-8")
        except OSError as err:
            sys.stderr.write(f"patchproof: error: failed to read public key: {err}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)

    if pub_key_pem is None and getattr(args, "trust_store", None):
        try:
            matched_key = TrustStore(args.trust_store).verify_certificate(cert)
        except Exception as err:
            sys.stderr.write(f"patchproof: error: failed to read trust store: {err}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)
        if matched_key is not None:
            sys.stdout.write(
                f"patchproof: Proof-of-Patch certificate verified valid via trusted key "
                f"'{matched_key.key_id}' ({matched_key.signer_identity}).\n"
            )
            return int(cli_mod.ExitCode.ACCEPTED)
        sys.stderr.write("patchproof: error: certificate validation failed against trust store\n")
        return int(cli_mod.ExitCode.REJECTED)

    if verify_certificate(cert, secret_key=args.secret_key, public_key_pem=pub_key_pem):
        sys.stdout.write("patchproof: Proof-of-Patch certificate verified valid and untampered.\n")
        return int(cli_mod.ExitCode.ACCEPTED)

    sys.stderr.write(
        "patchproof: error: certificate validation failed (invalid signature or tampered content)\n"
    )
    return int(cli_mod.ExitCode.REJECTED)


def handle_verify_attestation(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof verify-attestation`."""
    attest_path = pathlib.Path(args.attestation)
    if not attest_path.is_file():
        sys.stderr.write(f"patchproof: error: attestation file not found: {args.attestation}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)
    try:
        envelope_data = json.loads(attest_path.read_text(encoding="utf-8"))
    except Exception as err:
        sys.stderr.write(f"patchproof: error: invalid attestation JSON: {err}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)

    if args.public_key:
        pub_path = pathlib.Path(args.public_key)
        if not pub_path.is_file():
            sys.stderr.write(f"patchproof: error: public key file not found: {args.public_key}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)
        try:
            pub_key_pem = pub_path.read_text(encoding="utf-8")
        except OSError as err:
            sys.stderr.write(f"patchproof: error: failed to read public key: {err}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)
        if verify_dsse_envelope(envelope_data, public_key_pem=pub_key_pem):
            sys.stdout.write(
                "patchproof: in-toto DSSE attestation verified valid and untampered.\n"
            )
            return int(cli_mod.ExitCode.ACCEPTED)
        sys.stderr.write(
            "patchproof: error: attestation signature verification failed "
            "(tampered content or invalid key)\n"
        )
        return int(cli_mod.ExitCode.REJECTED)

    if getattr(args, "trust_store", None):
        try:
            matched_key = TrustStore(args.trust_store).verify_dsse_envelope(envelope_data)
        except Exception as err:
            sys.stderr.write(f"patchproof: error: failed to read trust store: {err}\n")
            return int(cli_mod.ExitCode.CLI_ERROR)
        if matched_key is not None:
            sys.stdout.write(
                f"patchproof: in-toto DSSE attestation verified valid via trusted key "
                f"'{matched_key.key_id}' ({matched_key.signer_identity}).\n"
            )
            return int(cli_mod.ExitCode.ACCEPTED)
        sys.stderr.write(
            "patchproof: error: attestation signature verification failed against trust store\n"
        )
        return int(cli_mod.ExitCode.REJECTED)

    sys.stderr.write("patchproof: error: must specify --public-key or --trust-store\n")
    return int(cli_mod.ExitCode.CLI_ERROR)


def handle_eval_benchmark(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof eval-benchmark`."""
    preds_path = pathlib.Path(args.predictions)
    if not preds_path.is_file():
        sys.stderr.write(f"patchproof: error: predictions file not found: {args.predictions}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)
    try:
        preds_data = json.loads(preds_path.read_text(encoding="utf-8"))
        if not isinstance(preds_data, list):
            sys.stderr.write("patchproof: error: predictions file must contain a JSON list\n")
            return int(cli_mod.ExitCode.CLI_ERROR)
    except Exception as err:
        sys.stderr.write(f"patchproof: error: failed to parse predictions JSON: {err}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)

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
    return int(
        cli_mod.ExitCode.ACCEPTED if bench_report.tampered_count == 0 else cli_mod.ExitCode.REJECTED
    )


def handle_mutate(args: Namespace, cli_mod: ModuleType) -> int:
    """Handle `patchproof mutate`."""
    target_file = pathlib.Path(args.file)
    if not target_file.is_file():
        sys.stderr.write(f"patchproof: error: target file not found: {args.file}\n")
        return int(cli_mod.ExitCode.CLI_ERROR)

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
        sys.stdout.write(f"patchproof: generated {len(mutants)} AST mutants for {target_file}:\n")
        for m in mutants:
            sys.stdout.write(f"  [{m.id}] {m.description}\n")
    return int(cli_mod.ExitCode.ACCEPTED)
