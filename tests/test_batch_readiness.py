"""Exercise grouped diagnostics, ordered publication and private scan boundaries."""

import argparse
import io
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from development import private_certification, release_certification
from forge_audit.binary import inspect_binary
from forge_audit.policy import Policy
from forge_audit.scanner import scan_text
from forge_ci.registry import release_targets
from forge_core.diagnostic_store import DiagnosticStore
from forge_core.diagnostics import findings
from forge_core.executions import record


def test_group_and_resolve(tmp_path: Path) -> None:
    """Keep context, deduplicate across lint stages and preserve archival evidence."""
    text = b"+ ruff check .\nF821 Undefined name\n --> a.py:5:1\n  |\n5 | x\n  | ^\nC408 Use literal\n --> b.py:7:2\nFound 2 errors.\n"
    with patch(
        "forge_core.diagnostic_store.scope", return_value=(tmp_path / "db", "main")
    ):
        store = DiagnosticStore(tmp_path)
        store.append(text)
        for name in ("Ruff corrections", "Ruff advisory lint"):
            record(
                tmp_path,
                "python",
                [(name, "WARN", 0.0, 1)],
                0,
                io.BytesIO(text),
                [(name, 0, len(text))],
                "quality",
            )
        active = store.active()
        assert active.count(b"F821") == active.count(b"C408") == 1
        assert b"5 | x" in active and b"Found 2" not in active
        for scope in ("other", "quality"):
            record(
                tmp_path,
                "python",
                [
                    (name, "PASS", 0.0, 0)
                    for name in ("Ruff corrections", "Ruff advisory lint")
                ],
                0,
                io.BytesIO(),
                [],
                scope,
            )
            assert bool(store.active()) == (scope == "other")
        assert store.render(last=True) == text


def test_failure_boundaries() -> None:
    """Preserve pytest identities, mypy notes and compiler context."""
    assert findings("pytest", "trace\nFAILED foo::a\nFAILED foo::b") == [
        "FAILED foo::a",
        "FAILED foo::b",
    ]
    assert findings(
        "mypy", "a.py:4: error: missing\na.py:4: note: hint\nFound 1 error in 1 file"
    ) == ["a.py:4: error: missing\na.py:4: note: hint"]
    assert (
        len(findings("build", "a.cpp:1:2: error: no\n ^\nb.cpp:3:2: error: fail")) == 2
    )


def test_release_dependencies(tmp_path: Path) -> None:
    """Order pin writes and reject cycles before any consumer operation."""
    registry = tmp_path / "registry.toml"
    registry.write_text(
        'schema_version=1\n[repositories.app.release]\nbranch="main"\npins="application"\n[repositories.lib.release]\nbranch="main"\npins="installer"\n[release_dependencies]\napp=["lib"]\n'
    )
    assert [row[0] for row in release_targets(registry, "owner")] == ["lib", "app"]
    registry.write_text(registry.read_text() + 'lib=["app"]\n')
    with pytest.raises(ValueError):
        release_targets(registry, "owner")


def test_dependency_failure() -> None:
    """Do not dispatch children of unsuccessful providers."""
    context = release_certification.Certification(
        "owner", "owner/forge-ci", "actor", "actor", "1"
    )
    with patch.object(
        release_certification, "certify", return_value=(False, "failed")
    ) as gate:
        results = release_certification.certify_ordered(
            context, [("lib", "main"), ("app", "main")], {"app": {"lib"}}, []
        )
    assert gate.call_count == 1
    assert results[-1] == (False, "app: blocked by lib")


def test_protected_credentials() -> None:
    """Keep credential values out of reports and reject attempted suppression."""
    value = "fixture-value-long"
    finding = scan_text('{"client_secret": "' + value + '"}')[0]
    assert finding.severity == "critical" and value not in repr(finding)
    with pytest.raises(ValueError):
        Policy(disabled_detectors=("credential",))
    assert inspect_binary(b"\xff\xd8\xff\xe1\x00\x06Exif") is None


def test_private_preflight(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Require explicit execution and seal reports with a private manifest."""
    args = argparse.Namespace(execute=False)
    for name in ("profiles", "output", "checkouts"):
        directory = tmp_path / name
        directory.mkdir(mode=0o700)
        setattr(args, name, directory)
    args.gitleaks = tmp_path / "config"
    args.gitleaks.touch()
    monkeypatch.setenv("FORGE_AUDIT_IDENTITIES", "fixture")
    with (
        patch.object(
            private_certification,
            "snapshot",
            return_value={"registry": "a", "gitleaks": "b", "repo": {}},
        ),
        patch("shutil.which", return_value="gitleaks"),
        patch("subprocess.run") as scan,
    ):
        assert private_certification.run(args) == 0
        scan.assert_not_called()
        args.execute = True

        def write_report(*_args, **kwargs):
            import subprocess

            kwargs["stdout"].write(
                json.dumps(
                    {
                        "status": 0,
                        "repositories": [
                            {
                                "repository": "repo",
                                "status": 0,
                                "summary": {
                                    "skipped": 0,
                                    "findings": 0,
                                    "gitleaks_status": 0,
                                },
                                "results": [],
                            }
                        ],
                    }
                ).encode()
            )
            return subprocess.CompletedProcess([], 0)

        scan.side_effect = write_report
        assert private_certification.run(args) == 0
        assert scan.call_count == 2
        folder = next(args.output.iterdir())
        assert {p.name for p in folder.iterdir()} == {
            "current.json",
            "history.json",
            "manifest.json",
        }
        assert all(p.stat().st_mode & 0o077 == 0 for p in folder.iterdir())


def test_incomplete_evidence() -> None:
    """Reject false success when the secrets scan never ran."""
    row = {
        "repository": "repo",
        "status": 0,
        "results": [],
        "summary": {"findings": 0, "skipped": 0, "gitleaks_status": None},
    }
    with pytest.raises(ValueError, match="coverage"):
        private_certification.verify_report(
            {"status": 0, "repositories": [row]}, 0, {"repo": {}}
        )


def test_active_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A historical failure remains available only through the archive after a pass."""
    import sys

    from forge_ci import clipboard

    with patch(
        "forge_core.diagnostic_store.scope", return_value=(tmp_path / "db", "main")
    ):
        store = DiagnosticStore(tmp_path)
        store.append(b"archived")
        monkeypatch.setattr(sys, "argv", ["forge-clipboard", "--active", "--summary"])
        assert clipboard.main() == 0
        assert "archived" not in capsys.readouterr().out
        monkeypatch.setattr(sys, "argv", ["forge-clipboard", "--last", "--summary"])
        assert clipboard.main() == 0
        assert "archived" in capsys.readouterr().out
