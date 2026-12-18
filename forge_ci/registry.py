"""Compatibility entry point for forge_release.registry."""

if __name__ == "__main__":
    import runpy
    from pathlib import Path

    runpy.run_path(
        str(Path(__file__).resolve().parents[1] / "forge_release" / "registry.py"),
        run_name="__main__",
    )
else:
    from forge_release.registry import (
        _repositories,
        documentation_profile,
        order,
        permits,
        permits_native_validation,
        permits_validation,
        quality_extras,
        quality_setup,
        release_dependencies,
        release_targets,
        repository_entry,
        static_profile,
        valid_repository,
    )

__all__ = [
    "_repositories",
    "documentation_profile",
    "order",
    "permits",
    "permits_native_validation",
    "permits_validation",
    "quality_extras",
    "quality_setup",
    "release_dependencies",
    "release_targets",
    "repository_entry",
    "static_profile",
    "valid_repository",
]
