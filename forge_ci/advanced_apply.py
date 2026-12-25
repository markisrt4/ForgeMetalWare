"""Apply narrowly approved source corrections."""

import os
import tempfile
from pathlib import Path

from forge_ci.advanced_diagnostics import Diagnostic
from forge_ci.advanced_fix import Edit, apply_edits, return_none_edit, try_return_edit
from forge_ci_engine.source_scope import configured_scope


def apply_safe(root: Path, diagnostics: list[Diagnostic]) -> int:
    """Apply conservative return corrections; preserve exception contracts."""
    root = root.resolve(strict=True)
    owned = set(configured_scope(root).files)
    changed = 0
    paths: dict[Path, list[Diagnostic]] = {}
    for diagnostic in diagnostics:
        if diagnostic.code not in {"RET501", "TRY300"}:
            continue
        path = root / diagnostic.filename
        if not path.is_relative_to(root) or path.relative_to(root) not in owned:
            continue
        resolved = path.resolve(strict=True)
        if (
            not resolved.is_relative_to(root)
            or path.is_symlink()
            or path.absolute() != resolved
            or resolved.suffix not in {".py", ".pyi"}
            or not resolved.is_file()
        ):
            continue
        paths.setdefault(resolved, []).append(diagnostic)
    for path, findings in paths.items():
        original = path.read_bytes()
        source = original.decode("utf-8")
        edits = {
            edit
            for finding in findings
            if (
                edit := (
                    try_return_edit(source, finding.row)
                    if finding.code == "TRY300"
                    else return_none_edit(source, finding.row)
                )
            )
            is not None
        }
        if not edits:
            continue
        selected: list[Edit] = []
        boundary = -1
        for edit in sorted(edits, key=lambda item: (item.start, -item.end)):
            if edit.start >= boundary:
                selected.append(edit)
                boundary = edit.end
        corrected = apply_edits(source, selected).encode("utf-8")
        mode = path.stat().st_mode
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            try:
                stream.write(corrected)
                stream.flush()
                os.chmod(temporary, mode & 0o777)
                if path.is_symlink() or path.read_bytes() != original:
                    raise ValueError("Correction source changed during planning")
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
        changed += len(selected)
    return changed
