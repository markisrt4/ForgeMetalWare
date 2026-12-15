"""Read structured Ruff diagnostics for advanced correction planning."""

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class Diagnostic:
    """A Ruff violation at a source location."""

    code: str
    filename: str
    row: int
    column: int


def parse_diagnostics(output: str) -> list[Diagnostic]:
    """Validate Ruff JSON before consuming diagnostic locations."""
    payload = json.loads(output)
    if not isinstance(payload, list):
        raise TypeError("Expected a Ruff diagnostic list")
    diagnostics: list[Diagnostic] = []
    for item in payload:
        if not isinstance(item, dict):
            raise TypeError("Expected a Ruff diagnostic object")
        code = item.get("code")
        filename = item.get("filename")
        location = item.get("location")
        if not isinstance(location, dict):
            raise TypeError("Expected a diagnostic location")
        row = location.get("row")
        column = location.get("column")
        if (
            not isinstance(code, str)
            or not isinstance(filename, str)
            or type(row) is not int
            or type(column) is not int
            or row < 1
            or column < 1
        ):
            raise ValueError("Invalid Ruff diagnostic")
        diagnostics.append(Diagnostic(code, filename, row, column))
    return diagnostics


def classification(code: str) -> str:
    """Classify known advanced rules without granting automatic approval."""
    if code in {"TRY004", "TRY300", "TRY301", "SIM117"}:
        return "review"
    return "manual"
