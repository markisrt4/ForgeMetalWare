"""Exercise the quality contract without provisioning or executing a suite."""

import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from forge_ci.aggregate import stage_outcome, validation_summary
from forge_ci.cli_arguments import quality_parser, validation_profile
from forge_ci.onboarding_templates import consumer_files
from forge_ci.policy import documentation_status, severity_options
from forge_core.executions import Stage, record

ROOT = Path(__file__).resolve().parents[1]


class QualityContractTests(unittest.TestCase):
    def test_profiles(self) -> None:
        for profile in ("quick", "smart", "full", "release", ""):
            parser = quality_parser()
            argv = ["quality", "--check", "--plain"]
            if profile:
                argv.extend(["--profile", profile])
            args = parser.parse_args(argv)
            complete = validation_profile(parser, args, argv, False, False)
            self.assertEqual(args.profile, profile or "full")
            self.assertEqual(args.action, "validate")
            self.assertEqual(complete, profile in ("full", "release", ""))
            self.assertEqual(args.skip_tests, profile == "quick")

    def test_pull_request_gate(self) -> None:
        files = consumer_files("src", "interfaces", "example/dist", "0.12.2")
        for workflow in (
            files[".github/workflows/forge-quality.yml"],
            (ROOT / ".github/workflows/self-quality.yml").read_text().split("\n  correct:")[0],
        ):
            for token in (
                "ready_for_review",
                "synchronize",
                "!github.event.pull_request.draft",
                "github.event.pull_request.head.sha",
            ):
                self.assertIn(token, workflow)
            self.assertEqual(workflow.count("quality --check --plain"), 1)
            self.assertNotIn("python -m pytest", workflow)

    def test_severity(self) -> None:
        defaults = severity_options({})
        for finding in ("missing docstring", "missing @return"):
            code = documentation_status([finding], defaults)
            self.assertEqual(stage_outcome(["forge_ci.interface_docs"], code), "WARN")
        strict = severity_options({"annotations": "error"})
        self.assertEqual(documentation_status(["missing @param value"], strict), 1)
        self.assertEqual(documentation_status(["missing docstring"], strict), 3)
        self.assertEqual(stage_outcome(["forge_ci.doxygen"], 1), "FAIL")
        self.assertEqual(stage_outcome(["forge_ci.interface_docs"], 1), "FAIL")
        self.assertEqual(stage_outcome(["mypy"], 3), "FAIL")

    @patch("forge_core.executions.DiagnosticStore")
    @patch("forge_core.executions.revision", return_value=("b" * 40, False))
    def test_changed_revision(self, _revision, store) -> None:
        stages: list[Stage] = [
            ("Lint", "PASS", 0, 0),
            ("Contracts", "WARN", 0, 3),
            ("Tests", "SKIP", 0, None),
        ]
        status = record(
            ROOT, "python", stages, 0, io.BytesIO(), [], "quality", ("a" * 40, False), "full"
        )
        self.assertEqual(status, 1)
        db = store.return_value.connect.return_value.__enter__.return_value
        payload = json.loads(db.execute.call_args_list[1].args[1][-1])
        self.assertFalse(payload["clean_revision"])
        self.assertEqual(payload["revision"], "a" * 40)
        self.assertEqual(payload["final_revision"], "b" * 40)
        summary = validation_summary(stages, status)
        for label in ("Passed", "Failed", "Skipped", "Warnings"):
            self.assertIn(f"{label}: 1", summary)
