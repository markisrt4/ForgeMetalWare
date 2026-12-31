"""Check C++ interface naming and source layout without modifying files."""

import re
from dataclasses import dataclass
from pathlib import Path

from forge_ci.native_adapter import sources

HEADER_SUFFIXES = {".h", ".hh", ".hpp", ".hxx"}
CPP_SUFFIXES = {".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"}
TOKEN = re.compile(
    r'R"([^ ()\\\t\n]{0,16})\([\s\S]*?\)\1"|//[^\n]*|/\*[\s\S]*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\''
)
CLASS = re.compile(r"\b(?:class|struct)\s+(\w+)\s*(?:<[^;{}]*>\s*)?(?:final\s*)?(?::[^;{}]+)?\s*\{")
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


def direct_members(body: str) -> tuple[str, bool]:
    """Remove brace groups, preserving declarations with braced arguments."""
    parts: list[str] = []
    parentheses = 0
    index = 0
    shared = False
    while index < len(body):
        char = body[index]
        if char == "{":
            depth = 1
            end = index + 1
            while end < len(body) and depth:
                depth += int(body[end] == "{") - int(body[end] == "}")
                end += 1
            if parentheses:
                parts.append(" ")
            else:
                parts.append(";")
                shared = True
            index = end
            continue
        if char == "(":
            parentheses += 1
        elif char == ")":
            parentheses = max(0, parentheses - 1)
        parts.append(char)
        index += 1
    return "".join(parts), shared


@dataclass(frozen=True)
class Declaration:
    """Source evidence for a C++ record."""

    name: str
    line: int
    classification: str
    reason: str


def declarations(source: str) -> list[Declaration]:
    """Classify direct members, excluding nested definitions and method bodies."""
    clean = strip_literals(source)
    scopes: list[str] = []
    result = []
    records = {m.end() - 1: m for m in CLASS.finditer(clean)}
    namespaces = {
        m.end() - 1: m.group(1) for m in re.finditer(r"\bnamespace\s+([\w:]+)\s*\{", clean)
    }
    for token in re.finditer(r"[{}]", clean):
        if token.group() == "}":
            if scopes:
                scopes.pop()
            continue
        pos = token.start()
        match = records.get(pos)
        if not match or re.search(r"\benum\s*$", clean[: match.start()].rstrip()[-12:]):
            scopes.append(namespaces.get(pos, ""))
            continue
        name = match.group(1)
        scopes.append(name)
        body = class_body(clean, match.end())
        body, shared = direct_members(body)
        shared = shared or "protected:" in body
        inherited = bool(re.search(r"(?<!:):(?!:)", match.group()))
        if re.search(r"\bvirtual\b[^;]*\)\s*[^;]*=\s*0\s*;", body) or (
            inherited and PURE.search(body)
        ):
            kind, why = "abstract", "shared abstract base" if shared else "pure virtual member"
        elif re.search(r"\b(override|final|virtual)\b", body) or (
            inherited and "final" in match.group()
        ):
            kind, why = "concrete", "implemented virtual operation or final derived class"
        elif inherited:
            kind, why = "unknown", "inherited abstract members unresolved"
        elif re.search(
            r"\b(?!decltype\b|alignas\b|noexcept\b|constexpr\b)(?!"
            + re.escape(name)
            + r"\b)\w+\s*\(",
            body,
        ):
            if re.search(r"\)\s*const\b|\boperator\b|\bconstexpr\b", body):
                kind, why = "unknown", "possible value type with operations"
            else:
                kind, why = "concrete", "non-abstract record with operations"
        elif body.strip():
            kind, why = "value", "data or value declaration"
        else:
            kind, why = "unknown", "empty or incomplete declaration"
        result.append(
            Declaration(
                "::".join(filter(None, scopes)), clean.count("\n", 0, match.start()) + 1, kind, why
            )
        )
    return result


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
        findings.append(("CPP003" if expected == ".hpp" else "CPP004", f"Use {expected}"))
    interfaces = []
    concrete = []
    for record in declarations(source):
        name = record.name.split("::")[-1]
        if record.classification == "abstract":
            if not name.endswith("If") and record.reason == "shared abstract base":
                continue
            interfaces.append(name)
            if not INTERFACE_NAME.fullmatch(name):
                findings.append(
                    (
                        "CPP001",
                        f"{name}: interface name must be PascalCase with If suffix",
                    )
                )
        elif name.endswith("If") and record.classification not in {"unknown"}:
            findings.append(("CPP005", f"{name}: concrete class must not end in If"))
        if record.classification == "concrete":
            concrete.append(record)
    if interfaces and not INTERFACE_FILE.fullmatch(path.stem):
        findings.append(("CPP002", "Interface filename must be snake_case ending in _if"))
    if interfaces or path.stem.endswith("_if"):
        for item in concrete:
            findings.append(
                ("CPP006", f"{path}:{item.line} {item.name} ({item.classification}): {item.reason}")
            )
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
