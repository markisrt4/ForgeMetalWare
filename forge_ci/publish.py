"""Publish deterministic corrections from a clean tracked checkout."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from forge_core.live_report import StageEvent, active_report
from forge_core.ssh import preflight


def redact(detail: str) -> str:
    """Remove remote URLs and credential-bearing lines before display."""
    detail = re.sub(r"(?i)(?:https?|ssh|git)://\S+", "[remote]", detail)
    return re.sub(
        r"(?im)^.*(?:authorization|password|token|bearer|credential|cookie|secret|gh[pousr]_|github_pat_).*$",
        "[redacted]",
        detail,
    )


def git(root: Path, *args: str, env: dict[str, str] | None = None) -> bytes:
    """Run Git without shell interpretation."""
    try:
        return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.PIPE, env=env)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or b"").decode(errors="replace")
        detail = redact(detail)
        operation = args[0] if args[0] != "--literal-pathspecs" else "add"
        raise ValueError(
            f"git {operation} exited {exc.returncode}: {detail.strip()[:4096]}"
        ) from None


def identity(root: Path) -> tuple[bytes, bytes, bytes]:
    """Capture branch, revision and upstream."""
    return (
        git(root, "symbolic-ref", "HEAD").strip(),
        git(root, "rev-parse", "HEAD").strip(),
        git(root, "rev-parse", "--symbolic-full-name", "@{upstream}").strip(),
    )


def status(root: Path) -> bytes:
    """Return machine-readable working tree status."""
    return git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")


def snapshot(root: Path) -> tuple[bytes, bytes]:
    """Capture tracked corrections and reject unrelated file categories."""
    changes = status(root)
    for entry in changes.split(b"\0"):
        if entry and not entry.startswith(b" M "):
            raise ValueError("Only unstaged modifications to tracked files may be published")
    return changes, git(root, "diff", "--binary", "HEAD", "--")


def staging_paths(opaque: tuple[str, ...]) -> list[str]:
    """Keep opaque entries from the index during maintenance."""
    return [".", *(f":(top,exclude,literal){name}" for name in opaque)]


def existing_snapshot(root: Path, *, gitlinks: tuple[str, ...] = ()) -> tuple[bytes, bytes]:
    """Capture final working tree contents without staging the real index."""
    if git(root, "ls-files", "--unmerged", "-z"):
        raise ValueError("Unresolved merge conflicts cannot be published")
    changes = status(root)
    index_tree = git(root, "write-tree").strip()
    with tempfile.TemporaryDirectory(prefix="forge-publication-") as directory:
        env = dict(os.environ)
        env["GIT_INDEX_FILE"] = str(Path(directory) / "index")
        git(root, "read-tree", index_tree.decode("ascii"), env=env)
        git(root, "add", "-A", "--", *staging_paths(gitlinks), env=env)
        tree = git(root, "write-tree", env=env).strip()
        diff = git(root, "diff", "--binary", "--no-renames", "HEAD", tree.decode("ascii"), "--")
        git(root, "add", "-A", "--", *staging_paths(gitlinks), env=env)
        if git(root, "write-tree", env=env).strip() != tree:
            raise ValueError("Working tree changed during snapshot")
    if status(root) != changes or git(root, "write-tree").strip() != index_tree:
        raise ValueError("Working tree or index changed during snapshot")
    return changes + b"\0" + index_tree, diff


def correction_manifest(root: Path) -> Path:
    """Locate transaction metadata outside the tracked working tree."""
    return (
        Path(os.fsdecode(git(root, "rev-parse", "--absolute-git-dir").strip()))
        / "forge-corrections.json"
    )


def correction_fingerprints(changes: bytes, diff: bytes) -> dict[str, str]:
    """Bind both the index/status representation and the binary changes."""
    return {
        "status": hashlib.sha256(changes).hexdigest(),
        "diff": hashlib.sha256(diff).hexdigest(),
    }


def correction_receipt(root: Path) -> dict[str, object]:
    """Bind corrections to the exact branch, revision and tracked diff."""
    changes, diff = snapshot(root)
    return {
        "identity": [os.fsdecode(value) for value in identity(root)],
        **correction_fingerprints(changes, diff),
    }


def resumable(root: Path) -> bool:
    """Recognize only an unchanged previously recorded correction snapshot."""
    try:
        path = correction_manifest(root)
        return not path.is_symlink() and json.loads(
            path.read_text(encoding="utf-8")
        ) == correction_receipt(root)
    except (OSError, ValueError, subprocess.CalledProcessError):
        return False


def record_corrections(root: Path) -> None:
    """Atomically record the current tracked correction snapshot."""
    path = correction_manifest(root)
    receipt = correction_receipt(root)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(receipt, stream)
            stream.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


class Publication:
    """Guard a single correction and validation transaction."""

    def __init__(
        self, root: Path, *, include_existing: bool = False, gitlinks: tuple[str, ...] = ()
    ) -> None:
        self.gitlinks = gitlinks
        self.root = root
        self.include_existing = include_existing
        original = identity(root)
        if include_existing:
            existing_snapshot(root, gitlinks=gitlinks)
        elif status(root) and not resumable(root):
            raise ValueError("fix --push requires a clean working tree or recorded corrections")
        branch = os.fsdecode(original[0]).removeprefix("refs/heads/")
        remote = os.fsdecode(git(root, "config", "--get", f"branch.{branch}.remote").strip())
        target = os.fsdecode(git(root, "config", "--get", f"branch.{branch}.merge").strip())
        if remote == "." or not target.startswith("refs/heads/"):
            raise ValueError("A remote branch upstream is required")
        preflight(root, remote)
        git(root, "fetch", "--", remote)
        self.upstream = git(root, "rev-parse", "@{upstream}").strip()
        if (
            subprocess.run(
                [
                    "git",
                    "merge-base",
                    "--is-ancestor",
                    os.fsdecode(self.upstream),
                    "HEAD",
                ],
                cwd=root,
                check=False,
            ).returncode
            != 0
        ):
            raise ValueError("Local branch is behind or diverged from its upstream")
        self.original = original
        self.remote = remote
        self.target = target
        self.tree = git(root, "rev-parse", "HEAD^{tree}").strip()
        self.corrected: tuple[bytes, bytes] | None = None

    def snapshot(self) -> tuple[bytes, bytes]:
        """Select the snapshot policy for this transaction."""
        if self.include_existing:
            return existing_snapshot(self.root, gitlinks=self.gitlinks)
        return snapshot(self.root)

    def capture(self) -> None:
        """Record the exact contents before read-only validation."""
        if identity(self.root) != self.original:
            raise ValueError("Branch or revision changed during correction")
        self.corrected = self.snapshot()
        if not self.include_existing:
            record_corrections(self.root)

    def validation_receipt(self, sha: str, parent: str, diff: bytes) -> dict[str, str]:
        """Bind publication evidence to the exact validated tree and patch."""
        return {
            "revision": sha,
            "tree": self.tree.decode("ascii"),
            "validated_base": parent,
            "diff_sha256": hashlib.sha256(diff).hexdigest(),
            "validation": "PASS",
        }

    def require_retry_receipt(self) -> None:
        """Restrict no-patch maintenance retries to the previously validated commit."""
        revision = self.original[1]
        if revision == self.upstream:
            return
        sha = revision.decode("ascii")
        path = correction_manifest(self.root).with_name(f"forge-validation-{sha}.json")
        if path.is_symlink() or not path.is_file():
            raise ValueError("No correction patch or validated push receipt for local HEAD")
        receipt = json.loads(path.read_bytes())
        parent = git(self.root, "rev-parse", "HEAD^").strip().decode("ascii")
        diff = git(self.root, "diff", "--binary", "--no-renames", "HEAD^", "HEAD", "--")
        if not diff or receipt != self.validation_receipt(sha, parent, diff):
            raise ValueError("Local HEAD does not match the validated correction receipt")

    def finish(self) -> int:
        """Publish only the contents captured before successful validation."""
        root = self.root
        original = self.original
        corrected = self.corrected
        if corrected is None or identity(root) != original or self.snapshot() != corrected:
            raise ValueError("Files or branch changed during validation")
        git(root, "fetch", "--", self.remote)
        if self.upstream != git(root, "rev-parse", "@{upstream}").strip():
            raise ValueError("Upstream changed during validation")
        if identity(root) != original or self.snapshot() != corrected:
            raise ValueError("Files or branch changed during remote verification")
        if not corrected[1]:
            if status(root):
                raise ValueError("No publishable tree changes; working tree or index is dirty")
            if original[1] == self.upstream:
                print("No corrections to publish.")
                return 0
            return self.push(original[1])
        diff_args = ["diff", "--binary"]
        if self.include_existing:
            diff_args.append("--no-renames")
            git(root, "add", "-A", "--", *staging_paths(self.gitlinks))
        else:
            paths = [os.fsdecode(entry[3:]) for entry in corrected[0].split(b"\0") if entry]
            git(root, "--literal-pathspecs", "add", "--", *paths)
        if git(root, *diff_args, "--cached", "HEAD", "--") != corrected[1]:
            raise ValueError("Staged corrections differ from validated changes")
        if git(root, "diff", "--binary", "--"):
            raise ValueError("Unstaged changes appeared before commit")
        message = (
            "chore: publish validated working tree changes"
            if self.include_existing
            else "style: apply deterministic quality corrections"
        )
        self.tree = git(root, "write-tree").strip()
        if identity(root) != original:
            raise ValueError("Branch moved before commit")
        # Keep the validated tree reachable even if a hook rewrites the index and files.
        rescue = f"refs/forge/validated/{self.tree.decode('ascii')}"
        git(root, "update-ref", rescue, self.tree.decode("ascii"))
        report = active_report.get()
        if report is not None:
            report.stage(StageEvent("Commit", "RUN"))
        try:
            git(root, "commit", "-m", message)
        except BaseException:
            if report is not None:
                report.stage(StageEvent("Commit", "FAIL"))
            raise
        if report is not None:
            report.stage(StageEvent("Commit", "PASS"))
        revision = git(root, "rev-parse", "HEAD").strip()
        if status(root) or git(root, "rev-parse", "HEAD^").strip() != original[1]:
            raise ValueError("Unexpected changes after commit; refusing push")
        if git(root, *diff_args, "HEAD^", "HEAD", "--") != corrected[1]:
            raise ValueError("Commit differs from validated corrections")
        if git(root, "rev-list", "--parents", "-1", "HEAD").split() != [revision, original[1]]:
            raise ValueError("Unexpected commit ancestry")
        result = self.push(revision)
        git(root, "update-ref", "-d", rescue, self.tree.decode("ascii"))
        return result

    def push(self, revision: bytes) -> int:
        """Publish using normal fast-forward-only Git push semantics."""
        root = self.root
        branch, _, upstream = self.original
        sha = revision.decode("ascii")
        if (
            identity(root) != (branch, revision, upstream)
            or git(root, "rev-parse", f"{sha}^{{tree}}").strip() != self.tree
            or status(root)
        ):
            raise ValueError("Validated tree or branch changed before push")
        path = correction_manifest(root).with_name(f"forge-validation-{sha}.json")
        if revision != self.original[1] or not path.exists():
            evidence = self.validation_receipt(
                sha, self.original[1].decode("ascii"), self.corrected[1] if self.corrected else b""
            )
            with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
                json.dump(evidence, stream)
            os.replace(stream.name, path)
        report = active_report.get()
        if report is not None:
            report.stage(StageEvent("Push", "RUN"))
        try:
            git(root, "push", "--", self.remote, f"{sha}:{self.target}")
        except BaseException:
            if report is not None:
                report.stage(StageEvent("Push", "FAIL"))
            raise
        if report is not None:
            report.stage(StageEvent("Push", "PASS"))
        return 0
