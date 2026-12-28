"""Keep hosted source qualification aligned with the self-validation extras."""

from pathlib import Path

import yaml


def test_hosted_quality_installs_required_extras() -> None:
    root = Path(__file__).resolve().parents[1]
    for workflow, jobs in (
        ("self-quality.yml", ("verify", "correct")),
        ("platform-package.yml", ("candidate",)),
    ):
        data = yaml.safe_load((root / ".github" / "workflows" / workflow).read_text())
        for job in jobs:
            commands = [step.get("run", "") for step in data["jobs"][job]["steps"]]
            assert any(
                "pip install -e '.[incremental,parallel,performance]'" in command
                for command in commands
            ), (workflow, job)
