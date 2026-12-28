"""Offline regression tests for the consumer policy contract."""

import hashlib
import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from forge_ci.agent_policy import BEGIN, END, REVISION, managed_policy, reconcile
from forge_ci.consumer import main, migrate
from forge_ci.onboarding_templates import consumer_files


class AgentPolicyTests(unittest.TestCase):
    """Exercise the CLI against isolated consumer checkouts."""

    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "AGENTS.md"

    def command(self, status: int, *args: str) -> dict[str, str]:
        with redirect_stdout(io.StringIO()) as output:
            code = main(self.root, [*args, "--json"])
        self.assertEqual(code, status, output.getvalue())
        return json.loads(output.getvalue())[self.root.name]

    @patch("socket.socket.connect", side_effect=AssertionError("network"))
    def test_offline_adoption(self, _connect: object) -> None:
        for args in (("audit",), ("sync", "--dry-run"), ("diff",)):
            self.assertIn("AGENTS.md", self.command(1, *args, "--agents-only"))
            self.assertFalse(self.path.exists())
        self.command(0, "sync", "--agents-only")
        self.assertEqual(self.path.read_text(), managed_policy())
        stat = self.path.stat()
        self.assertEqual(self.command(0, "sync", "--agents-only"), {})
        self.assertEqual(self.path.stat().st_ino, stat.st_ino)
        self.assertEqual(self.path.stat().st_mtime_ns, stat.st_mtime_ns)

    def test_revision_digest_and_drift(self) -> None:
        block = managed_policy()
        _, metadata, body = block.split("\n", 2)
        digest = hashlib.sha256(body.removesuffix(END + "\n").encode()).hexdigest()
        self.assertEqual(metadata, f"<!-- revision: {REVISION} sha256: {digest} -->")
        prefix, suffix = "Local é\r\n", "\r\nKeep this"
        for value in (digest, f"revision: {REVISION}", "Risk-based validation"):
            stale = (prefix + block.rstrip().replace(value, "old") + suffix).encode()
            self.path.write_bytes(stale)
            self.command(1, "audit", "--agents-only")
            self.assertEqual(self.path.read_bytes(), stale)
            self.command(0, "sync", "--agents-only")
            self.assertEqual(self.path.read_bytes(), (prefix + block.rstrip() + suffix).encode())

    def test_forge_first_policy(self) -> None:
        block = managed_policy()
        for requirement in (
            "Mandatory Forge-first execution",
            "when equivalent Forge functionality exists",
            "Exceptions are permitted only when",
            "This policy does not grant execution or publication authorization",
        ):
            self.assertIn(requirement, block)
        self.command(0, "sync", "--agents-only")
        self.assertEqual(self.path.read_text(), block)

    def test_unsafe_sections(self) -> None:
        block = managed_policy()
        for bad in (BEGIN, END, END + "\n" + BEGIN, block * 2, BEGIN + "\n" + block, " " + block):
            self.path.write_text(bad)
            self.assertIn("error", self.command(1, "sync", "--agents-only"))
            self.assertEqual(self.path.read_text(), bad)
        self.path.unlink()
        self.path.symlink_to(self.root / "missing")
        self.assertIn("error", self.command(1, "sync", "--agents-only"))

    def test_contracts(self) -> None:
        files = consumer_files("src", "interfaces", "example/dist", "1.0.0", manifest="a" * 64)
        self.assertEqual(files["AGENTS.md"], managed_policy())
        (self.root / "forge-ci.toml").write_text(files["forge-ci.toml"])
        self.path.write_text("Custom")
        self.assertIn("AGENTS.md", self.command(1, "audit"))
        self.command(
            0,
            "sync",
            "--distribution",
            "example/dist",
            "--version",
            "1.0.0",
            "--manifest-sha256",
            "a" * 64,
        )
        self.assertEqual(self.path.read_text(), "Custom\n" + managed_policy())
        self.assertEqual(self.command(0, "audit"), {})
        self.path.unlink()
        self.assertIn("AGENTS.md", migrate(self.root))
        migrate(self.root, apply=True)
        self.assertEqual(reconcile(self.root), {})

    def test_canonical_checkout(self) -> None:
        self.assertEqual(reconcile(Path(__file__).resolve().parents[1]), {})
