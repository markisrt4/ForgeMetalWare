"""Apply generated files to a verified local consumer checkout."""

import subprocess
from pathlib import Path

from forge_ci.github_tools import capture, repository


def apply_files(checkout: Path, target: str, revision: str, files: dict[str, str]) -> list[str]:
    """Create missing files only, refusing divergent content and symlinks."""
    checkout = checkout.resolve()
    if repository(checkout).lower() != target.lower():
        raise ValueError("Consumer checkout repository mismatch")
    if capture(checkout, "git", "rev-parse", "HEAD") != revision:
        raise ValueError("Consumer checkout revision mismatch")
    if capture(checkout, "git", "rev-parse", "--show-toplevel") != str(checkout):
        raise ValueError("Consumer checkout must be the repository root")
    allowed = {
        "forge-ci.toml",
        "pyproject.toml",
        "Doxyfile",
        "AGENTS.md",
        "ci/forge",
        "ci/forge.lock",
        "ci/dev_check.sh",
        "ci/setup_quality_env.sh",
        "ci/open_pr.sh",
        "forge-ci-exceptions.toml",
        "scripts/install_forge_ci.sh",
        ".github/workflows/forge-quality.yml",
    }
    if not files.keys() <= allowed:
        raise ValueError("Unexpected provisioning file")
    pending = []
    for name, content in files.items():
        path = checkout / name
        if any(
            (checkout / Path(*Path(name).parts[:index])).is_symlink()
            for index in range(1, len(Path(name).parts) + 1)
        ):
            raise ValueError(f"Refusing symlink: {name}")
        if path.exists():
            if name == "AGENTS.md" and path.is_file():
                # Onboarding is create-only. Consumer sync merges existing instructions.
                continue
            if not path.is_file() or path.read_text(encoding="utf-8") != content:
                raise ValueError(f"Existing consumer file differs: {name}")
        else:
            pending.append(name)
    created: list[str] = []
    directories: list[Path] = []
    try:
        for name in pending:
            path = checkout / name
            for parent in reversed(Path(name).parents):
                directory = checkout / parent
                if not directory.exists():
                    directory.mkdir()
                    directories.append(directory)
            with path.open("x", encoding="utf-8") as stream:
                created.append(name)
                stream.write(files[name])
            if name.endswith(".sh") or name == "ci/forge":
                path.chmod(0o755)
                subprocess.run(["bash", "-n", str(path)], check=True)
            else:
                path.chmod(0o644)
    except BaseException:
        for name in created:
            (checkout / name).unlink(missing_ok=True)
        for directory in reversed(directories):
            directory.rmdir()
        raise
    return created
