"""Opt-in native testing dependency policy and system provisioning."""

import os
import subprocess
import sys
from typing import Any

from forge_ci.environment import is_termux, platform_tool
from forge_ci.native_diagnostics import run_logged


def testing_policy(value: object) -> dict[str, Any]:
    """Keep ordinary CTest projects independent of GoogleTest."""
    if not isinstance(value, dict) or value.keys() - {
        "gtest",
        "gmock",
        "timeout",
        "memory_mib",
        "jobs",
        "incremental",
    }:
        raise ValueError("Unknown native.testing settings")
    if value.get("gtest", "off") not in ("off", "system", "project"):
        raise ValueError("native.testing.gtest must be off, system or project")
    for key in ("gmock", "incremental"):
        if type(value.get(key, False)) is not bool:
            raise ValueError(f"native.testing.{key} requires a boolean")
    if value.get("gmock") and value.get("gtest", "off") == "off":
        raise ValueError("Enable system or project gtest before gmock")
    for key in ("timeout", "memory_mib", "jobs"):
        if type(value.get(key, 1)) is not int or value.get(key, 1) < 1:
            raise ValueError(f"native.testing.{key} requires a positive integer")
    return value


def dependencies(policy: dict[str, Any], *, install: bool = False, hosted: bool = False) -> int:
    """Use the native package manager only for explicitly requested system libraries."""
    provider = policy.get("gtest", "off")
    if provider == "off":
        return 0
    modules = ["gtest", "gmock"] if policy.get("gmock") else ["gtest"]
    if provider == "project":
        print(f"Project CMake must supply {', '.join(modules)} targets during configure")
        return 0
    termux = is_termux()
    packages = ["gtest"] if termux else [f"lib{name}-dev" for name in modules]
    if hosted and not termux:
        packages = [f"{name}=1.14.0-1" for name in packages]
    pkg = platform_tool("pkg-config")
    if not pkg:
        packages.append("pkg-config")

    constraint = "--exact-version=1.14.0" if hosted and not termux else "--atleast-version=1.10"

    def available() -> bool:
        return bool(pkg) and all(
            subprocess.run(
                [str(pkg), constraint, name],
                check=False,
                timeout=10,
            ).returncode
            == 0
            for name in modules
        )

    present = available()
    if not present and install:
        if termux:
            # Package names vary between Termux repositories. Never use Ubuntu binaries.
            cache = platform_tool("apt-cache")
            if (
                cache
                and subprocess.run(
                    [cache, "show", "googletest"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    check=False,
                ).returncode
                == 0
            ):
                packages[0] = "googletest"
            command = ["pkg", "install", "-y", *packages]
        elif platform_tool("apt-get"):
            command = [*(["sudo"] if os.geteuid() else []), "apt-get", "install", "-y", *packages]
        else:
            raise ValueError(
                f"Install {modules} with your native package manager or use project gtest"
            )
        if run_logged(subprocess.run, command, check=False).returncode:
            return 1
        pkg = platform_tool("pkg-config")
        present = available()
    if not present:
        print(f"Check pkg-config and {' '.join(packages)} or configure project gtest")
        return 1
    print(f"System {', '.join(modules)} found. CMake verifies targets and linkage during build.")
    return 0


def prepare(native: object, action: str, *, hosted: bool = False) -> int:
    """Share opt-in provisioning with mixed-language environments."""
    if not isinstance(native, dict):
        return 0
    policy = testing_policy(native.get("testing", {}))
    return dependencies(
        policy, install=action != "doctor" and sys.prefix != sys.base_prefix, hosted=hosted
    )
