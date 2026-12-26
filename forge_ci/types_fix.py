"""Validate conservative typing corrections before optional publication."""

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from forge_ci.clipboard import copy
from forge_ci.environment import ruff_executable
from forge_ci.mypy_compare import diagnostics
from forge_ci.publish import git, identity
from forge_ci.python_adapter import commands
from forge_ci_engine.source_scope import configured_scope


def improved(before: str, after: str) -> bool:
    """Require unchanged checked-file count and strictly fewer diagnostics."""
    pattern = r"(?:checked |issues found in )(\d+) source files?"
    old, new = diagnostics(before), diagnostics(after)
    counts = re.findall(pattern, before), re.findall(pattern, after)
    return bool(
        counts[0]
        and counts[0] == counts[1]
        and sum(new.values()) < sum(old.values())
        and not new - old
    )


def tracked_changes(root: Path) -> list[str]:
    """Allow only unstaged tracked modifications."""
    if git(root, "diff", "--cached", "--name-only"):
        raise ValueError("Staged changes are not supported")
    entries = git(root, "status", "--porcelain=v1", "-z", "-uno").split(b"\0")
    if any(entry and not entry.startswith(b" M ") for entry in entries):
        raise ValueError("Unexpected tracked change")
    return [os.fsdecode(entry[3:]) for entry in entries if entry]


def fix_types(root: Path, paths: list[str], *, push: bool, android: bool) -> int:
    """Apply existing fixers and validate the exact resulting tracked diff."""
    output: list[str] = []

    def run(command: list[str], allowed: tuple[int, ...] = (0,)) -> str:
        if command[0] == "ruff":
            command = [ruff_executable(), command[1], "--force-exclude", *command[2:]]
        if command[:3] == [sys.executable, "-m", "mypy"]:
            command = [sys.executable, "-I", "-m", "forge_ci.mypy_scope", *command[3:]]
        result = subprocess.run(
            command,
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
        )
        print(result.stdout, end="", flush=True)
        output.append(result.stdout)
        if result.returncode not in allowed:
            raise ValueError(f"Command failed ({result.returncode}): {command}")
        return result.stdout

    try:
        if tracked_changes(root):
            raise ValueError("Start with a clean tracked worktree")
        original = identity(root)
        branch = os.fsdecode(original[0]).removeprefix("refs/heads/")
        remote = os.fsdecode(git(root, "config", "--get", f"branch.{branch}.remote").strip())
        target = os.fsdecode(git(root, "config", "--get", f"branch.{branch}.merge").strip())
        if push and (
            remote == "."
            or not target.startswith("refs/heads/")
            or original[1] != git(root, "rev-parse", "@{upstream}").strip()
        ):
            raise ValueError("Branch must match its remote upstream")
        scopes = [(root / path).resolve() for path in paths]
        owned = set(configured_scope(root).files)
        authorized = [
            os.fsdecode(name)
            for name in git(root, "ls-files", "-z").split(b"\0")
            if name
            and Path(os.fsdecode(name)) in owned
            and (root / os.fsdecode(name)).suffix == ".py"
            and (root / os.fsdecode(name)).is_file()
            and (root / os.fsdecode(name)).resolve() == root / os.fsdecode(name)
            and any((root / os.fsdecode(name)).is_relative_to(scope) for scope in scopes)
        ]
        if not authorized:
            raise ValueError("No tracked Python files in requested scope")
        typing = [
            *commands("types", android=android)[0],
            "--strict",
            "--show-error-codes",
            "--no-pretty",
            "--no-color-output",
            *authorized,
        ]
        with tempfile.TemporaryDirectory(prefix="forge-types-") as directory:
            log = Path(directory) / "mypy.log"
            before = run(typing, (0, 1))
            diagnostics(before)
            log.write_text(before, encoding="utf-8")
            fixer = [
                sys.executable,
                "-m",
                "forge_ci.mypy_fix",
                "--root",
                str(root),
                "--log",
                str(log),
            ]
            for name in authorized:
                fixer.extend(["--allow-file", name])
            after = before
            seen: set[bytes] = set()
            for attempt in range(1, 9):
                print(f"Typing correction pass {attempt}")
                previous = git(root, "diff", "--binary", "HEAD", "--")
                run([*fixer, "--apply"])
                changed = tracked_changes(root)
                if any(name not in authorized for name in changed):
                    raise ValueError("Correction outside authorized files")
                if git(root, "diff", "--binary", "HEAD", "--") == previous:
                    break
                run(["ruff", "check", "--select", "I", "--fix", "--", *changed])
                run(["ruff", "format", "--line-length", "100", "--", *changed])
                current = git(root, "diff", "--binary", "HEAD", "--")
                if current in seen or current == previous:
                    raise ValueError("Typing corrections did not converge")
                seen.add(current)
                after = run(typing, (0, 1))
                diagnostics(after)
                log.write_text(after, encoding="utf-8")
            else:
                raise ValueError("Typing correction pass limit exceeded")
            if not tracked_changes(root):
                print("No eligible tracked corrections.")
                return 0
            corrected = git(root, "diff", "--binary", "HEAD", "--")
            run(
                [
                    "ruff",
                    "check",
                    "--no-fix",
                    "--no-fix-only",
                    "--extend-select",
                    "E4,E7,E9,F,B,I",
                    "--line-length",
                    "100",
                    "--",
                    *authorized,
                ]
            )
            run(["ruff", "format", "--check", "--line-length", "100", "--", *authorized])
            old, new = diagnostics(before), diagnostics(after)
            for title, delta in (
                ("Introduced diagnostics", new - old),
                ("Eliminated diagnostics", old - new),
            ):
                print(f"{title}: {sum(delta.values())}")
                for (name, message), count in sorted(delta.items()):
                    print(f"  {count}: {name}: {message}")
            if not improved(before, after):
                # Keep only files with independently improved diagnostic multisets.
                # Recheck the entire scope after restoring rejected candidates.
                rejected = [
                    name
                    for name in tracked_changes(root)
                    if any(path == name or path == str(root / name) for path, _ in new - old)
                ]
                if not rejected:
                    raise ValueError("Typing diagnostics did not improve safely")
                if (
                    identity(root) != original
                    or git(root, "diff", "--binary", "HEAD", "--") != corrected
                ):
                    raise ValueError("Checkout changed during validation")
                print(f"Restoring {len(rejected)} files with introduced diagnostics")
                git(
                    root,
                    "--literal-pathspecs",
                    "restore",
                    "--worktree",
                    "--",
                    *rejected,
                )
                after = run(typing, (0, 1))
                if not improved(before, after):
                    raise ValueError("Remaining corrections did not improve safely")
                corrected = git(root, "diff", "--binary", "HEAD", "--")
                run(
                    [
                        "ruff",
                        "check",
                        "--no-fix",
                        "--no-fix-only",
                        "--extend-select",
                        "E4,E7,E9,F,B,I",
                        "--line-length",
                        "100",
                        "--",
                        *authorized,
                    ]
                )
                run(["ruff", "format", "--check", "--line-length", "100", "--", *authorized])
            if (
                identity(root) != original
                or git(root, "diff", "--binary", "HEAD", "--") != corrected
            ):
                raise ValueError("Checkout changed during validation")
            changed = tracked_changes(root)
            if any(name not in authorized for name in changed):
                raise ValueError("Unexpected file in validated diff")
            git(root, "diff", "--check")
            run([*commands("types", android=android)[0], "--strict"])
            if (
                identity(root) != original
                or git(root, "diff", "--binary", "HEAD", "--") != corrected
            ):
                raise ValueError("Checkout changed during mandatory validation")
            if push:
                git(root, "--literal-pathspecs", "add", "--", *changed)
                if git(root, "diff", "--cached", "--binary", "HEAD", "--") != corrected:
                    raise ValueError("Staged diff differs from validated corrections")
                git(
                    root,
                    "commit",
                    "-m",
                    "style: apply validated incremental typing corrections",
                )
                if (
                    git(root, "rev-parse", "HEAD^").strip() != original[1]
                    or git(root, "diff", "--binary", "HEAD^", "HEAD", "--") != corrected
                    or tracked_changes(root)
                ):
                    raise ValueError("Unexpected commit contents; refusing push")
                run(["git", "push", "--", remote, f"HEAD:{target}"])
            print("Incremental typing corrections validated.")
            return 0
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        message = f"Typing correction stopped: {exc}. Inspect git status before retrying."
        print(message, file=sys.stderr)
        copy(("\n".join(output) + "\n" + message).encode())
        return 1
