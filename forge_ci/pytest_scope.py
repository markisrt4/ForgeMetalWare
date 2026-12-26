"""Limit pytest collection and initial conftest loading to consumer-owned files."""

from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from forge_ci_engine.source_scope import validation_scope

_TARGETS = pytest.StashKey[list[str]]()
_OWNED = pytest.StashKey[set[Path]]()
_DIRECTORIES = pytest.StashKey[set[Path]]()


def _select(
    root: Path,
    names: list[str],
    patterns: list[str],
    owned: set[Path],
    *,
    ignored: set[Path],
    ignore_globs: list[str],
    norecurse: list[str],
    explicit: bool,
) -> list[str]:
    """Expand directory targets to owned test modules, preserving explicit node IDs."""
    selected: set[str] = set()
    for name in names:
        target, separator, node = name.partition("::")
        raw = root / target
        path = raw.resolve()
        if raw != path or not path.is_relative_to(root):
            raise ValueError(f"Unsafe pytest target: {target}")
        if path in owned:
            selected.add(str(path) + separator + node)
            continue
        if separator or not path.is_dir():
            raise ValueError(f"Pytest target is not owned: {target}")
        matches = {
            str(file)
            for file in owned
            if file.is_relative_to(path)
            and file.suffix == ".py"
            and any(file.match(pattern) for pattern in patterns)
            and not any(file.is_relative_to(ignored_path) for ignored_path in ignored)
            and not any(fnmatchcase(str(file), pattern) for pattern in ignore_globs)
            and not any(
                fnmatchcase(parent.name, pattern)
                for parent in file.parents
                if parent != path and parent.is_relative_to(path)
                for pattern in norecurse
            )
        }
        if explicit and not matches:
            raise ValueError(f"Pytest target has no owned collection inputs: {target}")
        selected.update(matches)
    # An excluded conftest must never be executed as an ancestor of an owned test.
    for name in selected:
        file = Path(name.partition("::")[0])
        for parent in file.parents:
            if not parent.is_relative_to(root):
                break
            conftest = parent / "conftest.py"
            if conftest.exists() and conftest not in owned:
                raise ValueError(f"Owned tests depend on an excluded conftest: {conftest}")
    return sorted(selected)


@pytest.hookimpl(tryfirst=True)
def pytest_load_initial_conftests(early_config: pytest.Config) -> None:
    """Establish ownership before pytest imports repository conftest modules."""
    root = Path.cwd().resolve()
    try:
        scope = validation_scope(root, root)
        owned = {root / file for file in scope.files}
        namespace = early_config.known_args_namespace
        if namespace.pyargs:
            raise ValueError("Managed pytest does not support --pyargs; use repository paths")
        if namespace.confcutdir:
            cutoff = Path(namespace.confcutdir).resolve()
            if not cutoff.is_relative_to(root):
                raise ValueError("Pytest confcutdir must be inside the consumer repository")
        else:
            namespace.confcutdir = str(root)
        names = list(namespace.file_or_dir)
        explicit = bool(names)
        if not names:
            testpaths = early_config.getini("testpaths")
            names = [str(path) for pattern in testpaths for path in root.glob(pattern)] or ["."]
        selected = _select(
            root,
            names,
            early_config.getini("python_files"),
            owned,
            ignored={(root / name).resolve() for name in namespace.ignore or []},
            ignore_globs=[str(root / pattern) for pattern in namespace.ignore_glob or []],
            norecurse=early_config.getini("norecursedirs"),
            explicit=explicit,
        )
        if not selected:
            raise ValueError("No owned pytest inputs; check testpaths and scope exclusions")
        files = {Path(name.partition("::")[0]) for name in selected}
        early_config.stash[_TARGETS] = [
            name
            for name in names
            if any(
                file.is_relative_to((root / name.partition("::")[0]).resolve()) for file in files
            )
        ]
        early_config.stash[_OWNED] = owned
        early_config.stash[_DIRECTORIES] = {
            parent for file in files for parent in file.parents if parent.is_relative_to(root)
        }
        namespace.file_or_dir = selected
    except (OSError, ValueError) as exc:
        raise pytest.UsageError(f"Cannot establish pytest source scope: {exc}") from exc


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Use the scoped collection selection without changing forwarded test filters."""
    if _TARGETS in config.stash:
        config.args[:] = config.stash[_TARGETS]


@pytest.hookimpl(tryfirst=True)
def pytest_ignore_collect(collection_path: Path, config: pytest.Config) -> bool | None:
    """Prevent recursive collection from re-entering unowned directories."""
    if _OWNED in config.stash and (
        collection_path not in config.stash[_OWNED]
        and collection_path not in config.stash[_DIRECTORIES]
    ):
        return True
    return None


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Reject custom-collected items that escape the established input selection."""
    if _OWNED in config.stash:
        for item in items:
            if item.path not in config.stash[_OWNED]:
                raise pytest.UsageError(f"Collected test outside consumer scope: {item.path}")
