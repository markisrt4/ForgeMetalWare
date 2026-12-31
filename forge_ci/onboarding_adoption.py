"""Plan and transactionally adopt locked consumers without executing their code."""

import argparse
import hashlib
import re
import stat
import subprocess
import tomllib
from contextlib import ExitStack
from pathlib import Path

from forge_ci import consumer
from forge_ci.agent_policy import proposed
from forge_ci.consumer_filesystem import replace_checked, safe_inputs, write_missing
from forge_ci.onboarding_apply import validate_paths, verify_checkout
from forge_release.cli import version_tuple

INSTALLER = "scripts/install_forge_ci.sh"
LOCK = "ci/forge.lock"
# Reviewed, exact legacy scripts. Never infer trust from shell fragments.
INLINE = "d30523ae2d381ef291223d2fb3e9101d7df6713cbe4fe4d38161bac1a26c8269"
ENVIRONMENT = "922894f1b91cc1cfe298af37c85f856bf1f33815f992b5dad52923d2309f2696"


def legacy_version(root: Path, digest: str) -> str:
    """Read only literal version data from a recognized unlocked installation."""
    if digest == INLINE:
        return "0.12.7"
    if digest == ENVIRONMENT:
        safe_inputs(root, "dependencies.env")
        lines = (root / "dependencies.env").read_text().splitlines()
        pins = [line for line in lines if line.startswith("FORGE_CI_VERSION=")]
        if len(pins) == 1 and re.fullmatch(r"FORGE_CI_VERSION=\d+\.\d+\.\d+", pins[0]):
            return pins[0].split("=")[1]
    raise ValueError("Unrecognized legacy installer or version; manual review required")


def adopt(
    checkout: Path,
    target: str,
    revision: str,
    files: dict[str, str],
    *,
    transaction: ExitStack | None = None,
    offline: Path | None = None,
) -> dict[str, str]:
    """Audit in preview mode. Join the caller's rollback scope for approved writes."""
    verify_checkout(checkout, target, revision)
    root = checkout.resolve()
    validate_paths(files)
    safe_inputs(root, *files, "forge.toml", "forge-ci.toml", "AGENTS.md", LOCK, INSTALLER)
    if "forge-ci.toml" not in files and not (root / "forge-ci.toml").exists():
        raise ValueError("Existing consumer configuration missing from checkout")
    if (root / "forge.toml").exists():
        raise ValueError("Shared consumers require shared sync, not locked adoption")
    pin = tomllib.loads(files[LOCK])
    consumer._validate_pin(pin)
    version_tuple(pin["version"])
    inventory = dict(files)
    inventory.setdefault("forge-ci.toml", "")
    changes = consumer.compare(root, inventory, shared=False, apply=False, diff=False)
    if (root / "forge-ci.toml").exists() and "forge-ci.toml" in changes:
        raise ValueError(changes["forge-ci.toml"])
    watched = set(files) | {"forge-ci.toml", "AGENTS.md"}
    previous = {
        name: ((root / name).read_bytes(), (root / name).stat().st_mode)
        for name in watched
        if name != LOCK and (root / name).exists()
    }
    pending = {name: "missing" for name in files if not (root / name).exists()}
    replacements: dict[str, tuple[bytes, str]] = {}
    locked = (root / LOCK).is_file()
    installer = root / INSTALLER
    if installer.exists() and INSTALLER in changes:
        original = installer.read_bytes()
        digest = hashlib.sha256(original).hexdigest()
        mode = stat.S_IMODE(installer.stat().st_mode)
        if mode & 0o500 != 0o500 or mode & 0o7022:
            raise ValueError(
                f"Unsafe installer permissions {mode:04o}: "
                "require owner read/execute and no special or group/world write bits"
            )
        if locked:
            if digest not in consumer.PREVIOUS_INSTALLERS:
                raise ValueError("Unknown locked installer; manual review required")
        elif version_tuple(legacy_version(root, digest)) > version_tuple(pin["version"]):
            raise ValueError("Refusing legacy installer downgrade")
        if digest == ENVIRONMENT:
            env = root / "dependencies.env"
            watched.add("dependencies.env")
            previous["dependencies.env"] = (env.read_bytes(), env.stat().st_mode)
        replacements[INSTALLER] = (original, files[INSTALLER])
    agents = root / "AGENTS.md"
    if agents.exists():
        before = agents.read_bytes()
        after = proposed(before.decode())
        if before != after.encode():
            replacements["AGENTS.md"] = (before, after)
    report = {name: "preserved" for name in changes}
    report.update(dict.fromkeys(pending, "create"))
    report.update(dict.fromkeys(replacements, "update"))
    if locked:
        args = argparse.Namespace(
            distribution=pin["repository"],
            version=pin["version"],
            manifest_sha256=pin["manifest"],
            offline=offline,
            dry_run=transaction is None,
        )
        if transaction is None:
            _, previous_pin, target_pin = consumer.upgrade_plan(root, args)
            report[LOCK] = "verify" if previous_pin == target_pin else "upgrade"
        else:
            report.update(consumer.upgrade(root, args, transaction=transaction))
    elif transaction is not None:
        consumer._verify(pin, offline)
    if transaction is None:
        return report
    verify_checkout(checkout, target, revision)
    safe_inputs(root, *watched, "forge.toml")
    for name, (content, mode) in previous.items():
        path = root / name
        if path.read_bytes() != content or path.stat().st_mode != mode:
            raise ValueError(f"{name} changed during verification")
    if (root / "forge.toml").exists():
        raise ValueError("Consumer changed during verification")
    for name in pending.keys() | replacements.keys():
        if name.endswith(".sh") or name == "ci/forge":
            subprocess.run(
                ["bash", "--noprofile", "--norc", "-n"],
                input=files[name].encode(),
                env={},
                check=True,
            )
    write_missing(root, files, pending, transaction)
    for name, (old, new) in replacements.items():
        replace_checked(root / name, old, new)
        transaction.callback(replace_checked, root / name, new.encode(), old.decode())
    report.update(pending)
    report.update(dict.fromkeys(replacements, "updated"))
    return report
