"""Quality inputs shared by validation adapters and release evidence."""

from typing import Any, Final

TOOL_VERSIONS: Final = {
    "ruff": "0.17.6",
    "mypy": "2.4.1",
    "pytest": "9.2.0",
    "doxygen": "1.15.0",
}
DEFAULT_MODULE_LIMIT: Final = 500
MANDATORY_RUFF_RULES = "E9,F821,F822,F823"
BUILD_INPUTS = (
    "FORGE_NATIVE_RUN_PROBE",
    "CC",
    "CXX",
    "CMAKE_C_COMPILER_LAUNCHER",
    "CMAKE_CXX_COMPILER_LAUNCHER",
    "CFLAGS",
    "CXXFLAGS",
    "LDFLAGS",
    "CMAKE_GENERATOR",
    "CMAKE_TOOLCHAIN_FILE",
    "CMAKE_PREFIX_PATH",
    "SDKROOT",
    "PATH",
)

_CATEGORIES = {"documentation", "annotations", "formatting", "lint", "naming"}


def effective_severity(config: dict[str, Any], profile: str) -> dict[str, str]:
    """Keep development overrides separate from the read-only release profile."""
    settings = config.get("severity", {})
    quality = config.get("quality", {})
    if (
        not isinstance(settings, dict)
        or settings.keys() - _CATEGORIES
        or any(level not in ("warning", "error") for level in settings.values())
        or not isinstance(quality, dict)
    ):
        raise ValueError("Invalid quality severity configuration")
    formatting = quality.get("formatting", "required")
    if formatting not in ("required", "advisory", "disabled"):
        raise ValueError("Invalid quality.formatting")
    levels = {
        "documentation": "warning",
        "annotations": "warning",
        "formatting": {"required": "error", "advisory": "warning", "disabled": "disabled"}[
            formatting
        ],
        "lint": "warning",
        "naming": "error",
        **settings,
    }
    if profile == "release":
        levels.update(formatting="warning", lint="warning", naming="warning")
    return levels


def warning_codes(levels: dict[str, str]) -> dict[str, int]:
    """Only completed checks with recognized finding codes may warn."""
    codes: dict[str, int] = {}
    if levels["formatting"] == "warning":
        codes.update({"Ruff formatting": 1, "Native formatting": 3, "Git whitespace": 3})
    if levels["lint"] == "warning":
        codes["Ruff advisory lint"] = 1
    if levels["naming"] == "warning":
        codes["C++ naming"] = 3
    return codes


def module_policy(quality: dict[str, Any]) -> tuple[str, int]:
    """Resolve the size check independently of complexity and documentation."""
    limit = quality.get("max_module_lines", DEFAULT_MODULE_LIMIT)
    if type(limit) is not int or limit < 1:
        raise ValueError("max_module_lines must be a positive integer")
    mode = quality.get("module_size", "advisory")
    if "module_review" in quality:
        if type(quality["module_review"]) is not bool or "module_size" in quality:
            raise ValueError("Use either boolean module_review or module_size")
        mode = "advisory" if quality["module_review"] else "required"
    elif "module_size" not in quality and limit != DEFAULT_MODULE_LIMIT:
        # Legacy custom caps were gates. Generated standard limits are advisory.
        mode = "required"
    if mode not in ("required", "advisory", "disabled"):
        raise ValueError("quality.module_size must be advisory, required or disabled")
    return str(mode), limit
