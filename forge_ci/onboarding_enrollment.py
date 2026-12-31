"""Prepare reviewable, manual-first registry enrollment changes."""

import json
import os
import re
import tomllib
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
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
    """Extend a generated proposal without modifying the live registry."""
    if registry.is_symlink():
        raise ValueError("Registry must not be a symlink")
    original = registry.read_bytes()
    config = tomllib.loads(original.decode())
    if type(config.get("schema_version")) is not int or config["schema_version"] != 1:
        raise ValueError("Unsupported registry schema")
    live = config["repositories"]
    if not isinstance(live, dict):
        raise ValueError("Invalid registry")
    output = registry.with_name(registry.name + ".onboarding")
    if output.is_symlink() or (output.exists() and not output.is_file()):
        raise ValueError("Onboarding proposal must not be a symlink or special file")
    previous = output.read_bytes() if output.exists() else None
    prefix = original + (b"" if original.endswith(b"\n") else b"\n")
    pending: dict[str, Any] = {}
    if previous is not None:
        if not previous.startswith(prefix):
            raise ValueError("Existing onboarding proposal differs from live registry")
        proposed = tomllib.loads(previous.decode())
        pending = {key: value for key, value in proposed["repositories"].items() if key not in live}
        if (
            proposed != (config | {"repositories": live | pending})
            or previous != prefix + "".join(render(k, v) for k, v in pending.items()).encode()
        ):
            raise ValueError("Existing onboarding proposal differs from generated enrollment")
    known = {key.casefold(): key for key in live}
    for name, entry in [*pending.items(), *entries.items()]:
        if (
            not valid_repository("owner/" + name)
            or entry.get("enabled") is not False
            or entry.get("agent_dispatch") is not False
        ):
            raise ValueError("Invalid disabled proposal")
        if name.casefold() in known:
            if known[name.casefold()] != name or (live | pending).get(name) != entry:
                raise ValueError("Existing enrollment differs; review manually")
        known[name.casefold()] = name
    merged = pending | {name: entry for name, entry in entries.items() if name not in live}
    additions = "".join(render(name, entry) for name, entry in sorted(merged.items()))
    if not additions:
        return "", False
    candidate = prefix + additions.encode()
    if tomllib.loads(candidate.decode()) != (config | {"repositories": live | merged}):
        raise ValueError("Generated enrollment mismatch")
    if candidate == previous or not apply:
        return additions, False
    with TemporaryDirectory(prefix=".onboarding-", dir=registry.parent) as directory:
        staged = Path(directory) / registry.name
        staged.write_bytes(candidate)
        for name in merged:
            static_profile(staged, name)
        if registry.is_symlink() or registry.read_bytes() != original:
            raise ValueError("Registry changed during onboarding")
        if output.is_symlink() or (output.exists() and not output.is_file()):
            raise ValueError("Onboarding proposal changed during onboarding")
        if (output.read_bytes() if output.exists() else None) != previous:
            raise ValueError("Onboarding proposal changed during onboarding")
        if previous is None:
            with ExitStack() as rollback:
                with output.open("xb") as stream:
                    rollback.callback(output.unlink, missing_ok=True)
                    stream.write(candidate)
                rollback.pop_all()
        else:
            os.replace(staged, output)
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
