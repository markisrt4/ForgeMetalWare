"""Read-only, redacted SSH diagnostics for Git transports."""

import base64
import binascii
import os
import re
import shutil
import stat
import subprocess
import time
from pathlib import Path

from forge_core.ssh_config import identity_status


def is_ssh(url: str) -> bool:
    """Distinguish scp-style Git destinations from paths and URI transports."""
    if "://" in url:
        return url.partition(":")[0].lower() in {"ssh", "git+ssh", "ssh+git"}
    return bool(re.match(r"^(?:[^/@:]+@)?(?:\[[^]]+\]|[^/:]+):(?!:).+", url)) and not bool(
        re.match(r"^[A-Za-z]:[\\/]", url)
    )


def encrypted_header(header: bytes) -> bool:
    """Recognize encrypted PEM markers or the OpenSSH container cipher field."""
    lines = header.splitlines()
    if not lines:
        return False
    kind = lines[0].removeprefix(b"-----BEGIN ").removesuffix(b"-----")
    if kind == b"ENCRYPTED PRIVATE KEY" or b"Proc-Type: 4,ENCRYPTED" in lines:
        return True
    if kind != b"OPENSSH PRIVATE KEY":
        return False
    try:
        prefix = base64.b64decode(b"".join(lines[1:])[:64], validate=True)
    except binascii.Error:
        return False
    magic = b"openssh-key-v1\x00"
    if not prefix.startswith(magic):
        return False
    length = int.from_bytes(prefix[len(magic) : len(magic) + 4], "big")
    cipher = prefix[len(magic) + 4 :][:length]
    return 0 < length == len(cipher) and cipher != b"none"


def default_keys(folder: Path) -> tuple[int, int]:
    """Inspect only bounded headers of regular default files, without following links."""
    found = encrypted = 0
    for name in ("id_rsa", "id_ecdsa", "id_ed25519", "id_ed25519_sk", "id_ecdsa_sk"):
        path = folder / name
        try:
            if not stat.S_ISREG(path.lstat().st_mode):
                continue
            found += 1
            descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
            try:
                if stat.S_ISREG(os.fstat(descriptor).st_mode):
                    encrypted += int(encrypted_header(os.read(descriptor, 128)))
            finally:
                os.close(descriptor)
        except OSError:
            continue
    return found, encrypted


def agent_hint(agent: str, encrypted: int) -> str:
    """Explain batch authentication without assuming an agent is required."""
    if agent == "empty":
        return " Agent has no identities. If the intended key needs a passphrase, load it interactively with ssh-add and retry."
    if agent in {"unset", "stale", "unreachable"} and encrypted:
        return " Encrypted default key detected. Batch mode cannot prompt. Connect a trusted agent and load the intended key with ssh-add."
    return ""


def local_status(root: Path | None = None, remote: str = "origin") -> str:
    """Read only literal local settings without starting agents or evaluating commands."""
    sock = os.getenv("SSH_AUTH_SOCK")
    agent = "unset"
    loaded: set[bytes] | None = None
    if sock:
        try:
            if not Path(sock).is_socket():
                agent = "stale"
            else:
                result = subprocess.run(
                    ["ssh-add", "-l", "-E", "sha256"],
                    check=False,
                    capture_output=True,
                    timeout=3,
                    stdin=subprocess.DEVNULL,
                )
                if result.returncode == 0:
                    loaded = {
                        row.split()[1]
                        for row in result.stdout.splitlines()
                        if len(row.split()) >= 2
                    }
                agent = ({0: f"{len(result.stdout.splitlines())} identities", 1: "empty"}).get(
                    result.returncode, "unreachable"
                )
        except (OSError, subprocess.TimeoutExpired):
            agent = "indeterminate"
    folder = Path.home() / ".ssh"
    identities, encrypted = default_keys(folder)
    summary = []
    if root is not None:
        try:
            for flags in ([], ["--push"]):
                urls = subprocess.check_output(
                    ["git", "remote", "get-url", "--all", *flags, "--", remote],
                    cwd=root,
                    stderr=subprocess.DEVNULL,
                    timeout=2,
                )
                for raw in urls.splitlines():
                    url = os.fsdecode(raw)
                    if is_ssh(url):
                        summary.append(identity_status(folder, url, loaded))
        except (OSError, subprocess.SubprocessError):
            summary.append("transport indeterminate")
    details = " | ".join(sorted(set(summary))) or "no SSH destination inspected"
    keychain = "possible" if sock and ".keychain" in sock else "indeterminate"
    overrides = bool(os.getenv("GIT_SSH") or os.getenv("GIT_SSH_COMMAND"))
    return (
        f"SSH client={bool(shutil.which('ssh'))}, agent={agent}, default identity files={identities}, encrypted headers={encrypted}, "
        f"config={(folder / 'config').is_file()}, keychain={bool(shutil.which('keychain'))}, "
        f"Keychain initialization={keychain}, SSH environment override={overrides}, {details}, "
        f"possible forwarding={bool(sock and os.getenv('SSH_CONNECTION'))}. Authentication unverified."
        + agent_hint(agent, encrypted)
    )


def classify(message: bytes) -> str:
    """Return categories only. Git and SSH stderr may contain secrets."""
    for token, reason in [
        (b"host key", "host key verification"),
        (b"identification has changed", "host key changed"),
        (b"permission denied", "authentication rejected"),
        (b"resolve hostname", "DNS"),
        (b"could not resolve", "DNS"),
        (b"timed out", "timeout"),
        (b"no route", "routing"),
        (b"unreachable", "routing"),
        (b"connection refused", "connection refused"),
    ]:
        if token in message.lower():
            return reason
    return "repository read access indeterminate"


def preflight(root: Path, remote: str) -> int:
    """Probe fetch and push destinations without attempting a write."""
    until = time.monotonic() + 20

    def git(*args: str) -> subprocess.CompletedProcess[bytes]:
        remaining = until - time.monotonic()
        if remaining <= 0:
            raise ValueError("SSH readiness timeout")
        return subprocess.run(
            ["git", *args],
            cwd=root,
            stdin=subprocess.DEVNULL,
            check=False,
            capture_output=True,
            timeout=remaining,
            env={
                **os.environ,
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_ALLOW_PROTOCOL": "ssh",
                "GIT_SSH_VARIANT": "ssh",
                "GIT_SSH_COMMAND": "ssh -oBatchMode=yes -oStrictHostKeyChecking=yes -oUpdateHostKeys=no -oConnectTimeout=5 -oConnectionAttempts=1 -oControlMaster=no -oControlPath=none -oClearAllForwardings=yes -oForwardAgent=no -oPermitLocalCommand=no",
            },
        )

    try:
        destinations: set[str] = set()
        for flags in ([], ["--push"]):
            result = git("remote", "get-url", "--all", *flags, "--", remote)
            if result.returncode:
                raise ValueError("Cannot resolve Git transport")
            destinations.update(
                os.fsdecode(line)
                for line in result.stdout.splitlines()
                if is_ssh(os.fsdecode(line))
            )
        if not destinations:
            return 0
        if not shutil.which("ssh"):
            raise ValueError("SSH client unavailable")
        if (
            os.getenv("GIT_SSH_COMMAND")
            or os.getenv("GIT_SSH")
            or git("config", "--get", "core.sshCommand").returncode != 1
        ):
            raise ValueError("Custom SSH command detected. Readiness indeterminate.")
        for url in sorted(destinations):
            result = git("ls-remote", "--", url, "HEAD")
            if result.returncode:
                reason = classify(result.stderr)
                if reason == "authentication rejected":
                    reason += ". Batch mode cannot prompt for passphrases. Check the selected account, repository access and loaded identity."
                raise ValueError("SSH read check failed: " + reason)
        return len(destinations)
    except subprocess.TimeoutExpired:
        raise ValueError("SSH readiness timeout") from None
    except OSError:
        raise ValueError("SSH readiness unavailable") from None
