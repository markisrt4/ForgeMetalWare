"""Resolve consumer policy before proposing onboarding changes."""

from typing import Any

from forge_release.registry import validate_roots


def resolve(plan: dict[str, Any], config: dict[str, Any]) -> None:
    """Apply declared settings over repository heuristics."""
    quality = config.get("quality", {})
    native = config.get("native", {})
    consumer = config.get("consumer", {})
    if not all(isinstance(table, dict) for table in (quality, native, consumer)):
        raise ValueError("Invalid consumer policy")
    build = native.get("build", {})
    if not isinstance(build, dict):
        raise ValueError("Invalid native build policy")
    if "module_root" in quality and "module_roots" in quality:
        raise ValueError("Ambiguous module roots")
    for key in ("language", "profile"):
        if key in config:
            plan[key] = config[key]
    if "language" in config and plan["language"] not in ("python", "mixed", "c", "cpp"):
        raise ValueError("Unsupported consumer language")
    if plan["profile"] not in ("application", "library"):
        raise ValueError("Unsupported consumer profile")
    source = quality.get("module_root", config.get("doxygen_root"))
    plan["module_roots"] = (
        validate_roots(quality["module_roots"])
        if "module_roots" in quality
        else validate_roots([source])
        if source is not None
        else []
    )
    plan["native_roots"] = (
        validate_roots(native["source_roots"], allow_dot=True) if "source_roots" in native else []
    )
    plan["cmake_directory"] = validate_roots([build.get("source_directory", ".")], allow_dot=True)[
        0
    ]
    documentation = config.get("documentation", {})
    if not isinstance(documentation, dict):
        raise ValueError("Invalid documentation policy")
    if documentation.get("doxygen_docstrings", "doxygen_root" in config):
        plan["docs"] = "docstrings"
    elif documentation.get("interface_contracts"):
        plan["docs"] = "interfaces"
    if "extras" in consumer:
        extras = consumer["extras"]
        if not isinstance(extras, list) or not all(isinstance(item, str) for item in extras):
            raise ValueError("Invalid consumer extras")
        plan["quality_extras"] = extras
