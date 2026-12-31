"""Plan and approve local release candidate metadata changes."""

import argparse
import json
import re
import subprocess
import tomllib
from pathlib import Path

from forge_core.ecosystem import Record, profile
from forge_release.contracts import FILENAME, local_file, validate
from forge_release.discovery import BUILTIN, resolve
from forge_release.evidence import fingerprint, latest, record
from forge_release.operations import approval


def select_version(current: str, bump: str | None, explicit: str | None) -> str:
    """Resolve a strictly increasing stable semantic version."""
    from forge_release.cli import version_tuple

    old = version_tuple(current)
    if bool(bump) == bool(explicit):
        raise ValueError("Select exactly one of --bump or --version")
    if explicit:
        if version_tuple(explicit) <= old:
            raise ValueError("Candidate version must exceed current metadata")
        return explicit
    parts = list(old)
    index = ("major", "minor", "patch").index(bump or "")
    parts[index] += 1
    parts[index + 1 :] = [0] * (2 - index)
    return ".".join(map(str, parts))


def git(root: Path, *args: str) -> str:
    """Execute a bounded Git command and normalize command failures."""
    try:
        return subprocess.check_output(["git", *args], cwd=root, text=True, timeout=30).strip()
    except subprocess.SubprocessError as exc:
        raise ValueError(f"Git candidate check failed: {args[0]}") from exc


def remote_candidate(
    root: Path,
    branch: str,
    tags: tuple[str, ...],
    revision: str,
    source: str = "",
    target: str = "",
) -> str:
    """Bind remote source, destination and integration base without fetching."""
    if "origin" not in git(root, "remote").splitlines():
        if source:
            raise ValueError("Missing contract origin")
        return "local-only"
    heads = {name for name in (branch, source, target) if name}
    refs = git(
        root,
        "ls-remote",
        "--refs",
        "origin",
        *(f"refs/heads/{name}" for name in sorted(heads)),
        *(f"refs/tags/{tag}" for tag in tags),
    )
    seen = set()
    for line in refs.splitlines():
        sha, ref = line.split()
        if ref.startswith("refs/tags/"):
            raise ValueError("Candidate tag already exists remotely")
        name = ref.removeprefix("refs/heads/")
        seen.add(name)
        if not re.fullmatch("[a-f0-9]{40}", sha) or (name in {branch, source} and sha != revision):
            raise ValueError("Remote candidate branch differs from source revision")
    if source and not {source, target} <= seen:
        raise ValueError("Missing remote source or target")
    return refs


def update_version(original: str, key: str, current: str, version: str) -> str:
    """Preserve comments and unrelated values, including identical version strings."""
    if not key:
        if original.strip() == current:
            return original.replace(current, version, 1)
    else:
        expected = tomllib.loads(original)
        parts = key.split(".")
        node = expected
        for part in parts[:-1]:
            node = node[part]
        node[parts[-1]] = version
        for match in re.finditer(re.escape(current), original):
            updated = original[: match.start()] + version + original[match.end() :]
            try:
                if tomllib.loads(updated) == expected:
                    return updated
            except tomllib.TOMLDecodeError:
                continue
    raise ValueError("Cannot uniquely update canonical version")


def prepare_candidate(args: argparse.Namespace, root: Path, *, publish: bool = False) -> Record:
    """Approve candidate metadata preparation and optional publication."""
    if git(root, "status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Candidate preparation requires a clean working tree")
    branch = git(root, "branch", "--show-current")
    local = root / FILENAME
    context = None
    tags: tuple[str, ...]
    selected = getattr(args, "candidate_branch", None)
    origin = (
        git(root, "remote", "get-url", "origin")
        if "origin" in git(root, "remote").splitlines()
        else ""
    )
    if local.exists() or local.is_symlink() or "github.com" in origin.lower() or args.repository:
        context = resolve(root, args.profile, args.repository)
        context.require_enrollment()
        context.verify_files(root)
        args.repository = context.repository
    if context and context.contract_source != BUILTIN:
        contract = context.contract
        metadata = contract["version"]
        manifest = local_file(root, metadata["path"])
        key = metadata.get("key", "")
        current = context.version
        version = select_version(current, args.bump, args.version)
        validate(root, contract, context.repository, proposed=version)
        base = contract["target"]
        choices = {item.replace("{version}", version) for item in contract["source_branches"]} - {
            base
        }
        expected = selected or (
            branch if branch in choices else next(iter(choices)) if len(choices) == 1 else ""
        )
        if expected not in choices:
            raise ValueError(f"Select an eligible --candidate-branch from {sorted(choices)}")
        tags = (contract["tag"].replace("{version}", version),)
    else:
        manifest = local_file(root, "pyproject.toml")
        key = "project.version"
        current = tomllib.loads(manifest.read_text(encoding="utf-8"))["project"]["version"]
        version = select_version(current, args.bump, args.version)
        rules = (context.policy if context else profile(args.profile)).get("policy", {})
        prefix = rules.get("release_branch_prefix", "release/")
        base = rules.get("branch", "main")
        if not isinstance(prefix, str) or not prefix or not prefix.endswith("/"):
            raise ValueError("Invalid release branch prefix")
        expected = f"{prefix}{version}"
        if selected and selected != expected:
            raise ValueError(f"Expected candidate branch {expected}")
        tags = (f"v{version}", version)
    original = manifest.read_bytes().decode("utf-8")
    git(root, "check-ref-format", "--branch", expected)
    if branch not in {base, expected} and not (
        context and context.contract_source != BUILTIN and context.eligible
    ):
        raise ValueError(f"Switch to {base} or {expected} before preparing")
    if expected == base:
        raise ValueError("Cannot prepare directly on the integration target")
    if branch != expected and git(root, "branch", "--list", expected):
        raise ValueError(f"Existing candidate branch {expected}; switch to it first")
    if git(root, "tag", "--list", *tags):
        raise ValueError("Candidate tag already exists locally")
    revision = git(root, "rev-parse", "HEAD")
    if args.revision and args.revision != revision:
        raise ValueError("Candidate revision differs from checkout")
    if args.branch and args.branch != branch:
        raise ValueError("Candidate branch differs from checkout")

    def remote_state() -> str:
        return remote_candidate(
            root, expected, tags, revision, branch if context else "", base if context else ""
        )

    target_revision = ""
    if context:
        from forge_release.ancestry import reconcile

        target_revision = reconcile(root, args, context)
    remote = remote_state()
    if context and f"{target_revision}\trefs/heads/{base}" not in remote.splitlines():
        raise ValueError("Integration target moved during candidate planning")
    updated = update_version(original, key, current, version)
    artifacts = {manifest: (original, updated)}
    shared = root / "forge_ci/consumer-manifest.json"
    if (context is None or context.contract_source == BUILTIN) and shared.exists():
        if shared.is_symlink() or shared.parent.is_symlink():
            raise ValueError("Unsafe shared manifest")
        previous = shared.read_bytes().decode("utf-8")
        data = json.loads(previous)
        if data.get("release") != current:
            raise ValueError("Shared manifest release differs from project metadata")
        data["release"] = version
        artifacts[shared] = (previous, json.dumps(data, indent=2, sort_keys=True) + "\n")
    plan: Record = {
        "branch": expected,
        "source_branch": branch,
        "remote": remote,
        "revision": revision,
        "current_version": current,
        "version": version,
        "metadata": [str(path.relative_to(root)) for path in artifacts],
        "metadata_changes": {
            str(path.relative_to(root)): {"before": before, "after": after}
            for path, (before, after) in artifacts.items()
        },
        "metadata_digest": fingerprint(
            {str(path.relative_to(root)): list(contents) for path, contents in artifacts.items()}
        ),
    }
    if publish and (context is None or remote == "local-only"):
        raise ValueError("Candidate publication requires an enrolled remote repository")
    plan.update(
        tag=tags[0],
        target=base,
        operation="prepare-and-publish" if publish else "prepare-local",
    )
    if context:
        plan.update(
            profile=context.profile_name,
            repository=context.repository,
            contract_digest=context.contract_digest,
            policy_fingerprint=context.policy_fingerprint,
        )
    approval(args, plan)
    if context:
        context.recheck(root)
    if (
        git(root, "status", "--porcelain", "--untracked-files=all")
        or git(root, "rev-parse", "HEAD") != revision
        or git(root, "branch", "--show-current") != branch
    ):
        raise ValueError("Checkout changed during candidate preparation")
    if remote_state() != remote or git(root, "tag", "--list", *tags):
        raise ValueError("Remote candidate changed after approval")
    if publish:
        record(
            "candidate-publication", f"{args.repository}@{version}", dict(plan, state="authorized")
        )
    if branch != expected:
        git(root, "switch", "-c", expected)
    try:
        for path, (_, content) in artifacts.items():
            path.write_text(content, encoding="utf-8")
    except OSError:
        for path, (content, _) in artifacts.items():
            if not path.exists() or path.read_bytes() != content.encode("utf-8"):
                path.write_text(content, encoding="utf-8")
        if branch != expected:
            git(root, "switch", branch)
            git(root, "branch", "-d", expected)
        raise
    if publish:
        paths = [str(path.relative_to(root)) for path in artifacts]
        for path, (_, content) in artifacts.items():
            if path.read_bytes() != content.encode("utf-8"):
                raise ValueError("Candidate metadata changed before commit")
        if remote_state() != remote:
            raise ValueError("Remote candidate changed before commit")
        git(root, "add", "--", *paths)
        git(root, "commit", "--only", "-m", f"Prepare release {version} [skip ci]", "--", *paths)
        candidate = git(root, "rev-parse", "HEAD")
        verify_candidate_commit(root, plan, candidate)
        if remote_state() != remote:
            raise ValueError("Remote candidate changed before publication")
        scope = f"{args.repository}@{version}"
        receipt = dict(plan, candidate_revision=candidate)
        record("candidate-publication", scope, dict(receipt, state="committed"))
        publish_candidate(root, receipt)
        record("candidate-publication", scope, dict(receipt, state="published"))
        return dict(plan, state="published", candidate_revision=candidate)
    return dict(plan, state="prepared")


def publish_candidate(root: Path, receipt: Record) -> None:
    """Publish only the authorized revision against the recorded remote lease."""
    ref = f"refs/heads/{receipt['branch']}"
    candidate = receipt["candidate_revision"]
    remote = receipt["remote"]
    lease = (
        receipt["revision"]
        if any(line.endswith(f"\t{ref}") for line in remote.splitlines())
        else ""
    )
    git(root, "push", f"--force-with-lease={ref}:{lease}", "origin", f"{candidate}:{ref}")
    if git(root, "ls-remote", "--refs", "origin", ref) != f"{candidate}\t{ref}":
        raise ValueError("Candidate publication could not be verified")


def verify_candidate_commit(root: Path, plan: Record, candidate: str) -> None:
    """Verify the exact authorized parent, branch and metadata blobs."""
    if (
        git(root, "status", "--porcelain", "--untracked-files=all")
        or git(root, "branch", "--show-current") != plan["branch"]
        or git(root, "rev-list", "--parents", "-n", "1", candidate)
        != f"{candidate} {plan['revision']}"
    ):
        raise ValueError("Interrupted candidate preparation requires checkout reconciliation")
    changed = git(root, "diff-tree", "--no-commit-id", "--name-only", "-r", candidate)
    if set(changed.splitlines()) != set(plan["metadata"]):
        raise ValueError("Interrupted candidate contains unexpected changes")
    for path, contents in plan["metadata_changes"].items():
        for revision, key in ((plan["revision"], "before"), (candidate, "after")):
            committed = subprocess.check_output(
                ["git", "show", f"{revision}:{path}"], cwd=root, timeout=30
            )
            if committed != contents[key].encode("utf-8"):
                raise ValueError("Interrupted candidate metadata differs from approval")


def recover_candidate(root: Path, repository: str, version: str) -> None:
    """Reconcile an authenticated candidate publication without replaying preparation."""
    scope = f"{repository}@{version}"
    receipt = latest("candidate-publication", scope, authenticated_only=True)
    if receipt.get("state") == "authorized":
        candidate = git(root, "rev-parse", "HEAD")
        if candidate == receipt["revision"]:
            context = resolve(root, receipt["profile"], repository)
            context.require_enrollment()
            current_branch = git(root, "branch", "--show-current")
            if (
                context.policy_fingerprint != receipt["policy_fingerprint"]
                or context.contract_digest != receipt["contract_digest"]
                or current_branch not in {receipt["source_branch"], receipt["branch"]}
            ):
                raise ValueError(
                    "Interrupted candidate preparation requires checkout reconciliation"
                )
            paths = receipt["metadata"]
            changed = set(git(root, "diff", "--name-only", "HEAD").splitlines())
            untracked = git(root, "ls-files", "--others", "--exclude-standard")
            if untracked or not changed <= set(paths):
                raise ValueError("Interrupted candidate contains unrelated changes")
            for path, contents in receipt["metadata_changes"].items():
                artifact = local_file(root, path)
                if artifact.read_bytes() not in {
                    contents["before"].encode("utf-8"),
                    contents["after"].encode("utf-8"),
                }:
                    raise ValueError("Interrupted candidate metadata differs from approval")
            tags = (
                (receipt["tag"], version)
                if context.contract_source == BUILTIN
                else (receipt["tag"],)
            )
            remote = remote_candidate(
                root,
                receipt["branch"],
                tags,
                candidate,
                receipt["source_branch"],
                receipt["target"],
            )
            if remote != receipt["remote"] or git(root, "tag", "--list", *tags):
                raise ValueError("Candidate recovery remote state changed")
            if current_branch != receipt["branch"]:
                if git(root, "status", "--porcelain", "--untracked-files=all"):
                    raise ValueError("Original checkout changed before candidate branch creation")
                git(root, "switch", "-c", receipt["branch"])
            for path, contents in receipt["metadata_changes"].items():
                local_file(root, path).write_text(contents["after"], encoding="utf-8")
            git(root, "add", "--", *paths)
            git(
                root, "commit", "--only", "-m", f"Prepare release {version} [skip ci]", "--", *paths
            )
            candidate = git(root, "rev-parse", "HEAD")
        verify_candidate_commit(root, receipt, candidate)
        receipt = dict(receipt, state="committed", candidate_revision=candidate)
        record("candidate-publication", scope, receipt)
    if receipt.get("state") != "committed":
        return
    candidate = receipt["candidate_revision"]
    branch = receipt["branch"]
    if (
        git(root, "status", "--porcelain", "--untracked-files=all")
        or git(root, "rev-parse", "HEAD") != candidate
        or git(root, "branch", "--show-current") != branch
        or git(root, "rev-list", "--parents", "-n", "1", candidate)
        != f"{candidate} {receipt['revision']}"
    ):
        raise ValueError("Interrupted candidate publication requires checkout reconciliation")
    ref = f"refs/heads/{branch}"
    observed = git(root, "ls-remote", "--refs", "origin", ref)
    if observed != f"{candidate}\t{ref}":
        context = resolve(root, receipt["profile"], repository)
        context.require_enrollment()
        context.verify_files(root)
        if (
            context.version != version
            or context.policy_fingerprint != receipt["policy_fingerprint"]
            or context.contract_digest != receipt["contract_digest"]
        ):
            raise ValueError("Candidate recovery policy changed")
        tags = (
            (receipt["tag"], version) if context.contract_source == BUILTIN else (receipt["tag"],)
        )
        remote = remote_candidate(
            root, branch, tags, receipt["revision"], receipt["source_branch"], receipt["target"]
        )
        if remote != receipt["remote"] or git(root, "tag", "--list", *tags):
            raise ValueError("Candidate recovery remote state changed")
        publish_candidate(root, receipt)
    record("candidate-publication", scope, dict(receipt, state="published"))
