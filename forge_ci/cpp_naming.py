"""Check C++ interface naming and source layout without modifying files."""

import re
from pathlib import Path

from forge_ci.native_adapter import sources

HEADER_SUFFIXES = {".h", ".hh", ".hpp", ".hxx"}
CPP_SUFFIXES = {".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"}
TOKEN = re.compile(
    r'R"([^ ()\\\t\n]{0,16})\([\s\S]*?\)\1"|//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\''
)
CLASS = re.compile(
    r"\b(?:class|struct)\s+(\w+)\s*(?:<[^;{}]*>\s*)?(?:final\s*)?(?::[^;{}]+)?\s*\{"
)
PURE = re.compile(r"\)\s*[^;{}]*?=\s*0\s*;")
INTERFACE_NAME = re.compile(r"[A-Z][A-Za-z0-9]*If")
INTERFACE_FILE = re.compile(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*_if")
CPP_MARKER = re.compile(r"\b(?:class|namespace|template|constexpr|virtual)\b")
EXCLUDED = {"vendor", "vendored", "third_party", "third-party", "external", "generated"}


def strip_literals(source: str) -> str:
    """Blank comments and ordinary literals while preserving line offsets."""
    return TOKEN.sub(lambda match: re.sub(r"[^\n]", " ", match.group()), source)


def class_body(source: str, start: int) -> str:
    """Return the body of a balanced class definition."""
    depth = 1
    for index in range(start, len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[start:index]
    return ""


def violations(path: Path, source: str) -> list[tuple[str, str]]:
    """Identify extension and conventional interface declaration violations."""
    clean = strip_literals(source)
    suffix = path.suffix
    if suffix.lower() == ".c":
        return []
    if suffix.lower() not in CPP_SUFFIXES and not CPP_MARKER.search(clean):
        return []
    findings: list[tuple[str, str]] = []
    expected = ".hpp" if suffix.lower() in HEADER_SUFFIXES else ".cpp"
    if suffix != expected:
        findings.append(
            ("CPP003" if expected == ".hpp" else "CPP004", f"Use {expected}")
        )
    interfaces = []
    concrete = []
    for match in CLASS.finditer(clean):
        name = match.group(1)
        body = class_body(clean, match.end())
        if not body:
            continue
        # Distinguish abstract bases with shared implementation from interfaces.
        pure = bool(PURE.search(body)) and (name.endswith("If") or "{" not in body)
        if pure:
            interfaces.append(name)
            if not INTERFACE_NAME.fullmatch(name):
                findings.append(
                    (
                        "CPP001",
                        f"{name}: interface name must be PascalCase with If suffix",
                    )
                )
        elif name.endswith("If"):
            findings.append(("CPP005", f"{name}: concrete class must not end in If"))
            concrete.append(name)
        else:
            concrete.append(name)
    if interfaces and not INTERFACE_FILE.fullmatch(path.stem):
        findings.append(
            ("CPP002", "Interface filename must be snake_case ending in _if")
        )
    if interfaces and concrete:
        findings.append(("CPP006", "Separate interface and concrete class definitions"))
    elif path.stem.endswith("_if") and concrete:
        findings.append(("CPP006", "Concrete class definition in interface file"))
    return findings


def validate(root: Path, roots: list[str]) -> int:
    """Validate tracked first-party native sources and report rule identifiers."""
    count = 0
    for path in sources(root, roots):
        relative = path.relative_to(root.resolve())
        if EXCLUDED.intersection(relative.parts[:-1]):
            continue
        for code, message in violations(path, path.read_text(encoding="utf-8")):
            print(f"{relative}: {code}: {message}")
            count += 1
    print(f"C++ naming: {count} violations")
    return int(bool(count))
