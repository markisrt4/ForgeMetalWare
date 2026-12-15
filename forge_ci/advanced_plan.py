"""Build reviewable correction plans from trusted repository source files."""

from dataclasses import dataclass
from pathlib import Path

from forge_ci.advanced_diagnostics import Diagnostic, classification
from forge_ci.advanced_fix import (
    Edit,
    apply_edits,
    exception_edit,
    return_none_edit,
    try_return_edit,
)


@dataclass(frozen=True)
class Candidate:
    """A diagnostic and its optional proposed source edit."""

    diagnostic: Diagnostic
    disposition: str
    edit: Edit | None = None


def plan(root: Path, diagnostics: list[Diagnostic]) -> list[Candidate]:
    """Resolve diagnostic paths and propose edits without writing files."""
    root = root.resolve(strict=True)
    candidates: list[Candidate] = []
    for diagnostic in diagnostics:
        path = root / diagnostic.filename
        edit = None
        disposition = classification(diagnostic.code)
        if diagnostic.code in {"TRY004", "RET501", "TRY300"}:
            try:
                resolved = path.resolve(strict=True)
                if (
                    not resolved.is_relative_to(root)
                    or path.is_symlink()
                    or resolved.suffix not in {".py", ".pyi"}
                    or not resolved.is_file()
                ):
                    raise ValueError("Invalid correction source")
                source = resolved.read_bytes().decode("utf-8")
                edit = (
                    exception_edit(source, diagnostic.row, diagnostic.column)
                    if diagnostic.code == "TRY004"
                    else try_return_edit(source, diagnostic.row)
                    if diagnostic.code == "TRY300"
                    else return_none_edit(source, diagnostic.row)
                )
                if edit is not None:
                    apply_edits(source, [edit])
                    if diagnostic.code in {"RET501", "TRY300"}:
                        disposition = "automatic"
            except (OSError, ValueError, SyntaxError):
                edit = None
        candidates.append(Candidate(diagnostic, disposition, edit))
    return candidates
