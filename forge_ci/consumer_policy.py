"""Generate and preflight consumer policies without modifying existing choices."""

import argparse
import copy
import json
import re
import tomllib
from pathlib import Path
from typing import Any, NoReturn

from forge_ci.consumer_filesystem import replace_checked
from forge_ci.native_policy import NativePolicy, parse_native_policy
from forge_ci.policy import (
    DEFAULT_MODULE_LIMIT,
    MANDATORY_STAGES,
    POLICY_VERSION,
    TOOL_VERSIONS,
    validate_severity,
)
from forge_ci.python_policy import PythonPolicy, parse_python_policy
from forge_ci_engine.source_scope import scope_settings, validation_scope

NATIVE_SUFFIXES = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx"}
CPP_SUFFIXES = {".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"}


class PolicyParser(argparse.ArgumentParser):
    """Report invalid policy settings as ordinary actionable exceptions."""

    def error(self, message: str) -> NoReturn:
        raise ValueError(message)


def preflight_policy(
    root: Path, settings: dict[str, Any], *, planned_manifest: bool = False
) -> None:
    """Use the same language-specific policy parsers as quality execution."""
    _parse_policy(root, settings, planned_manifest=planned_manifest, action="validate")


def _parse_policy(
    root: Path, settings: dict[str, Any], *, planned_manifest: bool, action: str
) -> tuple[PythonPolicy | None, NativePolicy | None]:
    from forge_ci.consumer import safe_inputs, validate_settings

    python = None
    native = None

    config = copy.deepcopy(settings)
    scope_settings(config.pop("scope", {}))
    safe_inputs(root, "pyproject.toml", "forge-ci.toml")
    validate_settings(root, config)
    config.pop("consumer", None)
    display = config.pop("display", {})
    if (
        not isinstance(display, dict)
        or display.keys() - {"mode"}
        or display.get("mode", "standard") not in ("standard", "advanced")
    ):
        raise ValueError("Display configuration requires mode standard or advanced")
    severity = config.pop("severity", {})
    parser = PolicyParser()
    validate_severity(severity, parser)
    language = config.get("language")
    if language in {"python", "mixed"}:
        python_config = config.copy()
        if language == "mixed":
            python_config.pop("native", None)
        python_config["language"] = "python"
        python = parse_python_policy(
            root,
            python_config,
            parser,
            action=action,
            severity=severity,
            planned_manifest=planned_manifest,
        )
        quality = settings.get("quality", {})
        for name in quality.get("module_roots") or [quality.get("module_root", ".")]:
            if (root / name).resolve() != root / name:
                raise ValueError(f"Indirect Python source root: {name}")
        if not planned_manifest:
            from forge_ci.revisions import declarations, selected_extras

            declarations(root, selected_extras(root, config=settings))
    if language in {"c", "cpp", "mixed"}:
        native_config = (
            {
                "schema_version": config.get("schema_version"),
                "language": "cpp",
                "profile": config.get("profile", "library"),
                "native": config.get("native"),
            }
            if language == "mixed"
            else config
        )
        native = parse_native_policy(root, native_config, parser)
    return python, native


def provisioning_inputs(root: Path, settings: dict[str, Any]) -> dict[str, Any]:
    """Project the validated setup plan onto requirements shared by both setup modes."""
    from forge_ci.consumer import hooks
    from forge_ci.provision import configured_arguments, tool_requirements
    from forge_ci.revisions import selected_extras

    # Direct setup can select extras on the command line. Its actual selection
    # is bound separately, including the distinction between tool-only and [].
    extras = selected_extras(root, config=settings)
    consumer = settings.get("consumer", {})
    config: dict[str, Any] = {**settings, "consumer": {**consumer, "extras": list(extras)}}
    legacy = "schema_version" not in settings
    if legacy:
        config["schema_version"] = 1
        config.setdefault("language", "python")
    python, native = _parse_policy(root, config, planned_manifest=legacy, action="setup")
    inputs: dict[str, Any] = {
        "schema": settings.get("schema_version"),
        "language": config["language"],
        "profile": config.get("profile", "library"),
        "extras": extras,
        "setup": hooks(consumer, "setup"),
        "pins": TOOL_VERSIONS,
    }
    if "provision" in consumer:
        provision = consumer["provision"]
        inputs["provision"] = {
            "standard": configured_arguments(provision, termux=False),
            "termux": configured_arguments(provision, termux=True),
            "checkout_import": provision.get("checkout_import"),
        }
    if python:
        docs = config.get("documentation", {})
        inputs.update(
            tools=tool_requirements(python.testing, build=python.requires_build),
            constraints=python.provisioning.get("constraints"),
            termux_no_deps=python.provisioning.get("termux_no_deps", False),
            doxygen=docs.get("doxygen_generate", False),
            doxygen_version=docs.get("doxygen_version"),
        )
    if native:
        testing = native.variants[0].get("testing", {})
        inputs.update(
            gtest=testing.get("gtest", "off"),
            gmock=testing.get("gmock", False),
            native_docs=native.documentation is not None,
            toolchains=sorted(
                {
                    (variant.get("compiler", "default"), variant.get("sanitizer", "none"))
                    for variant in native.variants
                }
            ),
        )
    return inputs


def defaults(
    language: str,
    profile: str,
    python_roots: list[str],
    native_roots: list[str],
    cmake_directory: str,
    extras: list[str],
) -> dict[str, Any]:
    """Construct the canonical complete policy for the chosen project layout."""
    settings: dict[str, Any] = {
        "schema_version": 1,
        "policy_version": POLICY_VERSION,
        "language": language,
        "profile": profile,
        "scope": {"exclude": [], "subsystems": []},
    }
    if language in {"python", "mixed"}:
        roots: dict[str, Any] = (
            {"module_root": python_roots[0]}
            if len(python_roots) == 1
            else {"module_roots": python_roots}
        )
        settings.update(
            quality={
                **roots,
                "max_module_lines": DEFAULT_MODULE_LIMIT,
                "module_size": "advisory",
                "stages": [
                    stage
                    for stage in MANDATORY_STAGES
                    if profile != "application" or stage != "build"
                ],
            },
            documentation={
                "doxygen_docstrings": True,
                "interface_contracts": True,
                "markdown_links": True,
                "mermaid_legends": True,
                "mermaid_legend_class": "forge-diagram-legend",
            },
            diagnostics={"persist_logs": True, "clipboard_on_failure": True},
            testing={"parallel": False, "distribution": "loadfile"},
        )
    if language in {"c", "cpp", "mixed"}:
        settings["native"] = {
            "source_roots": native_roots,
            "build": {"source_directory": cmake_directory},
            "documentation": {"config": "Doxyfile"},
        }
    settings["consumer"] = {"extras": extras}
    return settings


def _tables(settings: dict[str, Any], prefix: str = "") -> list[tuple[str, dict[str, Any]]]:
    """Flatten controlled policy tables into scalar records."""
    tables = [
        (prefix, {key: value for key, value in settings.items() if not isinstance(value, dict)})
    ]
    for key, value in settings.items():
        if isinstance(value, dict):
            tables.extend(_tables(value, f"{prefix}.{key}" if prefix else key))
    return tables


def _lines(values: dict[str, Any]) -> str:
    return "".join(
        f"{key} = {json.dumps(value, ensure_ascii=False)}\n" for key, value in values.items()
    )


def render_policy(settings: dict[str, Any]) -> str:
    """Serialize canonical defaults as valid readable TOML."""
    return "\n".join(
        (f"[{table}]\n" if table else "") + _lines(values)
        for table, values in _tables(settings)
        if values
    )


def _contains(previous: dict[str, Any], updated: dict[str, Any]) -> bool:
    return all(
        key in updated
        and (
            isinstance(updated[key], dict) and _contains(value, updated[key])
            if isinstance(value, dict)
            else type(updated[key]) is type(value) and updated[key] == value
        )
        for key, value in previous.items()
    )


def complete_policy(original: str, suggested: dict[str, Any]) -> str:
    """Insert missing keys only, preserving existing values, comments and formatting."""
    previous = tomllib.loads(original)
    result = original
    for table, values in _tables(suggested):
        current: Any = tomllib.loads(result)
        for part in table.split(".") if table else ():
            current = current.get(part, {}) if isinstance(current, dict) else None
        if not isinstance(current, dict):
            raise TypeError(f"Cannot extend existing non-table policy setting: {table}")
        missing = {key: value for key, value in values.items() if key not in current}
        if table == "quality" and ("module_review" in current or "max_module_lines" in current):
            missing.pop("module_size", None)
        # Existing singular or plural roots are equally valid.
        if table == "quality" and ("module_root" in current or "module_roots" in current):
            missing.pop("module_root", None)
            missing.pop("module_roots", None)
        if not missing:
            continue
        headings = list(re.finditer(r"(?m)^\s*\[([^]\r\n]+)\]\s*(?:#.*)?$", result))
        start = next((i for i, match in enumerate(headings) if match.group(1) == table), None)
        if not table:
            position = headings[0].start() if headings else len(result)
        elif start is None:
            if current:
                raise ValueError(
                    f"Cannot extend inline or nonstandard table [{table}]; preserve it manually"
                )
            result = result.rstrip("\n") + f"\n\n[{table}]\n" + _lines(missing)
            continue
        else:
            position = headings[start + 1].start() if start + 1 < len(headings) else len(result)
        before, after = result[:position], result[position:]
        separator = "" if not before or before.endswith("\n") else "\n"
        result = before + separator + _lines(missing) + after
    try:
        updated = tomllib.loads(result)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"Cannot safely extend existing policy: {exc}") from exc
    if not _contains(previous, updated):
        raise ValueError("Policy update would change an existing value")
    return result


def _infer_roots(files: list[Path], *, python: bool) -> list[str]:
    """Prefer src/ or flat package directories; allow single-file layouts."""
    if python:
        packages = sorted(
            {
                path.parts[0]
                for path in files
                if len(path.parts) == 2
                and path.name == "__init__.py"
                and path.parts[0] not in {"tests", "ci", "scripts"}
            }
        )
        if any(path.parts[0] == "src" and path.suffix == ".py" for path in files):
            return ["src"]
        if packages and not any(len(path.parts) == 1 and path.suffix == ".py" for path in files):
            return packages
        return ["."]
    roots = sorted({path.parts[0] for path in files if len(path.parts) > 1})
    return ["."] if any(len(path.parts) == 1 for path in files) or not roots else roots


def _create_exclusive(path: Path, content: str) -> None:
    stream = path.open("x", encoding="utf-8")
    try:
        with stream:
            stream.write(content)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def minimal_manifest(root: Path, roots: list[str], profile: str) -> str:
    """Generate local metadata without guessing dependencies or publishing settings."""
    name = re.sub(r"[^A-Za-z0-9]+", "-", root.name).strip("-") or "local-project"
    metadata = f'[project]\nname = "{name}"\nversion = "0.0.0"\n'
    if profile == "library":
        metadata = (
            '[build-system]\nrequires = ["setuptools>=77"]\n'
            'build-backend = "setuptools.build_meta"\n\n' + metadata
        )
    return (
        metadata + "\n[tool.ruff]\nline-length = 100\n"
        '[tool.ruff.lint]\nextend-select = ["E4", "E7", "E9", "F", "B", "I"]\n'
        f"\n[tool.mypy]\nstrict = true\nfiles = {json.dumps(roots)}\n"
    )


def policy_plan(
    root: Path,
    *,
    language: str | None = None,
    profile: str | None = None,
    python_roots: list[str] | None = None,
    native_roots: list[str] | None = None,
    cmake_directory: str | None = None,
    fallback_language: str | None = None,
    update: bool = False,
) -> tuple[str | None, str, dict[Path, str]]:
    """Generate or complete a preflight-validated policy without running project code."""
    root = root.resolve(strict=True)
    config = root / "forge-ci.toml"
    if config.is_symlink() or (config.exists() and not config.is_file()):
        raise ValueError("Unsafe consumer policy path")
    original = config.read_text(encoding="utf-8") if config.exists() else None
    if original is not None and not update:
        raise ValueError(
            "forge-ci.toml already exists; use init --update --dry-run to review additions"
        )
    previous = tomllib.loads(original) if original is not None else {}
    scope = validation_scope(root, root)
    owned = list(scope.files)
    manifest = root / "pyproject.toml"
    if manifest.is_symlink() or (manifest.exists() and not manifest.is_file()):
        raise ValueError("Unsafe pyproject.toml")
    project = tomllib.loads(manifest.read_text()).get("project", {}) if manifest.is_file() else {}
    native_files = [path for path in owned if path.suffix.lower() in NATIVE_SUFFIXES]
    cmake_files = [path for path in owned if path.name == "CMakeLists.txt"]
    native_settings = previous.get("native", {})
    if not isinstance(native_settings, dict) or not isinstance(project, dict):
        raise TypeError("Invalid native or Python project metadata")
    existing_build = native_settings.get("build", {})
    if not isinstance(existing_build, dict):
        raise TypeError("native.build must be a table")
    if cmake_directory is None:
        if "." in {str(path.parent) for path in cmake_files}:
            cmake_directory = "."
        elif len(cmake_files) == 1:
            cmake_directory = cmake_files[0].parent.as_posix()
        else:
            cmake_directory = existing_build.get("source_directory", ".")
    cpp = any(path.suffix.lower() in CPP_SUFFIXES for path in native_files)
    sources = [path for path in owned if path.suffix in {".py", ".pyi"}]
    product_sources = [
        path for path in sources if path.parts[0] not in {"tests", "scripts", "ci", "tools"}
    ]
    python = bool(project or product_sources or (manifest.is_file() and not cmake_files))
    if cmake_files and not native_files:
        cmake = (root / cmake_files[0]).read_text(errors="replace")
        cpp = not re.search(r"(?i)\bLANGUAGES\s+C\s*\)", cmake)
    if not (python or cmake_files or native_files or language or previous.get("language")):
        if fallback_language is None:
            raise ValueError("Cannot infer repository language; specify --language")
        language = fallback_language
        profile = profile or "application"
    language = (
        language
        or previous.get("language")
        or ("mixed" if python and cmake_files else "python" if python else "cpp" if cpp else "c")
    )
    application = (
        bool(product_sources)
        and not project
        and not any(path.name == "__init__.py" and path.parts[0] != "tests" for path in sources)
    )
    if language in {"c", "cpp"}:
        application = False
    profile = profile or previous.get("profile", "application" if application else "library")
    if language not in {"python", "mixed", "cpp", "c"} or profile not in {"library", "application"}:
        raise ValueError("Select a supported language and project profile")
    if (
        previous.get("language", language) != language
        or previous.get("profile", profile) != profile
    ):
        raise ValueError("Update cannot replace the existing language or profile")
    extras = sorted(set(project.get("optional-dependencies", {})) & {"dev", "quality"})
    suggested = defaults(
        language,
        profile,
        python_roots or _infer_roots(owned, python=True),
        native_roots or _infer_roots(native_files, python=False),
        cmake_directory,
        extras,
    )
    if original is not None:
        # Existing documentation choices and native build directory remain authoritative.
        if "doxygen_root" in previous:
            suggested.get("documentation", {})["doxygen_docstrings"] = True
        content = complete_policy(original, suggested)
    else:
        content = render_policy(suggested)
    settings = tomllib.loads(content)
    auxiliary: dict[Path, str] = {}
    if language in {"python", "mixed"} and not manifest.exists():
        quality = settings["quality"]
        roots = quality.get("module_roots") or [quality["module_root"]]
        auxiliary[manifest] = minimal_manifest(root, roots, profile)
        tomllib.loads(auxiliary[manifest])
        if settings["consumer"]["extras"]:
            raise ValueError("Declare selected optional dependencies in pyproject.toml first")
    preflight_policy(root, settings, planned_manifest=manifest in auxiliary)
    if language in {"c", "cpp", "mixed"}:
        native = settings["native"]
        source = root / native.get("build", {}).get("source_directory", ".") / "CMakeLists.txt"
        if source.is_symlink() or not source.is_file():
            raise ValueError(f"Missing CMakeLists.txt: {source}; specify --cmake-directory")
        documentation = native.get("documentation", {})
        doxyfile = root / documentation.get("config", "Doxyfile")
        for path, default in (
            (root / ".clang-format", "BasedOnStyle: LLVM\n"),
            (
                doxyfile,
                "PROJECT_NAME = Consumer\nGENERATE_HTML = NO\nGENERATE_LATEX = NO\nQUIET = YES\n",
            ),
        ):
            if not path.resolve().is_relative_to(root) or path.resolve() != path:
                raise ValueError(f"Unsafe native configuration path: {path}")
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise ValueError(f"Unsafe native configuration file: {path}")
            if not path.exists():
                if not path.parent.is_dir():
                    raise ValueError(f"Missing configuration directory: {path.parent}")
                auxiliary[path] = default
    return original, content, auxiliary


def initialize(root: Path, *, dry_run: bool = False, **options: Any) -> int:
    """Apply a reviewed policy plan and roll back newly created files on failure."""
    root = root.resolve(strict=True)
    config = root / "forge-ci.toml"
    original, content, auxiliary = policy_plan(root, **options)
    settings = tomllib.loads(content)
    previous = tomllib.loads(original or "")
    for key in ("language", "profile"):
        origin = "existing" if key in previous else "explicit" if options.get(key) else "detected"
        print(f"{key} = {settings[key]} ({origin})")
    consumer = previous.get("consumer", {})
    origin = "existing" if "extras" in consumer else "detected"
    print(f"consumer.extras = {settings['consumer']['extras']} ({origin})")
    operation = "create" if original is None else "preserve" if content == original else "extend"
    print(f"{operation} forge-ci.toml")
    for path in auxiliary:
        print(f"create {path.relative_to(root)}")
    if dry_run:
        print(f"--- {config.relative_to(root)} ---\n{content}", end="")
        for path, value in auxiliary.items():
            print(f"--- {path.relative_to(root)} ---\n{value}", end="")
        print("Policy preflight passed; no files written.")
        return 0
    created: list[Path] = []
    try:
        for path, value in auxiliary.items():
            _create_exclusive(path, value)
            created.append(path)
        if original is None:
            _create_exclusive(config, content)
        elif original != content:
            replace_checked(config, original, content)
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    print(f"Policy preflight passed: {config}")
    return 0
