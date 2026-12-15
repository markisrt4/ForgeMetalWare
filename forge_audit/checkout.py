"""Prepare GitHub checkouts without executing repository-controlled code."""

import base64
import os
import re
import subprocess
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from forge_audit.authorization import AuditRequest
from forge_audit.provision import RepositoryAccess


@contextmanager
def checkout_repository(
    access: RepositoryAccess,
    request: AuditRequest,
    workspace: Path,
    mint: Callable[[RepositoryAccess], str],
    revoke: Callable[[str], None],
) -> Iterator[Path]:
    """Fetch a verified revision with temporary credentials and isolated Git config."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", access.repository):
        raise ValueError("Invalid repository identity")
    root = workspace / "checkout"
    home = workspace / "home"
    home.mkdir()
    env = {
        "PATH": os.defpath,
        "HOME": str(home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_LFS_SKIP_SMUDGE": "1",
    }

    def git(*args: str) -> None:
        """Execute Git without exposing remote output or credentials."""
        subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", *args],
            cwd=workspace,
            env=env,
            check=True,
            timeout=600,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    token = mint(access)
    try:
        env.update(
            {
                "GIT_CONFIG_COUNT": "2",
                "GIT_CONFIG_KEY_1": "http.followRedirects",
                "GIT_CONFIG_VALUE_1": "false",
                "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
                "GIT_CONFIG_VALUE_0": "Authorization: Basic "
                + base64.b64encode(f"x-access-token:{token}".encode()).decode(),
            }
        )
        git("init", str(root))
        git(
            "-C",
            str(root),
            "remote",
            "add",
            "origin",
            f"https://github.com/{access.repository}.git",
        )
        if request.scope == "history":
            git(
                "-C",
                str(root),
                "fetch",
                "--no-recurse-submodules",
                "origin",
                "+refs/heads/*:refs/remotes/origin/*",
                "+refs/tags/*:refs/tags/*",
            )
        git("-C", str(root), "fetch", "--no-recurse-submodules", "origin", request.sha)
        if request.base_sha:
            git(
                "-C",
                str(root),
                "fetch",
                "--no-recurse-submodules",
                "origin",
                request.base_sha,
            )
    finally:
        for key in (
            "GIT_CONFIG_COUNT",
            "GIT_CONFIG_KEY_0",
            "GIT_CONFIG_VALUE_0",
            "GIT_CONFIG_KEY_1",
            "GIT_CONFIG_VALUE_1",
        ):
            env.pop(key, None)
        revoke(token)
    git("-C", str(root), "checkout", "--detach", request.sha)
    yield root
