"""Plan source reconciliation without editing the index or resolving conflicts."""

import argparse
import re
import subprocess
from pathlib import Path

from forge_release.candidate_prepare import git
from forge_release.discovery import ReleaseContext
from forge_release.evidence import checkout, commit_tree
from forge_release.operations import approval


class ReconciliationRequired(ValueError):
    """Hosted ancestry differs from the local release plan."""


def reconcile(root: Path, args: argparse.Namespace, context: ReleaseContext) -> str:
    """Require separate authorization and rediscovery for every revision transition."""
    source, local = context.source, context.revision
    target = context.contract["target"]
    refs = {f"refs/heads/{name}" for name in (source, target)}

    def snapshot() -> dict[str, str]:
        context.recheck(root)
        if checkout(root) != local:
            raise ValueError("Checkout changed during reconciliation")
        if git(root, "remote", "get-url", "--push", "--all", "origin") != git(
            root, "remote", "get-url", "origin"
        ):
            raise ValueError("Release synchronization requires one matching push destination")
        rows = git(root, "ls-remote", "--refs", "origin", *sorted(refs))
        heads = {ref: sha for sha, ref in (line.split() for line in rows.splitlines())}
        if heads.keys() != refs or any(
            not re.fullmatch("[a-f0-9]{40}", s) for s in heads.values()
        ):
            raise ValueError("Missing or invalid remote source or target")
        return heads

    def read(*args: str) -> str:
        return git(root, "--no-replace-objects", *args)

    heads = snapshot()
    ref = f"refs/heads/{source}"
    remote, base = heads[ref], heads[f"refs/heads/{target}"]
    for sha in {remote, base} - {local}:
        try:
            read("cat-file", "-e", f"{sha}^{{commit}}")
            continue
        except ValueError:
            pass
        read("fetch", "--no-tags", "--no-write-fetch-head", "origin", sha)
    common = read("merge-base", remote, base)
    try:
        equivalent = commit_tree(root, local) == commit_tree(root, remote)
    except subprocess.SubprocessError as exc:
        raise ValueError("Cannot identify source trees") from exc
    second = base
    if read("merge-base", local, remote) != local:
        if not equivalent or source == target or common != base:
            raise ValueError("Local source has unpublished commits; reconcile manually")
        second = local
        common = read("merge-base", remote, second)
    if local == remote and common == base:
        return base
    merge = common not in {remote, second}
    revision = second if common == remote else remote
    if merge:
        try:
            tree = read("merge-tree", "--write-tree", remote, second)
        except ValueError as exc:
            raise ValueError("Cannot merge cleanly; reconcile conflicts manually") from exc
    else:
        tree = read("rev-parse", f"{revision}^{{tree}}")
    push = common != second
    approval(
        args,
        {
            "operation": "reconcile",
            "repository": context.repository,
            "source": source,
            "revision": local,
            "remote": remote,
            "target": target,
            "target_revision": base,
            "merge": merge,
            "second_parent": second if merge else None,
            "equivalent_source": equivalent,
            "push_source": push,
            "tree": tree,
            "contract": context.contract_digest,
            "policy": context.policy_fingerprint,
            "version": args.version,
        },
    )
    if snapshot() != heads:
        raise ValueError("Remote changed during reconciliation")
    if merge:
        revision = read(
            "commit-tree", tree, "-p", remote, "-p", second, "-m", f"Reconcile {source}"
        )
    if push:
        if snapshot() != heads or read("merge-base", remote, revision) != remote:
            raise ValueError("Unsafe source update")
        read("push", "--no-follow-tags", "origin", f"{revision}:{ref}")
        heads[ref] = revision
    if snapshot() != heads:
        raise ValueError("Remote changed before local synchronization")
    read("merge", "--ff-only", "--no-overwrite-ignore", revision)
    if checkout(root) != revision or git(root, "branch", "--show-current") != source:
        raise ValueError("Unexpected checkout after synchronization")
    raise ValueError(f"Synchronized {source} to {revision}. Repeat with a fresh release plan")
