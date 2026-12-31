"""Discover repositories and prepare read-only onboarding plans."""

import argparse
import json
import subprocess
import tomllib
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from urllib.parse import quote

from forge_ci.github_tools import capture
from forge_ci.onboarding_policy import resolve
from forge_ci.registry import valid_repository
from forge_release.registry import validate_roots


def discover(root: Path, owner: str) -> list[dict[str, Any]]:
    """List accessible repositories without modifying GitHub."""
    if not valid_repository(f"{owner}/example"):
        raise ValueError("Invalid GitHub owner")
    result = json.loads(
        capture(
            root,
            "gh",
            "repo",
            "list",
            owner,
            "--limit",
            "1000",
            "--json",
            "nameWithOwner,defaultBranchRef,isArchived,isFork",
        )
    )
    if not isinstance(result, list):
        raise TypeError("Invalid repository discovery response")
    return [entry for entry in result if not entry["isArchived"] and not entry["isFork"]]


def inspect(
    root: Path, repository: str, *, branch: str | None = None, language_override: str | None = None
) -> dict[str, Any]:
    """Inspect remote metadata and root files without executing consumer code."""
    if not valid_repository(repository):
        raise ValueError("Expected owner/repository")
    metadata = json.loads(capture(root, "gh", "api", f"repos/{repository}"))
    selected_branch = metadata["default_branch"] if branch is None else branch
    revision = capture(
        root,
        "gh",
        "api",
        f"repos/{repository}/branches/{quote(selected_branch, safe='')}",
        "--jq",
        ".commit.sha",
    )
    files = json.loads(capture(root, "gh", "api", f"repos/{repository}/contents?ref={revision}"))
    names = {entry["name"] for entry in files}
    python = "pyproject.toml" in names
    tree = json.loads(
        capture(root, "gh", "api", f"repos/{repository}/git/trees/{revision}?recursive=1")
    )
    if tree.get("truncated"):
        raise ValueError("Repository tree truncated; inspect language manually")
    paths = {entry["path"] for entry in tree["tree"] if entry["type"] == "blob"}
    cmake = sorted(path for path in paths if Path(path).name == "CMakeLists.txt")
    manifest = python
    python = python or any(
        Path(path).suffix in {".py", ".pyi"}
        and Path(path).parts[0] not in {"ci", "tests", "scripts"}
        for path in paths
    )
    native = bool(cmake)
    cpp = any(Path(path).suffix.lower() in {".cc", ".cpp", ".cxx"} for path in paths)
    language = (
        "mixed"
        if python and native
        else "python"
        if python
        else ("cpp" if cpp else "c")
        if native
        else "unknown"
    )
    config = {}
    if "forge-ci.toml" in names:
        config = tomllib.loads(capture(
            root, "gh", "api", f"repos/{repository}/contents/forge-ci.toml?ref={revision}",
            "-H", "Accept: application/vnd.github.raw+json",
        ))
    if language_override is not None:
        config["language"] = language_override
    extras: list[str] = []
    if manifest and config.get("language", language) not in ("c", "cpp"):
        project_text = capture(
            root,
            "gh",
            "api",
            f"repos/{repository}/contents/pyproject.toml?ref={revision}",
            "-H",
            "Accept: application/vnd.github.raw+json",
        )
        project = tomllib.loads(project_text).get("project", {})
        declared = project.get("optional-dependencies", {})
        extras = sorted(name for name in ("dev", "quality") if name in declared)
    workflows = sorted(
        path for path in paths
        if Path(path).parent == Path(".github/workflows") and path.endswith((".yml", ".yaml"))
    )
    plan: dict[str, Any] = {
        "workflows": workflows,
        "quality_extras": extras,
        "profile": "application"
        if python and not manifest and not any(path.endswith("/__init__.py") for path in paths)
        else "library",
        "repository": repository,
        "branch": selected_branch,
        "revision": revision,
        "language": language,
        "cmake_projects": cmake,
        "existing_files": sorted(paths & {"forge-ci.toml", "Doxyfile"}),
        "existing_configuration": "forge-ci.toml" in names,
        "existing_workflows": bool(workflows),
        "private": metadata["private"],
        "actions": [
            "Verify credential permissions and SSH access",
            "Review repository policy and dependency extras",
            "Preserve existing configuration and workflows",
            "Enroll registry and provision pinned tooling",
            "Certify exact revision",
        ],
        "certified": False,
    }

    resolve(plan, config)
    plan["needs_manifest"] = plan["language"] in ("python", "mixed") and not manifest
    if plan["language"] in ("c", "cpp"):
        plan.update(needs_manifest=False, quality_extras=[])
    return plan


def main(arguments: list[str], *, root: Path) -> int:
    """Expose read-only discovery and onboarding planning."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    repositories = sub.add_parser("repositories")
    repositories.add_argument("operation", choices=("discover", "list", "audit"))
    repositories.add_argument("--owner")
    repositories.add_argument("--registry", type=Path, default=root / "repositories.toml")
    onboard = sub.add_parser("onboard")
    onboard.add_argument("repository")
    onboard.add_argument("--branch", help="Inspect a named branch instead of the default branch")
    modes = onboard.add_mutually_exclusive_group(required=True)
    modes.add_argument("--dry-run", action="store_true")
    modes.add_argument(
        "--preflight",
        action="store_true",
        help="Post a separate credential probe status",
    )
    modes.add_argument("--apply", action="store_true", help="Prepare a local registry proposal")
    onboard.add_argument(
        "--checkout", type=Path, help="Apply templates to a local consumer checkout"
    )
    onboard.add_argument(
        "--use-gh-auth", action="store_true", help="Probe developer CLI credentials"
    )
    onboard.add_argument(
        "--assessment-checkout",
        type=Path,
        help="Assess an existing checkout without enrollment",
    )
    onboard.add_argument("--offline", type=Path)
    onboard.add_argument("--distribution")
    onboard.add_argument("--version")
    onboard.add_argument("--manifest-sha256")
    onboard.add_argument("--language", choices=("python", "c", "cpp", "mixed"))
    onboard.add_argument("--module-root", action="append")
    onboard.add_argument("--native-root", action="append")
    onboard.add_argument("--cmake-directory")
    onboard.add_argument("--docs", choices=("interfaces", "docstrings"))
    args = parser.parse_args(arguments)
    try:
        if args.action == "onboard":
            if args.use_gh_auth and not args.preflight:
                raise ValueError("--use-gh-auth requires --preflight")
            result = inspect(
                root, args.repository, branch=args.branch, language_override=args.language
            )
            if args.module_root:
                result["module_roots"] = validate_roots(args.module_root)
            if args.native_root:
                result["native_roots"] = validate_roots(args.native_root, allow_dot=True)
            if args.cmake_directory:
                result["cmake_directory"] = validate_roots([args.cmake_directory], allow_dot=True)[0]
            modules = result.get("module_roots", [])
            native = result.get("native_roots", [])
            pure_native = result["language"] in ("c", "cpp")
            if pure_native:
                result.update(needs_manifest=False, quality_extras=[])
            args.module_root = next(iter(native if pure_native else modules), None)
            requested_docs = args.docs
            args.docs = args.docs or result.get("docs") or ("interfaces" if pure_native or modules else None)
            result["docs"] = args.docs
            if args.assessment_checkout:
                from forge_ci.onboarding_assessment import assess

                result["standards_assessment"] = assess(
                    args.assessment_checkout,
                    module_roots=modules,
                    docs=requested_docs,
                )
            if args.distribution or args.version:
                from forge_ci.onboarding_templates import consumer_files

                if not all((args.distribution, args.version, args.module_root, args.docs)):
                    raise ValueError(
                        "Templates require distribution, version, module root and docs"
                    )
                result["proposed_files"] = consumer_files(
                    args.module_root,
                    args.docs,
                    args.distribution,
                    args.version,
                    manifest=args.manifest_sha256 or "",
                    language=result["language"],
                    quality_extras=result["quality_extras"],
                    native_roots=native,
                    module_roots=modules,
                    cmake_directory=result["cmake_directory"],
                )
                if result.get("existing_workflows"):
                    result["proposed_files"].pop(".github/workflows/forge-quality.yml", None)
                if result.get("needs_manifest"):
                    from forge_ci.consumer_policy import minimal_manifest

                    files = result["proposed_files"]
                    files["pyproject.toml"] = minimal_manifest(
                        Path(args.repository), modules, result["profile"]
                    )
                    if result["profile"] == "application":
                        from forge_ci.consumer_policy import render_policy

                        settings = tomllib.loads(files["forge-ci.toml"])
                        settings["profile"] = "application"
                        settings["quality"]["stages"].remove("build")
                        files["forge-ci.toml"] = render_policy(settings)
                for name in result.get("existing_files", []):
                    result["proposed_files"].pop(name, None)
                result["template_warning"] = "Review existing files before installation"
            if args.checkout:
                from forge_ci.onboarding_adoption import adopt

                if not args.manifest_sha256 or "proposed_files" not in result:
                    raise ValueError("Checkout adoption requires independently trusted release pins")
                if not args.apply:
                    result["adoption"] = adopt(
                        args.checkout, args.repository, result["revision"],
                        result["proposed_files"], offline=args.offline,
                    )
            if args.apply:
                from forge_ci.github_tools import repository
                from forge_ci.onboarding_enrollment import enroll
                from forge_ci.onboarding_preflight import preflight

                if repository(root).split("/")[0].lower() != args.repository.split("/")[0].lower():
                    raise ValueError("Consumer must belong to the registry owner")
                if (
                    result["language"] not in {"python", "c", "cpp", "mixed"}
                    or not args.module_root
                    or not args.docs
                ):
                    raise ValueError(
                        "Enrollment requires a supported language, --module-root and --docs"
                    )
                checks = preflight(root, args.repository, result["revision"])
                if not all(checks.values()):
                    raise ValueError(f"Credential preflight failed: {checks}")
                with ExitStack() as transaction:
                    if args.checkout:
                        result["adoption"] = adopt(
                            args.checkout, args.repository, result["revision"],
                            result["proposed_files"], transaction=transaction, offline=args.offline,
                        )
                        result["release_verified"] = True
                        result["created_files"] = [
                            key for key, state in result["adoption"].items() if state == "created"
                        ]
                    result["proposal_created"] = enroll(
                        root / "repositories.toml",
                        args.repository,
                        result["branch"],
                        args.module_root,
                        args.docs,
                        language=result["language"],
                        quality_extras=result["quality_extras"],
                        module_roots=modules,
                        native_roots=native,
                        validation_only=args.branch is not None,
                    )
                    result["proposal"] = "repositories.toml.onboarding"
                    transaction.pop_all()
            if args.preflight:
                from forge_ci.onboarding_preflight import preflight

                diagnostics: dict[str, str] = {}
                checks = preflight(
                    root,
                    args.repository,
                    result["revision"],
                    use_gh_auth=args.use_gh_auth,
                    diagnostics=diagnostics,
                )
                result["credential_source"] = "developer" if args.use_gh_auth else "quality-token"
                result["preflight"] = checks
                result["preflight_diagnostics"] = diagnostics
                print(json.dumps(result, indent=2, sort_keys=True))
                return int(not all(checks.values()))
        elif args.operation == "discover":
            if not args.owner:
                parser.error("discover requires --owner")
            print(json.dumps(discover(root, args.owner), indent=2, sort_keys=True))
            return 0
        elif args.operation == "audit":
            from forge_ci.registry_audit import audit

            findings = audit(args.registry)
            print(json.dumps(findings, indent=2, sort_keys=True))
            return int(bool(findings))
        else:
            with args.registry.open("rb") as stream:
                result = tomllib.load(stream)["repositories"]
        print(json.dumps(result, indent=2, sort_keys=True))
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as exc:
        parser.error(str(exc))
    return 0
