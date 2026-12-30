"""Validate native consumer paths, settings and matrices without executing tools."""

import argparse
from dataclasses import dataclass
from itertools import product
from pathlib import Path
from typing import Any

from forge_ci.native_dependencies import testing_policy
from forge_ci.policy import POLICY_VERSION


@dataclass(frozen=True)
class NativePolicy:
    """Validated native inputs for the quality dispatcher."""

    roots: list[str]
    variants: list[dict[str, Any]]
    documentation: dict[str, str] | None


def build_directory(root: Path, settings: dict[str, Any]) -> Path:
    """Validate build settings and return the shared build directory."""
    if settings.keys() - {
        "directory",
        "source_directory",
        "configuration",
        "compiler",
        "jobs",
        "analysis_jobs",
        "analysis_memory_mib",
        "_requested_jobs",
        "memory_mib",
        "warnings_as_errors",
        "sanitizer",
        "testing",
    }:
        raise ValueError("Unknown native build settings")
    testing_policy(settings.get("testing", {}))
    directory = settings.get("directory", "build/forge-ci")
    configuration = settings.get("configuration", "Debug")
    compiler = settings.get("compiler", "default")
    warnings = settings.get("warnings_as_errors", True)
    if not isinstance(directory, str) or not directory or Path(directory).is_absolute():
        raise ValueError("Build directory must be repository-relative")
    target = root / directory
    if target.resolve() != target or target == root or not target.is_relative_to(root):
        raise ValueError("Build directory must be a real subdirectory of the repository")
    if configuration not in ("Debug", "Release", "RelWithDebInfo", "MinSizeRel"):
        raise ValueError("Invalid CMake configuration")
    if compiler not in ("default", "gcc", "clang"):
        raise ValueError("Invalid compiler selection")
    if type(warnings) is not bool:
        raise ValueError("native.build.warnings_as_errors requires a boolean")
    for key in ("jobs", "analysis_jobs", "analysis_memory_mib"):
        if type(settings.get(key, 1)) is not int or settings.get(key, 1) < 1:
            raise ValueError(f"native.build.{key} requires a positive integer")
    memory = settings.get("memory_mib", 512)
    if type(memory) is not int or memory < 1:
        raise ValueError("native.build.memory_mib requires a positive integer")
    sanitizer = settings.get("sanitizer", "none")
    if sanitizer not in ("none", "address", "undefined", "thread", "address,undefined"):
        raise ValueError("Invalid or incompatible sanitizer profile")
    source = source_directory(root, settings)
    if target == source or source.is_relative_to(target):
        raise ValueError("Build directory must not contain the CMake source")
    return target


def source_directory(root: Path, settings: dict[str, Any]) -> Path:
    """Resolve a repository-relative CMake source directory without symlinks."""
    name = settings.get("source_directory", ".")
    if not isinstance(name, str) or not name or Path(name).is_absolute():
        raise ValueError("CMake source directory must be repository-relative")
    source = root / name
    if source.resolve() != source or not source.is_relative_to(root) or not source.is_dir():
        raise ValueError("CMake source directory must be a real repository directory")
    return source


def expand(root: Path, settings: dict[str, Any], matrix: dict[str, Any]) -> list[dict[str, Any]]:
    """Validate and expand compiler, configuration and sanitizer axes."""
    if matrix.keys() - {"compilers", "configurations", "sanitizers"}:
        raise ValueError("Unknown native matrix axis")
    base = build_directory(root, settings)
    axes: list[list[str]] = []
    for key, default in (
        ("compilers", settings.get("compiler", "default")),
        ("configurations", settings.get("configuration", "Debug")),
        ("sanitizers", settings.get("sanitizer", "none")),
    ):
        values = matrix.get(key, [default])
        if (
            not isinstance(values, list)
            or not values
            or any(not isinstance(value, str) for value in values)
        ):
            raise ValueError(f"Invalid native matrix axis: {key}")
        if len(set(values)) != len(values):
            raise ValueError(f"Duplicate native matrix axis: {key}")
        axes.append(values)
    variants: list[dict[str, Any]] = []
    for compiler, configuration, sanitizer in product(*axes):
        variant = dict(
            settings,
            compiler=compiler,
            configuration=configuration,
            sanitizer=sanitizer,
        )
        build_directory(root, variant)
        name = f"{compiler}-{configuration}-{sanitizer.replace(',', '+')}"
        variant["directory"] = str((base / name).relative_to(root))
        build_directory(root, variant)
        variants.append(variant)
    return variants


def source_directories(root: Path, roots: list[str]) -> list[Path]:
    """Validate explicitly configured native source directories."""
    if not roots:
        raise ValueError("Native source_roots must not be empty")
    directories: list[Path] = []
    for name in roots:
        directory = root / name
        if (
            not name
            or Path(name).is_absolute()
            or directory.resolve() != directory
            or not directory.is_relative_to(root)
            or not directory.is_dir()
        ):
            raise ValueError("Native source roots must be real repository directories")
        directories.append(directory)
    return directories


def parse_native_policy(
    root: Path,
    config: dict[str, Any],
    parser: argparse.ArgumentParser,
    *,
    workers: str | None = None,
) -> NativePolicy:
    """Apply the same native policy validation during init and quality execution."""
    if (
        type(config.get("schema_version")) is not int
        or config["schema_version"] != 1
        or config.get("language") not in {"c", "cpp"}
        or config.keys() - {"schema_version", "language", "native", "policy_version", "profile"}
    ):
        parser.error("Invalid native configuration schema")
    version = config.get("policy_version", 0)
    if type(version) is not int or version not in (0, POLICY_VERSION):
        parser.error("Unsupported policy_version")
    if config.get("profile", "library") not in ("library", "application"):
        parser.error("Invalid native profile")
    native = config.get("native")
    if (
        not isinstance(native, dict)
        or "source_roots" not in native
        or native.keys() - {"source_roots", "build", "matrix", "documentation", "testing"}
    ):
        parser.error("Native configuration requires source_roots")
    roots = native["source_roots"]
    if not isinstance(roots, list) or any(not isinstance(item, str) for item in roots):
        parser.error("Native source_roots must be a list of paths")
    source_directories(root, roots)
    settings = native.get("build", {})
    if not isinstance(settings, dict):
        parser.error("Native build settings must be a table")
    if "_requested_jobs" in settings:
        parser.error("Use --workers to request native workers")
    if "testing" in settings:
        parser.error("Use native.testing instead of native.build.testing")
    if "testing" in native:
        settings = {**settings, "testing": testing_policy(native["testing"])}
    if workers is not None and workers != "auto":
        if not workers.isdecimal() or int(workers) < 1:
            parser.error("workers must be auto or a positive integer")
        settings = {**settings, "_requested_jobs": int(workers)}
    build_directory(root, settings)
    matrix = native.get("matrix")
    if matrix is not None and not isinstance(matrix, dict):
        parser.error("Native matrix must be a table")
    variants = expand(root, settings, matrix) if matrix is not None else [settings]
    native_docs = native.get("documentation")
    if native_docs is not None:
        if (
            not isinstance(native_docs, dict)
            or native_docs.keys() - {"config", "profile"}
            or native_docs.get("profile", "development") not in ("development", "release")
            or "config" not in native_docs
            or not isinstance(native_docs["config"], str)
        ):
            parser.error(
                "Native documentation requires a config path and optional development/release profile"
            )
        path = root / native_docs["config"]
        if (
            Path(native_docs["config"]).is_absolute()
            or path.resolve() != path
            or not path.is_relative_to(root)
            or path == root
        ):
            parser.error("Native documentation config must be repository-local")
    elif version == POLICY_VERSION:
        parser.error("Policy requires native.documentation.config")
    return NativePolicy(roots, variants, native_docs)
