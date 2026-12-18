"""Bounded passive SSH config inspection without invoking OpenSSH config expansion."""

import base64
import binascii
import hashlib
import os
import re
import shlex
import stat
from fnmatch import fnmatchcase
from pathlib import Path
from urllib.parse import urlsplit


def read_local(path: Path) -> bytes:
    """Limit inspection to small, ordinary, non-symlink files."""
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
            raise ValueError
        data = os.read(fd, 65537)
        if len(data) != info.st_size:
            raise ValueError
        return data
    finally:
        os.close(fd)


def identity_status(folder: Path, url: str, loaded: set[bytes] | None) -> str:
    """Compare public sidecars to agent hashes without disclosing either."""
    try:
        host = urlsplit(url).hostname if "://" in url else url.split("@")[-1].partition(":")[0]
        if not host or not re.fullmatch(r"[A-Za-z0-9._-]+", host):
            return "indeterminate"
        active = True
        alias = False
        keys: set[Path] = set()
        for line in read_local(folder / "config").decode().splitlines():
            fields = shlex.split(re.sub(r"^\s*(\w+)\s*=\s*", r"\1 ", line), comments=True)
            if not fields:
                continue
            option = fields[0].lower()
            if option in {
                "include",
                "match",
                "canonicalizehostname",
                "identityagent",
                "proxycommand",
                "proxyjump",
            }:
                return "indeterminate"
            if option == "host":
                if any(p.startswith("!") for p in fields[1:]):
                    return "indeterminate"
                active = any(fnmatchcase(host.lower(), p.lower()) for p in fields[1:])
            elif active and option == "hostname":
                alias = True
            elif active and option == "identityfile":
                if (
                    len(fields) != 2
                    or not re.fullmatch(r"~/[.]ssh/[\w.-]+", fields[1])
                    or fields[1].endswith(("/..", "/."))
                ):
                    return "indeterminate"
                keys.add(folder / Path(fields[1]).name)
        message = f"alias={alias}, configured={len(keys)}"
        missing = matches = known = 0
        for key in keys:
            try:
                missing += int(not stat.S_ISREG(key.lstat().st_mode))
            except FileNotFoundError:
                missing += 1
            if loaded is not None:
                try:
                    fields_b = read_local(Path(str(key) + ".pub")).split()
                    if len(fields_b) < 2 or not fields_b[0].startswith(
                        (b"ssh-", b"ecdsa-", b"sk-")
                    ):
                        continue
                    blob = base64.b64decode(fields_b[1], validate=True)
                    digest = base64.b64encode(hashlib.sha256(blob).digest()).rstrip(b"=")
                    matches += int(b"SHA256:" + digest in loaded)
                    known += 1
                except (OSError, ValueError, binascii.Error):
                    continue
        state = (
            "match" if matches else "mismatch" if known and known == len(keys) else "indeterminate"
        )
        return f"{message}, missing={missing}, agent comparison={state}"
    except (OSError, ValueError):
        return "indeterminate"
