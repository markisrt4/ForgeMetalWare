"""Execute trusted registry static checks inside the isolated hosted runner."""

import os
import subprocess
import sys
import tomllib
from pathlib import Path

from forge_ci.aggregate import stage_outcome
from forge_ci.policy import (
    DEFAULT_MODULE_LIMIT,
    effective_severity,
    module_policy,
    severity_options,
)
from forge_ci.registry import documentation_profile, static_profile
from forge_ci.static_commands import markdown, mermaid, validator
from forge_ci.static_policy import verify_registered_policy


def plan(engine: Path, registry: Path, repository: str, root: Path) -> list[list[str]]:
    """Resolve the trusted hosted documentation and size policy."""
    module_root, _, exceptions = static_profile(registry, repository)
    doxygen, interfaces, links, legends, legend_class = documentation_profile(registry, repository)
    modules = (module_root,) if isinstance(module_root, str) else module_root.modules
    native = () if isinstance(module_root, str) else module_root.native
    commands = []
    for name in (*modules, *native):
        source = root / name
        if source.resolve() != source or not source.is_relative_to(root):
            raise ValueError("Unsafe hosted module root")
        if not source.is_dir():
            raise ValueError("Missing hosted module root")
    if not modules:
        raise ValueError("Native-only policy requires native validation")
    for name in modules:
        source = root / name
        if doxygen:
            commands.append(
                validator(
                    "forge_ci_engine.check_docstrings",
                    "--root",
                    str(source),
                    "--scope-root",
                    str(root),
                    engine=engine,
                )
            )
    if interfaces:
        commands.append(validator("forge_ci.interface_docs", "--root", str(root), engine=engine))
    if links:
        commands.append(markdown(root, engine=engine))
    if legends:
        commands.append(mermaid(root, legend_class, engine=engine))
    policy = root / "forge-ci.toml"
    if policy.is_symlink():
        raise ValueError("Unsafe hosted configuration")
    config = tomllib.loads(policy.read_text()) if policy.is_file() else {}
    levels = effective_severity(config, "release")
    if policy.is_file():
        for command in commands:
            if (
                "forge_ci_engine.check_docstrings" in command
                or "forge_ci.interface_docs" in command
            ):
                command.extend(["--severity", *severity_options(levels)])
    mode, limit = (
        module_policy(config.get("quality", {}))
        if policy.is_file()
        else ("required", DEFAULT_MODULE_LIMIT)
    )
    if mode == "disabled":
        return commands
    for name in modules:
        source = root / name
        size = validator(
            "forge_ci.module_size",
            "--max-lines",
            str(limit),
            "--root",
            str(source),
            "--scope-root",
            str(root),
            engine=engine,
        )
        if mode == "advisory":
            size.append("--advisory")
        if exceptions == "true":
            exception_file = root / "forge-ci-exceptions.toml"
            if exception_file.is_symlink() or not exception_file.is_file():
                raise ValueError("Unsafe or missing hosted module exceptions")
            size.extend(["--exceptions", str(exception_file)])
        commands.append(size)
    return commands


def main() -> int:
    """Run all independent hosted static checks."""
    engine = Path(__file__).resolve().parents[1]
    registry = Path(os.environ.get("FORGE_CI_REGISTRY", str(engine / "repositories.toml")))
    root = Path.cwd()
    repository = sys.argv[1]
    try:
        verify_registered_policy(root, registry, repository)
        commands = plan(engine, registry, repository, root)
    except (OSError, ValueError, TypeError) as exc:
        print(f"Hosted static policy rejected: {exc}", file=sys.stderr)
        return 1
    status = 0
    for command in commands:
        outcome = stage_outcome(command, subprocess.run(command, check=False).returncode)
        if outcome == "WARN":
            print("WARN: hosted documentation findings")
        elif outcome == "FAIL":
            status = 1
    return status
