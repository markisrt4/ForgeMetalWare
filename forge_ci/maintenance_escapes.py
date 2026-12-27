"""Repair narrowly identified accidental Python newline escapes."""

import ast
import io
import re
import tokenize
from pathlib import Path

from forge_ci.maintenance_paths import inventory, regular
from forge_ci_engine.source_scope import configured_scope

_SUFFIX = re.compile(r"(\\r\\n|\\n)([ \t]*)(\r?\n)?$")


def repair(source: str) -> tuple[str, list[tuple[int, str]]]:
    """Return only fully parseable repairs; leave ambiguous files unchanged."""
    lines = source.splitlines(keepends=True)
    changes: list[tuple[int, str]] = []
    for _ in range(len(lines) + 1):
        candidate = "".join(lines)
        try:
            ast.parse(candidate)
        except SyntaxError as exc:
            if exc.msg != "unexpected character after line continuation character":
                break
            if exc.lineno is None or exc.offset is None or not 1 <= exc.lineno <= len(lines):
                break
            line = lines[exc.lineno - 1]
            match = _SUFFIX.search(line)
            if match is None or exc.offset not in (match.start() + 1, match.start() + 2):
                break
            # Require the parser's offending backslash to be a standalone error token.
            try:
                tokens = tokenize.generate_tokens(io.StringIO(candidate).readline)
                confirmed = any(
                    token.type == tokenize.ERRORTOKEN
                    and token.string == "\\"
                    and token.start == (exc.lineno, match.start())
                    for token in tokens
                )
            except (tokenize.TokenError, SyntaxError):
                break
            if not confirmed:
                break
            lines[exc.lineno - 1] = line[: match.start()] + (match[3] or "")
            changes.append((exc.lineno, "FCW002" if match[1] == r"\r\n" else "FCW001"))
        else:
            return candidate, changes
    return source, []


def reconcile_escapes(root: Path) -> list[str]:
    """Correct tracked, owned Python files while preserving their encoding."""
    tracked = inventory(root)
    messages = []
    for name in configured_scope(root).files:
        if name.suffix not in (".py", ".pyi") or name.as_posix() not in tracked:
            continue
        path = regular(root, name.as_posix())
        raw = path.read_bytes()
        if b"\\n" not in raw or b"\0" in raw:
            continue
        try:
            encoding, _ = tokenize.detect_encoding(io.BytesIO(raw).readline)
            source = raw.decode(encoding)
        except (SyntaxError, UnicodeError):
            continue
        corrected, changes = repair(source)
        if changes:
            path.write_bytes(corrected.encode(encoding))
            messages.extend(f"{code} {name}:{line} | removed literal newline escape" for line, code in changes)
    return messages
