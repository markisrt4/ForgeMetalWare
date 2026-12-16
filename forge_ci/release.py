"""Compatibility imports for the Forge Release CLI."""

from forge_ci.registry import order
from forge_release.cli import github, main, release, verify_candidate, version_tuple

__all__ = ["github", "main", "order", "release", "verify_candidate", "version_tuple"]

if __name__ == "__main__":
    raise SystemExit(main())
