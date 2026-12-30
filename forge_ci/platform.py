"""Install immutable user runtimes and atomically select one per invocation."""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
import uuid
from contextlib import closing
from pathlib import Path

from forge_core.ecosystem import (
    CHANNELS,
    Record,
    contract,
    location,
    profile,
    profiles,
    requirements,
)
from forge_core.platform import (
    activate,
    database,
    diagnostics,
    project_environment,
    resolve,
    runtime_digest,
    snapshot,
    tool_version,
)


def install(directory: Path, number: str, digest: str, offline: bool) -> Path:
    """Verify a private copy of release assets before installing their wheel."""
    from forge_release.cli import version_tuple
    from forge_release.onboarding_release import verify_checksums

    version_tuple(number)
    wheel = f"forge_ci-{number}-py3-none-any.whl"
    with tempfile.TemporaryDirectory(prefix="forge-install-") as temp:
        work = Path(temp)
        for name in ("SHA256SUMS", "bootstrap_quality.sh", wheel):
            asset = directory / name
            if asset.is_symlink() or not asset.is_file():
                raise ValueError(f"Missing or unsafe {name}")
            shutil.copyfile(asset, work / name)
        if hashlib.sha256((work / "SHA256SUMS").read_bytes()).hexdigest() != digest:
            raise ValueError("Manifest differs from trusted SHA256")
        verify_checksums(work, number)
        existing = snapshot()["versions"].get(number)
        if existing:
            if existing["digest"] != digest:
                raise ValueError("Refusing to replace an immutable version")
            current = Path(existing["directory"])
            with closing(database()) as db:
                seal = db.execute(
                    "SELECT content FROM integrity WHERE version=?", (number,)
                ).fetchone()
                if not seal or runtime_digest(current) != seal[0]:
                    raise ValueError("Installed runtime has changed")
            return current
        target = location() / "versions" / f"{number}-{uuid.uuid4().hex}"
        env = dict(
            os.environ,
            PIP_CACHE_DIR=str(location("cache") / "pip"),
            PIP_DISABLE_PIP_VERSION_CHECK="1",
            PYTHONNOUSERSITE="1",
        )
        try:
            subprocess.run([sys.executable, "-I", "-m", "venv", str(target)], check=True, env=env)
            python = str(target / "bin/python")
            options = ["--no-index", "--find-links", str(directory)] if offline else []
            subprocess.run(
                [python, "-I", "-m", "pip", "install", *options, str(work / wheel)],
                env=env,
                stdout=sys.stderr,
                check=True,
            )
            subprocess.run(
                [
                    python,
                    "-I",
                    "-c",
                    (
                        "import sys,forge_core.platform,forge_release.cli,forge_ci.cli;"
                        "from importlib.metadata import version;"
                        "sys.exit(version('forge-ci') != sys.argv[1])"
                    ),
                    number,
                ],
                check=True,
            )
            subprocess.run(
                [python, "-I", "-m", "pip", "check"], check=True, env=env, stdout=sys.stderr
            )
            revision = directory / "REVISION"
            with closing(database()) as db, db:
                db.execute("INSERT INTO integrity VALUES(?,?)", (number, runtime_digest(target)))
                db.execute(
                    "INSERT INTO runtime VALUES(?,?,?,?)",
                    (
                        number,
                        digest,
                        str(target),
                        revision.read_text().strip() if revision.is_file() else "",
                    ),
                )
        except Exception:
            if not any(r["directory"] == str(target) for r in snapshot()["versions"].values()):
                shutil.rmtree(target, ignore_errors=True)
            raise
    return target


def provision(root: Path, runtime: Path) -> None:
    """Link the selected platform into a separate per-project tools environment."""
    from forge_ci.environment import (
        activated_environment,
        baseline_path,
        recover_environment,
        verify_interpreter,
    )

    target = project_environment(root, runtime)
    settings = tomllib.loads((root / "forge-ci.toml").read_text())
    from forge_ci.consumer_policy import preflight_policy

    preflight_policy(root, settings)
    language = settings.get("language", "python")
    setup_installs_tools = (
        language in {"python", "mixed"}
        and settings.get("profile", "library") == "library"
        and "provision" not in settings.get("consumer", {})
    )
    with recover_environment(target, runtime / "bin/python") as python:
        site = next(target.glob("lib/python*/site-packages"))
        shared = next(runtime.glob("lib/python*/site-packages"))
        link = site / "forgemetalware.pth"
        if link.is_symlink():
            raise ValueError(f"Unsafe runtime link: {link}")
        link.write_text(str(shared) + "\n")
        env = activated_environment(python)
        env.update(
            FORGE_CI_PYTHON=str(python),
            FORGE_PROJECT_PYTHON=str(python),
            FORGE_CI_PIP_MODE="auto",
            PIP_CACHE_DIR=str(location("cache") / "pip"),
        )
        verify_interpreter(python)
        baseline = baseline_path(root, target)
        if not setup_installs_tools:
            baseline.unlink(missing_ok=True)

        def run(action: str) -> None:
            subprocess.run(
                [str(python), "-I", "-m", "forge_ci", "--repo", str(root), action],
                cwd=root,
                env=env,
                stdout=sys.stderr,
                check=True,
            )

        try:
            if language in {"mixed", "python"} and not setup_installs_tools:
                run("setup-tools")
            run("consumer-setup")
            # Project provisioning can change dependencies after the initial tool setup.
            if not setup_installs_tools or settings.get("consumer", {}).get("setup"):
                run("setup-tools")
            if language in {"python", "mixed"}:
                verify_interpreter(python, tests=True)
                if not setup_installs_tools or settings.get("consumer", {}).get("setup"):
                    subprocess.run(
                        [
                            str(python),
                            "-I",
                            "-m",
                            "forge_ci.environment_health",
                            "--record",
                            "--project",
                        ],
                        cwd=root,
                        env=env,
                        stdout=sys.stderr,
                        check=True,
                    )
            if language == "mixed":
                run("doctor")
        except BaseException:
            baseline.unlink(missing_ok=True)
            raise


def launch(name: str, args: list[str]) -> int:
    """Select once, then execute the absolute script for the entire session."""
    if name == "forge-ci":
        from forge_ci.command_dispatch import setup_options

        if options := setup_options(args):
            from forge_ci.consumer import parse_setup

            parse_setup(options)
    root = Path.cwd()
    if "--repo" in args and args.index("--repo") + 1 < len(args):
        root = Path(args[args.index("--repo") + 1]).resolve()
    for arg in args:
        if arg.startswith("--repo="):
            root = Path(arg.partition("=")[2]).resolve()
    limits = requirements()
    command = [arg for arg in args if arg != "--quiet"]
    index = 2 if command[:1] == ["--repo"] else 0
    consumer = name == "forge-ci" and command[index : index + 1] == ["consumer"]
    if name != "forge" and not consumer:
        chosen = None
        if (
            name == "forge-release"
            and "--profile" in args
            and args.index("--profile") + 1 < len(args)
        ):
            chosen = args[args.index("--profile") + 1]
        elif name == "forge-release":
            chosen = next(
                (arg.split("=", 1)[1] for arg in args if arg.startswith("--profile=")), None
            )
        limits = contract(root, profile(chosen))
    if os.getenv("FORGE_CHANNEL") and name != "forge" and not consumer:
        limits = requirements(limits, {"channel": os.environ["FORGE_CHANNEL"]})
    state = snapshot(readonly=True) if consumer else snapshot()
    if name == "forge" and "stable" not in state["channels"]:
        return main(args)
    receipt = resolve(state, limits)
    runtime = Path(receipt["directory"])
    env = dict(
        os.environ,
        PIP_DISABLE_PIP_VERSION_CHECK="1",
        FORGE_PLATFORM_VERSION=receipt["version"],
        FORGE_PLATFORM_DIGEST=receipt["digest"],
        FORGE_RUNTIME=str(runtime),
    )
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env.pop("FORGE_PROJECT_PYTHON", None)
    env.pop("VIRTUAL_ENV", None)
    if name != "forge":
        env["PATH"] = os.pathsep.join(
            (str(Path.home() / ".local/bin"), env.get("PATH", os.defpath))
        )
    env["PIP_CACHE_DIR"] = str(location("cache") / "pip")
    if name == "forge-ci":
        python = project_environment(root, runtime) / "bin/python"
        # Never substitute the immutable runtime for missing project dependencies.
        env["FORGE_CI_PYTHON"] = str(python)
        if python.is_file():
            env["FORGE_PROJECT_PYTHON"] = str(python)
        elif {"setup", "setup-tools", "sync-tools", "consumer-setup"} & set(args):
            raise ValueError("Use forge init --provision to isolate project dependencies")
    script = runtime / "bin" / name
    if name == "forge-ci" and not consumer and ("validate" in args or "quality" in args):
        from forge_release.evidence import record

        def revision() -> str:
            result = subprocess.run(
                ["git", "rev-parse", "HEAD"], cwd=root, check=False, text=True, capture_output=True
            )
            return result.stdout.strip() if result.returncode == 0 else "unknown"

        before = revision()
        status = subprocess.call([str(script), *args], env=env)
        record(
            "validation-run",
            str(root),
            {
                "revision": before,
                "final_revision": revision(),
                "version": receipt["version"],
                "manifest": receipt["digest"],
                "exit_code": status,
            },
        )
        return status
    os.execve(script, [str(script), *args], env)


def main(arguments: list[str] | None = None) -> int:
    """Manage installations without altering consumer application environments."""
    if (sys.argv[1:] if arguments is None else arguments) == ["--version"]:
        print(f"forge {tool_version()}")
        return 0
    parser = argparse.ArgumentParser(prog="forge")
    parser.add_argument(
        "action", choices=("install", "update", "version", "doctor", "rollback", "init", "profiles")
    )
    parser.add_argument("--channel", choices=CHANNELS)
    parser.add_argument("--profile", choices=sorted(profiles()))
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--dist", type=Path)
    parser.add_argument("--version")
    parser.add_argument("--sha256")
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--provision", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(arguments)
    from forge_core.terminal import dashboard, enabled

    if args.action == "init" and args.provision and not args.json and enabled():
        with dashboard("Provision environment"):
            return main(arguments)
    root = args.repo.resolve()
    try:
        policy = profile(args.profile)
        channel = args.channel or "stable"
        report: Record = {}
        if args.action in {"install", "update"}:
            if not args.dist or not args.version or not args.sha256:
                parser.error("Supply --dist, --version and trusted --sha256")
            if args.dry_run:
                parser.error("Use forge-release candidate for read-only verification")
            state = snapshot()
            if (
                channel == "stable"
                and args.version == state["channels"].get("candidate")
                and args.version != state["channels"].get("stable")
            ):
                raise ValueError("Use forge-release promote for an installed candidate")
            runtime = install(args.dist, args.version, args.sha256, args.offline)
            from forge_ci.register_commands import register_commands

            if not register_commands(Path.home(), runtime / "bin", platform=True):
                raise ValueError("Command conflict. Resolve shadowed commands before activation")
            report["active"] = activate(channel, args.version, expected=args.sha256)
        elif args.action == "rollback":
            if args.dry_run:
                parser.error("Use forge doctor to inspect installed versions")
            report["active"] = activate(channel)
        elif args.action == "profiles":
            report.update(available=sorted(profiles()), selected=policy)
        else:
            limits = contract(root, policy)
            if args.channel:
                limits["channel"] = args.channel
            state = snapshot(readonly=args.dry_run)
            report.update(executing=tool_version(), contract=limits, **state, **diagnostics(root))
            if args.action == "init":
                from forge_ci.consumer import migrate

                if args.provision:
                    report["provision"] = "project environment after policy preflight"
                    if not args.dry_run:
                        report["resolved"] = resolve(state, limits)
                report["migration"] = migrate(
                    root, apply=not args.dry_run, diff=args.dry_run, policy=policy
                )
                if not args.dry_run and any(
                    value not in {"created", "updated"} for value in report["migration"].values()
                ):
                    report["error"] = "Review consumer drift before provisioning"
                elif args.provision and not args.dry_run:
                    provision(root, Path(resolve(state, limits)["directory"]))
            else:
                try:
                    report["resolved"] = resolve(state, limits)
                except ValueError as error:
                    report["error"] = str(error)
        print(json.dumps(report, indent=None if args.json else 2))
        return 2 if "error" in report else 0
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as exc:
        print(f"Forge stopped: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    try:
        raise SystemExit(launch(sys.argv[1], sys.argv[2:]))
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error) as error:
        print(f"Forge stopped: {error}", file=sys.stderr)
        raise SystemExit(2) from None
