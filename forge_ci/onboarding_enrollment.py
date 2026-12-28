"""Prepare reviewable, manual-first registry enrollment changes."""

import json
import re
import tomllib
from pathlib import Path

from forge_ci.registry import static_profile, valid_repository


def enroll(
    registry: Path,
    repository: str,
    branch: str,
    module_root: str,
    docs: str,
    *,
    language: str = "python",
    quality_extras: list[str] | None = None,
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
    if not re.fullmatch(
        r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*",
        module_root,
    ) or docs not in {"interfaces", "docstrings"}:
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
    entry: dict[str, object] = {
        "adapter": adapter,
        "enabled": False,
        "agent_dispatch": False,
        "static": {"root": module_root, "docs": docs, "size_exceptions": False},
        "documentation": {
            "doxygen_docstrings": True,
            "interface_contracts": True,
            "markdown_links": True,
            "mermaid_legends": True,
            "mermaid_legend_class": "forge-diagram-legend",
        },
    }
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
    addition = (
        f"\n[repositories.{json.dumps(name)}]\n"
        f'adapter = "{adapter}"\nenabled = false\nagent_dispatch = false\n'
        f"static = {{ root = {json.dumps(module_root)}, docs = {json.dumps(docs)}, "
        "size_exceptions = false }\n"
        "documentation = { doxygen_docstrings = true, interface_contracts = true, "
        "markdown_links = true, mermaid_legends = true, "
        'mermaid_legend_class = "forge-diagram-legend" }\n'
    )
    if validation_only:
        addition += f"branches = {json.dumps([branch])}\n"
    else:
        addition += f'release = {{ branch = {json.dumps(branch)}, pins = "installer" }}\n'
    if quality_extras is not None:
        addition += f"quality_extras = {json.dumps(quality_extras)}\n"
    if language == "mixed":
        addition += "native_validation = true\n"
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
