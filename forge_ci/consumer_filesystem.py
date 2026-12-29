"""Filesystem safety and transactional creation of managed consumer files."""

from contextlib import ExitStack
from pathlib import Path


def write_missing(
    root: Path, files: dict[str, str], changes: dict[str, str], rollback: ExitStack
) -> None:
    """Register rollback only for files and directories created by this invocation."""
    for name in changes:
        path = root / name
        for parent in reversed(path.relative_to(root).parents):
            directory = root / parent
            if not directory.exists():
                directory.mkdir()
                rollback.callback(directory.rmdir)
        with path.open("xb") as stream:
            rollback.callback(path.unlink, missing_ok=True)
            stream.write(files[name].encode())
        executable = name.startswith(("ci/", "scripts/")) and name != "ci/forge.lock"
        path.chmod(0o755 if executable else 0o644)
        changes[name] = "created"


def safe_inputs(root: Path, *names: str) -> None:
    """Check each directory before following a file path."""
    if root.is_symlink():
        raise ValueError("Unsafe checkout")
    for name in names:
        path = root / name
        for parent in reversed(path.relative_to(root).parents):
            directory = root / parent
            if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
                raise ValueError(f"Unsafe directory {parent}")
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError(f"Unsafe file {name}")
