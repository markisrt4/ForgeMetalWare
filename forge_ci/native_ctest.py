"""Read CTest's inventory and reconcile a single execution with its JUnit report."""

import json
import math
import os
import xml.etree.ElementTree as ET
from pathlib import Path
from subprocess import PIPE
from typing import Any

from forge_core.process_control import run_owned


def discover(root: Path, command: list[str]) -> list[dict[str, Any]]:
    """Ask CTest to evaluate the configured tests, including PRE_TEST discovery."""
    from forge_ci.native_diagnostics import progress

    result = run_owned(
        [*command, "--show-only=json-v1"], cwd=root, stdout=PIPE, stderr=PIPE, timeout=300
    )
    if result.stderr:
        progress(result.stderr.decode(errors="replace"))
    if result.returncode:
        if result.stdout:
            progress(result.stdout.decode(errors="replace"))
        raise ValueError("CTest discovery failed. Check the configuration and test binaries.")
    try:
        data = json.loads(result.stdout)
    except ValueError as exc:
        progress(result.stdout.decode(errors="replace"))
        raise ValueError(
            "Malformed CTest JSON. Check discovery output and ctest --version."
        ) from exc
    if (
        not isinstance(data, dict)
        or data.get("kind") != "ctestInfo"
        or not isinstance(data.get("version"), dict)
        or data["version"].get("major") != 1
    ):
        raise ValueError("Expected CTest JSON v1 discovery")
    tests = data.get("tests")
    if not isinstance(tests, list) or not tests:
        raise ValueError("Empty CTest inventory. Check enable_testing() and add_test().")
    names = set()
    for test in tests:
        if not isinstance(test, dict):
            raise ValueError("Invalid CTest entry")  # noqa: TRY004 - malformed external data
        name = test.get("name")
        if not isinstance(name, str) or not name or name in names or not name.isprintable():
            raise ValueError(f"Invalid or duplicate CTest name {name!r}")
        names.add(name)
        props = test.get("properties")
        if not isinstance(props, list) or any(
            not isinstance(p, dict) or not isinstance(p.get("name"), str) or "value" not in p
            for p in props
        ):
            raise ValueError(f"Invalid CTest properties for {name}")
        test["meta"] = {p["name"]: p["value"] for p in props}
        for key in ("LABELS", "DEPENDS", "FIXTURES_REQUIRED", "FIXTURES_SETUP", "FIXTURES_CLEANUP"):
            values = test["meta"].get(key, [])
            if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
                raise ValueError(f"Invalid CTest {key} for {name}")
        if type(test["meta"].get("DISABLED", False)) is not bool:
            raise ValueError(f"Invalid disabled state for {name}")
        argv = test.get("command") or []
        if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
            raise ValueError(f"Invalid command for {name}")
        binary = Path(argv[0]) if argv else None
        test["binary"] = binary
        test["suite"] = next(
            (a.split("=", 1)[1] for a in argv if a.startswith("--gtest_filter=")), name
        ).partition(".")[0]
        test["state"] = (
            "disabled"
            if test["meta"].get("DISABLED")
            else "available"
            if binary and binary.is_file() and os.access(binary, os.X_OK)
            else "unavailable"
        )
    return tests


def select(tests: list[dict[str, Any]], filters: dict[str, str]) -> set[str]:
    """Intersect exact selectors and include prerequisite tests and fixtures."""
    names = set()
    for test in tests:
        binary = test["binary"]
        values = {
            "name": [test["name"]],
            "suite": [test["suite"]],
            "label": test["meta"].get("LABELS", []),
            "executable": [str(binary), binary.name] if binary else [],
        }
        if all(value in values[key] for key, value in filters.items()):
            names.add(test["name"])
    if not names:
        raise ValueError(f"No CTest tests match {filters}")
    if not any(t["state"] != "disabled" for t in tests if t["name"] in names):
        return names
    while True:
        previous = names.copy()
        for test in tests:
            if test["name"] not in previous:
                continue
            meta = test["meta"]
            names.update(meta.get("DEPENDS", []))
            required = set(meta.get("FIXTURES_REQUIRED", []))
            if required:
                for other in tests:
                    if any(
                        required.intersection(other["meta"].get(key, []))
                        for key in ("FIXTURES_SETUP", "FIXTURES_CLEANUP")
                    ):
                        names.add(other["name"])
        if names == previous:
            break
    if missing := names - {t["name"] for t in tests}:
        raise ValueError(f"Missing CTest dependencies {sorted(missing)}")
    return names


def results(path: Path, expected: set[str], disabled: set[str]) -> dict[str, Any]:
    """Reject truncated, contradictory and non-executing CTest runs."""
    if path.is_symlink() or not path.is_file():
        raise ValueError("Missing fresh CTest JUnit report")
    try:
        suite = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise ValueError(f"Malformed CTest JUnit report {path}") from exc
    cases = suite.findall("testcase")
    if (
        not expected
        or not disabled.issubset(expected)
        or suite.tag != "testsuite"
        or len(cases) != len(expected)
        or {c.get("name") for c in cases} != expected
        or int(suite.get("tests", "-1")) != len(cases)
    ):
        raise ValueError("Incomplete CTest JUnit inventory")
    outcomes = {"run": "passed", "fail": "failures", "notrun": "skipped", "disabled": "disabled"}
    counts = dict.fromkeys(outcomes.values(), 0)
    details = []
    testcase_seconds = 0.0
    for case in cases:
        name = case.attrib["name"]
        elapsed = float(case.get("time", "nan"))
        if not math.isfinite(elapsed) or elapsed < 0:
            raise ValueError(f"Invalid duration for {name}")
        # CTest WriteJUnitXML emits one marker for fail and notrun only.
        state = case.get("status", "")
        if (
            state not in outcomes
            or (state == "disabled") != (name in disabled)
            or case.find("error") is not None
            or len(case.findall("failure")) != int(state == "fail")
            or len(case.findall("skipped")) != int(state == "notrun")
        ):
            raise ValueError(f"Inconsistent JUnit status for {name}")
        outcome = outcomes[state]
        counts[outcome] += 1
        testcase_seconds += elapsed
        details.append({"name": name, "outcome": outcome, "seconds": elapsed})
    seconds = float(suite.get("time", "nan"))
    if (
        not math.isfinite(testcase_seconds)
        or not math.isfinite(seconds)
        or seconds < 0
        or int(suite.get("errors", "0"))
        or any(int(suite.get(k, "-1")) != counts[k] for k in ("disabled", "failures", "skipped"))
    ):
        raise ValueError("Invalid CTest JUnit totals")
    return {**counts, "seconds": seconds, "testcase_seconds": testcase_seconds, "cases": details}
