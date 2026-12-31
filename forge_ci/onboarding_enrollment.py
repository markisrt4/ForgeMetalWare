"""Prepare reviewable, manual-first registry enrollment changes."""

import json
import re
import tomllib
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from forge_ci.registry import static_profile, valid_repository
from forge_release.registry import validate_roots


def validate_branch(branch: str) -> None:
    """Only accept unambiguous Git branch names."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]*", branch):
        raise ValueError("Invalid branch")
    if ".." in branch or "//" in branch or branch.endswith(("/", ".")):
        raise ValueError("Invalid branch")
    if any(part.startswith(".") or part.endswith(".lock") for part in branch.split("/")):
        raise ValueError("Invalid branch")


def enrollment(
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
    release_branch: str | None = None,
) -> dict[str, Any]:
    """Prepare one disabled entry independent of registry publication."""
    if not valid_repository(repository):
        raise ValueError("Invalid repository")
    validate_branch(branch)
    validate_roots([module_root], allow_dot=language in ("c", "cpp"))
    if docs not in {"interfaces", "docstrings"}:
        raise ValueError("Invalid static profile")
    if language not in {"python", "c", "cpp", "mixed"}:
        raise ValueError("Unsupported enrollment language")
    adapter = "python" if language in {"python", "mixed"} else "native"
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
    if release_branch is not None:
        validate_branch(release_branch)
        entry["release"] = {"branch": release_branch, "pins": "installer"}
    if quality_extras is not None:
        if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name) for name in quality_extras):
            raise ValueError("Invalid automatic quality extras")
        entry["quality_extras"] = quality_extras
    if language == "mixed":
        entry["native_validation"] = True
    return entry


def render(name: str, entry: dict[str, Any]) -> str:
    """Serialize one flat registry entry deterministically."""
    addition = f"\n[repositories.{json.dumps(name)}]\n"
    for key, value in entry.items():
        if isinstance(value, dict):
            fields = ", ".join(f"{k} = {json.dumps(v)}" for k, v in value.items())
            addition += f"{key} = {{ {fields} }}\n"
        else:
            addition += f"{key} = {json.dumps(value)}\n"
    return addition


def propose(
    registry: Path, entries: dict[str, dict[str, Any]], *, apply: bool = False
) -> tuple[str, bool]:
    """Review the complete delta before creating one exclusive proposal."""
    if registry.is_symlink():
        raise ValueError("Registry must not be a symlink")
    original = registry.read_bytes()
    config = tomllib.loads(original.decode())
    if type(config.get("schema_version")) is not int or config["schema_version"] != 1:
        raise ValueError("Unsupported registry schema")
    live = config["repositories"]
    if not isinstance(live, dict):
        raise ValueError("Invalid registry")
    known = {key.casefold(): key for key in live}
    additions = ""
    for name, entry in sorted(entries.items()):
        if not valid_repository("owner/" + name) or entry.get("enabled") is not False:
            raise ValueError("Invalid disabled proposal")
        if name.casefold() in known:
            if known[name.casefold()] != name or live.get(name) != entry:
                raise ValueError("Existing enrollment differs; review manually")
            continue
        known[name.casefold()] = name
        additions += render(name, entry)
    if not additions:
        return "", False
    candidate = original + (b"" if original.endswith(b"\n") else b"\n") + additions.encode()
    if tomllib.loads(candidate.decode())["repositories"] != live | entries:
        raise ValueError("Generated enrollment mismatch")
    output = registry.with_name(registry.name + ".onboarding")
    if output.is_symlink() or (output.exists() and not output.is_file()):
        raise ValueError("Onboarding proposal must not be a symlink or special file")
    if output.exists():
        if output.read_bytes() != candidate:
            raise ValueError("Existing onboarding proposal differs")
        return additions, False
    if not apply:
        return additions, False
    with ExitStack() as rollback:
        with output.open("xb") as stream:
            rollback.callback(output.unlink, missing_ok=True)
            stream.write(candidate)
        for name in entries:
            static_profile(output, name)
        if registry.is_symlink() or registry.read_bytes() != original:
            raise ValueError("Registry changed during onboarding")
        rollback.pop_all()
    return additions, True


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
    """Keep the single-consumer proposal API."""
    entry = enrollment(
        repository,
        branch,
        module_root,
        docs,
        language=language,
        quality_extras=quality_extras,
        module_roots=module_roots,
        native_roots=native_roots,
        validation_only=validation_only,
    )
    return propose(registry, {repository.split("/")[1]: entry}, apply=True)[1]
