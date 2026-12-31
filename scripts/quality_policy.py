"""Read trusted engine pins and apply the same read-only checks on hosted runners."""

import os
import subprocess
import sys
import tomllib
from pathlib import Path


def main() -> int:
    """Use the checked-out engine even when running inside an untrusted consumer."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from forge_ci.policy import TOOL_VERSIONS, effective_severity, warning_codes

    action = sys.argv[1]
    if action == "version":
        print(TOOL_VERSIONS[sys.argv[2]])
        return 0

    from forge_ci.aggregate import mandatory_ruff, stage_name, stage_outcome
    from forge_ci.whitespace import check

    config = Path("forge-ci.toml")
    if config.is_symlink():
        raise ValueError("Unsafe hosted configuration")
    settings = tomllib.loads(config.read_text(encoding="utf-8")) if config.exists() else {}
    branch = os.environ.get("TARGET_BRANCH") or os.environ.get("GITHUB_REF_NAME", "")
    profile = "release" if branch.startswith("release/") else "full"
    levels = effective_severity(settings, profile)
    warnings = warning_codes(levels)
    if action == "whitespace":
        result = check(Path.cwd(), advisory="Git whitespace" in warnings)
        if result == 3:
            print("WARN: Git whitespace")
            return 0
        return result
    if action != "ruff":
        raise ValueError("Unknown hosted policy operation")
    targets = sys.argv[3:] or ["."]
    commands = [
        [
            "ruff",
            "check",
            "--extend-select",
            "E4,E7,E9,F,B,I",
            "--line-length",
            "100",
            "--no-fix",
            "--no-fix-only",
            "--",
            *targets,
        ],
        mandatory_ruff(["--", *targets]),
    ]
    if levels["formatting"] != "disabled":
        commands.append(["ruff", "format", "--line-length", "100", "--check", "--", *targets])
    failed = False
    for command in commands:
        code = subprocess.run([sys.argv[2], *command[1:]], check=False).returncode
        outcome = stage_outcome(command, code, warnings=warnings)
        print(f"{outcome}: {stage_name(command)} (exit {code})", flush=True)
        failed |= outcome == "FAIL"
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
