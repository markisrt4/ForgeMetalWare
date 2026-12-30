"""Prepare reviewable, manual-first registry enrollment changes."""

import json
import re
import tomllib
from pathlib import Path
from typing import Any

from forge_ci.registry import static_profile, valid_repository
from forge_release.registry import validate_roots


def enroll(
    registry: Path,
    repository: str,
    branch: str,
    module_root: str,
    docs: str,
    *,
    language: str = "python",
    quality_extras: list[str] | None = None,
    module_roots: list[str] | None = None,
    native_roots: list[str] | None = None,
    validation_only: bool = False,
) -> bool:
    """Append an explicit consumer enrollment without replacing existing policy."""
    if not valid_repository(repository):
        raise ValueError("Invalid repository")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]*", branch):
        raise ValueError("Invalid branch")
    if ".." in branch or "//" in branch or branch.endswith(("/", ".")):
        raise ValueError("Invalid branch")
    if any(part.startswith(".") or part.endswith(".lock") for part in branch.split("/")):
        raise ValueError("Invalid branch")
    validate_roots([module_root], allow_dot=language in ("c", "cpp"))
    if docs not in {"interfaces", "docstrings"}:
        raise ValueError("Invalid static profile")
    if registry.is_symlink():
        raise ValueError("Registry must not be a symlink")
    original = registry.read_text(encoding="utf-8")
    config = tomllib.loads(original)
    if config.get("schema_version") != 1:
        raise ValueError("Unsupported registry schema")
    if language not in {"python", "c", "cpp", "mixed"}:
        raise ValueError("Unsupported enrollment language")
    adapter = "python" if language in {"python", "mixed"} else "native"
    name = repository.split("/")[1]
    static: dict[str, Any] = {"docs": docs, "size_exceptions": False}
    if adapter == "native":
        static["docs"] = "none"
    elif language == "python" and module_roots in (None, [module_root]):
        static["root"] = module_root
    else:
        static["roots"] = validate_roots([module_root] if module_roots is None else module_roots)
    if language != "python":
        static["native_roots"] = validate_roots(
            [module_root] if native_roots is None else native_roots, allow_dot=True
        )
    if "root" not in static:
        static["language"] = language
    entry: dict[str, Any] = {
        "adapter": adapter,
        "enabled": False,
        "agent_dispatch": False,
        "static": static,
        "documentation": {
            "doxygen_docstrings": True,
            "interface_contracts": True,
            "markdown_links": True,
            "mermaid_legends": True,
            "mermaid_legend_class": "forge-diagram-legend",
        },
    }
    if adapter == "native":
        del entry["documentation"]
    if validation_only:
        entry["branches"] = [branch]
    else:
        entry["release"] = {"branch": branch, "pins": "installer"}
    if quality_extras is not None:
        if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name) for name in quality_extras):
            raise ValueError("Invalid automatic quality extras")
        entry["quality_extras"] = quality_extras
    if language == "mixed":
        entry["native_validation"] = True
    existing = config["repositories"].get(name)
    if existing is not None:
        if existing != entry:
            raise ValueError("Existing enrollment differs; review manually")
        return False
    addition = f"\n[repositories.{json.dumps(name)}]\n"
    for key, value in entry.items():
        if isinstance(value, dict):
            fields = ", ".join(f"{k} = {json.dumps(v)}" for k, v in value.items())
            addition += f"{key} = {{ {fields} }}\n"
        else:
            addition += f"{key} = {json.dumps(value)}\n"
    candidate = original.rstrip() + "\n" + addition
    if tomllib.loads(candidate)["repositories"][name] != entry:
        raise ValueError("Generated enrollment mismatch")
    # Exclusive creation avoids overwriting an unrelated review artifact.
    output = registry.with_name(registry.name + ".onboarding")
    if output.is_symlink():
        raise ValueError("Onboarding proposal must not be a symlink")
    if output.exists():
        if output.read_text(encoding="utf-8") != candidate:
            raise ValueError("Existing onboarding proposal differs")
        return False
    with output.open("x", encoding="utf-8") as stream:
        stream.write(candidate)
    static_profile(output, name)
    return True
