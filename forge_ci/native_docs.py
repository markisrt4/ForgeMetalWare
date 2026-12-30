"""Enforce native documentation through Doxygen and its complete XML inventory."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
import tomllib
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from forge_ci.cpp_naming import TOKEN
from forge_ci.environment import platform_tool
from forge_ci.native_adapter import sources
from forge_ci.native_diagnostics import progress, run_logged
from forge_ci.native_doc_generation import REQUIRED
from forge_ci.native_policy import parse_native_policy
from forge_ci.policy import (
    DOCUMENTATION_WARNING,
    documentation_status,
    severity_options,
    validate_severity,
)
from forge_core.process_control import run_owned


def _fingerprint(files: list[Path], settings: str, tool: str) -> str:
    """Include content, path identity, enforcement policy and Doxygen version."""
    version = run_owned([tool, "--version"], stdout=subprocess.PIPE, check=True, text=True)
    digest = hashlib.sha256(f"{tool}\0{version.stdout}\0{settings}".encode())
    if not version.stdout.strip() or not Path(tool).is_absolute() or not Path(tool).is_file():
        return ""
    package = Path(__file__).parent
    validators = [
        package / name
        for name in (
            "native_docs.py",
            "native_doc_generation.py",
            "native_policy.py",
            "native_adapter.py",
            "cpp_naming.py",
            "policy.py",
        )
    ]
    validators.extend(
        [
            package.parent / "forge_core/documentation.py",
            package.parent / "forge_ci_engine/source_scope.py",
            package / "native_diagnostics.py",
            package / "environment.py",
        ]
    )
    for file in [Path(tool).resolve(), *validators, *files]:
        digest.update(str(file).encode())
        digest.update(hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def _text(element: ET.Element, path: str) -> str:
    return " ".join("".join(node.itertext()).strip() for node in element.findall(path)).strip()


def _missing(node: ET.Element, kind: str) -> list[str]:
    """Check items omitted by warnings, including partially documented signatures."""
    missing = []
    if not any(
        _text(node, tag) for tag in ("briefdescription", "detaileddescription", "inbodydescription")
    ):
        missing.append(kind)
    if kind != "function":
        return missing
    documented = {
        name.text
        for item in node.findall(".//parameterlist[@kind='param']/parameteritem")
        if _text(item, "parameterdescription")
        for name in item.findall("parameternamelist/parametername")
    }
    for param in node.findall("param"):
        name = param.findtext("declname") or param.findtext("defname")
        if name and name not in documented and not _text(param, "briefdescription"):
            missing.append(f"@param {name}")
    result = re.sub(
        r"\b(static|inline|virtual|constexpr|consteval|friend|explicit)\b", "", _text(node, "type")
    ).strip()
    if (
        result
        and result != "void"
        and not (
            _text(node, ".//simplesect[@kind='return']")
            or _text(node, ".//parameterlist[@kind='retval']")
        )
    ):
        missing.append("@return")
    return missing


def _placeholders(
    root: Path, files: list[Path], symbols: dict[str, list[tuple[int, str]]]
) -> list[str]:
    """Report unresolved source fields even for private or Doxygen-hidden declarations."""
    issues = []
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        if REQUIRED not in text:
            continue
        relative = str(path.relative_to(root))
        declarations = sorted(symbols.get(relative, []))
        for token in TOKEN.finditer(text):
            comment = token.group()
            if REQUIRED not in comment or not comment.startswith(("/**", "/*!", "///", "//!")):
                continue
            first = text.count("\n", 0, token.start()) + 1
            last = first + comment.count("\n")
            trailing = comment.startswith(("///<", "//!<", "/**<", "/*!<"))
            candidates = [name for line, name in declarations if line >= last]
            if trailing:
                candidates = [name for line, name in declarations if line <= first][::-1]
            symbol = candidates[0] if candidates else "<unresolved declaration>"
            field = "@brief"
            for line, part in enumerate(comment.splitlines(), first):
                for match in re.finditer(
                    r"[@\\](?:(?:t?param)(?:\[[^]]+\])?\s+\w+|brief|returns?|retval)\b|FORGE_DOC_REQUIRED",
                    part,
                ):
                    if match.group() == REQUIRED:
                        issues.append(f"{relative}:{line}: {symbol}: {field}: replace {REQUIRED}")
                    else:
                        field = match.group()
    return issues


def _inventory(directory: Path, root: Path, profile: str, files: list[Path]) -> list[str]:
    """Inspect each declaration once even when file and namespace entries overlap."""
    issues = []
    seen: set[str] = set()
    symbols: dict[str, list[tuple[int, str]]] = {}
    index = directory / "index.xml"
    if index.resolve() != index or not index.is_file():
        raise ValueError("Unsafe or missing Doxygen XML index")
    for item in ET.parse(index).findall("compound"):
        kind = item.attrib["kind"]
        if kind not in {"file", "namespace", "class", "struct", "union", "interface"}:
            continue
        ref = item.attrib["refid"]
        path = directory / f"{ref}.xml"
        if (
            not ref
            or Path(ref).name != ref
            or path.parent != directory
            or path.resolve() != path
            or not path.is_file()
        ):
            raise ValueError("Unsafe Doxygen XML reference")
        compound = ET.parse(path).find("compounddef")
        if compound is None:
            raise ValueError(f"Missing Doxygen compound definition: {ref}")
        for node in [compound, *compound.findall("sectiondef/memberdef")]:
            location = node.find("location")
            file = location.get("file", "") if location is not None else ""
            relative = file.removeprefix(str(root) + "/")
            line = location.get("line", "?") if location is not None else "?"
            name = (
                node.findtext("qualifiedname")
                or node.findtext("name")
                or node.findtext("compoundname")
            )
            if node.attrib["kind"] not in {"namespace", "file"} and name and line.isdigit():
                symbols.setdefault(relative, []).append((int(line), name))
            if profile == "development" and (
                node.get("prot") == "private" or compound.get("prot") == "private"
            ):
                continue
            category = node.attrib["kind"]
            if category in {"file", "namespace", "friend"} or node.attrib["id"] in seen:
                continue
            seen.add(node.attrib["id"])
            missing = _missing(node, category)
            for field in missing:
                issues.append(f"{relative}:{line}: {name}: document {field}")
    return issues + _placeholders(root, files, symbols)


def documentation(
    root: Path,
    roots: list[str],
    config: str,
    severity: dict[str, str] | None = None,
    *,
    profile: str = "development",
    html: bool = False,
    output: Path | None = None,
    cache: bool = True,
) -> int:
    """Validate all tracked declarations. Release additionally covers private API."""
    path = root / config
    if (
        Path(config).is_absolute()
        or path.resolve() != path
        or not path.is_relative_to(root)
        or not path.is_file()
    ):
        raise ValueError("Doxygen configuration must be a repository-local file")
    if profile not in {"development", "release"}:
        raise ValueError("Expected development or release documentation profile")
    executable = platform_tool("doxygen")
    if executable is None:
        raise ValueError("doxygen is required for native documentation")
    files = sources(root, roots)
    output = output or root / "build/forge-ci/documentation"
    if output.resolve() != output or output == root or root.is_relative_to(output):
        raise ValueError("Unsafe Doxygen build directory")
    if any(re.search(r'["\n\r\\]|\$\(', str(file)) for file in [*files, output]):
        raise ValueError("Unsupported Doxygen input or output path")
    output.mkdir(parents=True, exist_ok=True)
    content = path.read_text(encoding="utf-8")
    inputs = " ".join(f'"{file}"' for file in files)
    settings = (
        content
        + "\n\n"
        + "\n".join(
            (
                f"INPUT = {inputs}",
                "FILE_PATTERNS = *",
                "EXCLUDE =",
                "EXCLUDE_PATTERNS =",
                "EXCLUDE_SYMBOLS =",
                "EXTRACT_ALL = NO",
                "EXTRACT_STATIC = YES",
                "EXTRACT_PRIV_VIRTUAL = " + ("YES" if profile == "release" else "NO"),
                "EXTRACT_PRIVATE = " + ("YES" if profile == "release" else "NO"),
                "HIDE_UNDOC_MEMBERS = NO",
                "HIDE_UNDOC_CLASSES = NO",
                "QUIET = YES",
                "WARNINGS = YES",
                "WARN_IF_UNDOCUMENTED = YES",
                "WARN_IF_DOC_ERROR = YES",
                "WARN_IF_INCOMPLETE_DOC = YES",
                "WARN_NO_PARAMDOC = YES",
                "WARN_AS_ERROR = FAIL_ON_WARNINGS" if severity is None else "WARN_AS_ERROR = NO",
                'WARN_FORMAT = "$file:$line: $text"',
                f'OUTPUT_DIRECTORY = "{output}"',
                "HTML_OUTPUT = html",
                "GENERATE_HTML = " + ("YES" if html else "NO"),
                "GENERATE_LATEX = NO",
                "GENERATE_MAN = NO",
                "GENERATE_RTF = NO",
                "GENERATE_XML = NO",
                "GENERATE_DOCBOOK = NO",
                "GENERATE_PERLMOD = NO",
                "GENERATE_TAGFILE =",
                "GENERATE_HTMLHELP = NO",
                "GENERATE_QHP = NO",
                "GENERATE_ECLIPSEHELP = NO",
                "GENERATE_DOCSET = NO",
            )
        )
        + "\n"
    )
    stamp = output / f"{profile}.sha256"
    if (
        stamp.is_symlink()
        or (stamp.exists() and not stamp.is_file())
        or (output / "html").is_symlink()
    ):
        raise ValueError("Unsafe documentation output")
    if html and any(item.is_symlink() for item in (output / "html").rglob("*")):
        raise ValueError("Unsafe documentation HTML output")
    cache = (
        cache
        and not html
        and not re.search(
            r"(?m)^\s*(?:@INCLUDE|(?:INPUT_FILTER|FILTER_PATTERNS|FILTER_SOURCE_PATTERNS|TAGFILES|EXAMPLE_PATH|IMAGE_PATH|INCLUDE_PATH|LAYOUT_FILE|CITE_BIB_FILES|CLANG_DATABASE_PATH|HTML_HEADER|HTML_FOOTER)\s*\+?=\s*\S)|\$\(",
            content,
        )
    )

    def identity(inputs: list[Path]) -> str:
        try:
            policy = root / "forge-ci.toml"
            if policy.is_symlink():
                return ""
            tracked = [path, *inputs]
            if policy.exists():
                tracked.append(policy)
            for source in inputs:
                if re.search(
                    rb"[@\\](?:include|snippet|verbinclude|htmlinclude|dontinclude|image)\b",
                    source.read_bytes(),
                ):
                    return ""
            options = json.dumps([config, profile, roots, severity], sort_keys=True)
            return _fingerprint(tracked, settings + options, executable)
        except (OSError, subprocess.SubprocessError):
            return ""

    key = identity(files) if cache else ""
    if key and stamp.is_file() and stamp.read_bytes() == key.encode():
        progress(f"Doxygen {profile}: cached ({len(files)} files)")
        return 0
    stamp.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(dir=output, prefix="scan-") as work:
        scan = Path(work)
        log = scan / "warnings.log"
        primary = settings + f'WARN_LOGFILE = "{log}"\n'
        if not html:
            primary += f'GENERATE_XML = YES\nXML_OUTPUT = "{scan / "strict"}"\n'
        status = run_logged(
            subprocess.run,
            [executable, "-"],
            input=primary,
            text=True,
            cwd=root,
            check=False,
        ).returncode
        warnings = log.read_text(errors="replace").splitlines() if log.exists() else []
        for warning in dict.fromkeys(warnings):
            if warning.strip():
                progress(warning.removeprefix(str(root) + "/"))
        inventory = settings + (
            f'OUTPUT_DIRECTORY = "{scan}"\nXML_OUTPUT = xml\nGENERATE_XML = YES\n'
            "GENERATE_HTML = NO\nEXTRACT_ALL = YES\nWARNINGS = NO\n"
            "WARN_AS_ERROR = NO\nWARN_LOGFILE =\n"
        )
        scan_status = run_logged(
            subprocess.run,
            [executable, "-"],
            input=inventory,
            text=True,
            cwd=root,
            check=False,
        ).returncode
        if scan_status:
            progress("Doxygen inventory failed. Check the configuration and source roots.")
            return 1
        try:
            issues = _inventory(scan / "xml", root, profile, files)
        except (ET.ParseError, KeyError) as exc:
            raise ValueError("Malformed Doxygen XML inventory") from exc
        for issue in issues:
            progress(issue)
        if status or issues or warnings:
            progress(
                f"Doxygen {profile}: {len(warnings)} diagnostic lines, {len(issues)} incomplete declarations"
            )
            if status or severity is None or any(REQUIRED in issue for issue in issues):
                return 1
            return documentation_status(warnings + issues, severity_options(severity))
        if key:
            if path.read_text(encoding="utf-8") != content or identity(sources(root, roots)) != key:
                raise ValueError("Documentation inputs changed during validation. Retry.")
            candidate = scan / "success"
            candidate.write_text(key)
            candidate.replace(stamp)
    progress(f"Doxygen {profile}: validated {len(files)} files")
    return 0


def main() -> int:
    """Run the same validation engine from an opt-in CMake target."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--profile", choices=("development", "release"))
    args = parser.parse_args()
    root = args.root.resolve()
    try:
        settings = tomllib.loads((root / "forge-ci.toml").read_text())
        severity = settings.get("severity")
        validate_severity(settings.get("severity", {}), parser)
        config: dict[str, Any] = {
            key: settings[key]
            for key in ("schema_version", "native", "profile", "policy_version")
            if key in settings
        }
        language = settings.get("language")
        config["language"] = "cpp" if language == "mixed" else language
        native = parse_native_policy(root, config, parser)
        policy = native.documentation or {}
        scope = args.profile or policy.get("profile", "development")
        status = documentation(
            root,
            native.roots,
            policy.get("config", "Doxyfile"),
            severity,
            output=args.output.absolute(),
            profile=scope,
            cache=scope != "release",
        )
        return 0 if status == DOCUMENTATION_WARNING else status
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
