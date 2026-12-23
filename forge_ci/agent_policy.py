"""Render and reconcile the offline Forge CI instructions."""

import difflib
import hashlib
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

REVISION = 2
BEGIN = "<!-- BEGIN FORGE-CI MANAGED POLICY -->"
END = "<!-- END FORGE-CI MANAGED POLICY -->"


def managed_policy() -> str:
    """Fingerprint the UTF-8 policy body with LF endings, including its final LF."""
    body = Path(__file__).with_suffix(".md").read_text(encoding="utf-8")
    digest = hashlib.sha256(body.encode()).hexdigest()
    return f"{BEGIN}\n<!-- revision: {REVISION} sha256: {digest} -->\n{body}{END}\n"


def proposed(before: str) -> str:
    """Replace exactly one complete section or append on first adoption."""
    block = managed_policy()
    lines = before.splitlines(keepends=True)
    marker = re.compile(
        r"(?:<!--.*|\b(?:begin|end)\s+)forge[-_ ]*ci\s+managed\b", re.IGNORECASE
    )
    markers = [index for index, line in enumerate(lines) if marker.search(line)]
    if not markers:
        separator = "\n" if before and not before.endswith("\n") else ""
        return before + separator + block
    if [lines[i].rstrip("\r\n") for i in markers] != [BEGIN, END]:
        raise ValueError("Malformed or ambiguous AGENTS.md managed policy markers")
    start, end = markers
    lines[start:end] = [block.removesuffix(END + "\n")]
    return "".join(lines)


def reconcile(root: Path, *, apply: bool = False, diff: bool = False) -> dict[str, str]:
    """Report drift or atomically install the section without rewriting clean files."""
    path = root / "AGENTS.md"
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError("Unsafe path AGENTS.md")
    exists = path.exists()
    before = path.read_bytes().decode() if exists else ""
    after = proposed(before)
    if before == after:
        return {}
    if diff:
        detail = "".join(
            difflib.unified_diff(
                before.splitlines(True), after.splitlines(True), path.name, path.name + ".proposed"
            )
        )
    elif apply:
        if exists:
            temp: Path | None = None
            try:
                with NamedTemporaryFile(dir=root, delete=False) as stream:
                    temp = Path(stream.name)
                    stream.write(after.encode())
                temp.chmod(path.stat().st_mode & 0o777)
                temp.replace(path)
            finally:
                if temp is not None:
                    temp.unlink(missing_ok=True)
        else:
            with path.open("xb") as output:
                output.write(after.encode())
        detail = "updated" if exists else "created"
    else:
        detail = f"policy drift (expected revision {REVISION})" if exists else "missing"
    return {path.name: detail}
