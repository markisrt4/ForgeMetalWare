"""Cover read-only planning, qualification-only enrollment and atomic batches."""

import argparse
import json
import tomllib
from pathlib import Path

import pytest

from forge_ci import onboarding, onboarding_batch
from forge_ci.onboarding_enrollment import enrollment, propose


@pytest.fixture
def central(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Use only synthetic metadata and never contact GitHub."""
    root = tmp_path / "engine"
    root.mkdir()
    (root / "repositories.toml").write_text("schema_version = 1\n[repositories]\n")
    monkeypatch.setattr(onboarding_batch, "profile", lambda: {})
    monkeypatch.setattr(onboarding_batch, "repository", lambda root: "owner/engine")

    def inspect(root, repository, *, branch, language_override):
        return {
            "repository": repository,
            "branch": branch or "main",
            "revision": "a" * 40,
            "default_branch": "main",
            "language": "cpp",
            "native_roots": ["include", "src"],
            "module_roots": [],
            "cmake_directory": ".",
            "layout": "installer",
        }

    monkeypatch.setattr(onboarding, "inspect", inspect)
    return root


def test_batch_preview(central: Path, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    """Preview by default, with no credential probes or proposal writes."""
    monkeypatch.setattr(onboarding_batch, "preflight", lambda *a, **kw: pytest.fail("probe"))
    args = ["onboard", "owner/math", "owner/earth", "--branch", "owner/earth=feature/assets"]
    assert onboarding.main([*args, "--json"], root=central) == 0
    plans = json.loads(capsys.readouterr().out)
    assert [plan["branch"] for plan in plans] == ["main", "feature/assets"]
    for plan in plans:
        entry = plan["enrollment"]
        assert entry["release"] == {"branch": "main", "pins": "installer"}
        assert entry["branches"] == [plan["qualification_branch"]]
        assert not entry["enabled"] and not entry["agent_dispatch"]
    assert onboarding.main([*args, "--qualification-only", "--json"], root=central) == 0
    assert all("release" not in p["enrollment"] for p in json.loads(capsys.readouterr().out))
    assert not (central / "repositories.toml.onboarding").exists()


def test_batch_apply(central: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Repeated and reordered requests leave the same disabled proposal."""
    monkeypatch.setattr(onboarding_batch, "preflight", lambda *a, **kw: {"read": True})
    options = ["--apply", "--branch", "feature/assets", "--release-branch", "main"]
    original = (central / "repositories.toml").read_bytes()
    output = central / "repositories.toml.onboarding"
    assert onboarding.main(["onboard", "owner/b", "owner/a", *options], root=central) == 0
    previous = output.stat().st_mtime_ns
    assert onboarding.main(["onboard", "owner/a", "owner/b", *options], root=central) == 0
    assert output.stat().st_mtime_ns == previous
    entries = tomllib.loads(output.read_text())["repositories"]
    assert list(entries) == ["a", "b"]
    for entry in entries.values():
        assert entry["branches"] == ["feature/assets"]
        assert entry["release"]["branch"] == "main"
        assert not entry["enabled"] and not entry["agent_dispatch"]
    assert (central / "repositories.toml").read_bytes() == original


def test_conflict(central: Path) -> None:
    """Preserve unrelated review artifacts and reject case collisions."""
    registry = central / "repositories.toml"
    output = central / "repositories.toml.onboarding"
    output.write_text("manual review")
    entry = enrollment("owner/a", "main", "src", "interfaces")
    with pytest.raises(ValueError, match="differs"):
        propose(registry, {"a": entry}, apply=True)
    assert output.read_text() == "manual review"
    with pytest.raises(SystemExit):
        onboarding.main(["onboard", "owner/a", "owner/A"], root=central)


def test_receipt_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve the selected stable receipt without opening a writable database."""
    monkeypatch.setattr(onboarding_batch, "profile", lambda: {"distribution": "owner/dist"})

    def snapshot(*, readonly):
        assert readonly
        return {
            "channels": {"stable": "1.2.3"},
            "versions": {"1.2.3": {"version": "1.2.3", "digest": "a" * 64}},
        }

    monkeypatch.setattr(onboarding_batch, "snapshot", snapshot)
    args = argparse.Namespace(distribution=None, version=None, manifest_sha256=None, offline=True)
    onboarding_batch.defaults(args)
    assert (args.distribution, args.version, args.manifest_sha256) == (
        "owner/dist",
        "1.2.3",
        "a" * 64,
    )


def test_late_failure_rolls_back_batch(central: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A later verification failure removes earlier writes and leaves no proposal."""
    monkeypatch.setattr(onboarding_batch, "preflight", lambda *a, **kw: {"read": True})
    monkeypatch.setattr(onboarding_batch, "origin", lambda path: "owner/" + path.name)
    monkeypatch.setattr(
        onboarding_batch,
        "git",
        lambda path, command, *args: "main" if command == "branch" else "a" * 40,
    )
    monkeypatch.setattr(onboarding_batch, "verify_checkout", lambda *a: None)
    monkeypatch.setattr("forge_ci.onboarding_adoption.verify_checkout", lambda *a: None)
    for name in ("a", "b"):
        (central.parent / name).mkdir()

    def verify(pin, offline):
        if (central.parent / "a/ci/forge.lock").exists():
            raise ValueError("second verification failed")

    monkeypatch.setattr(onboarding_batch.consumer, "_verify", verify)
    with pytest.raises(SystemExit):
        onboarding.main(
            [
                "onboard",
                "owner/a",
                "owner/b",
                "--apply",
                "--adopt",
                "--distribution",
                "owner/dist",
                "--version",
                "1.2.3",
                "--manifest-sha256",
                "a" * 64,
            ],
            root=central,
        )
    assert not list((central.parent / "a").iterdir())
    assert not list((central.parent / "b").iterdir())
    assert not (central / "repositories.toml.onboarding").exists()


def test_local_branch_selection(central: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """Discover a local feature branch without changing it or ignoring a stale revision."""
    (central.parent / "earth").mkdir()
    monkeypatch.setattr(onboarding_batch, "origin", lambda path: "owner/earth")
    queries = {"branch": "feature/assets", "rev-parse": "b" * 40}
    monkeypatch.setattr(onboarding_batch, "git", lambda path, command, *args: queries[command])
    assert onboarding.main(["onboard", "owner/earth", "--json"], root=central) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["adoption_branch"] == plan["qualification_branch"] == "feature/assets"
    assert plan["adoption_revision"] == "b" * 40
    assert plan["qualification_revision"] == "a" * 40
    assert plan["checkout_warning"]


def test_plain_readiness(central: Path, capsys) -> None:
    """Keep human previews concise and distinguish missing adoption inputs."""
    assert onboarding.main(["onboard", "owner/math"], root=central) == 0
    output = capsys.readouterr().out
    assert "owner/math" in output and "Registry preview  1/1 ready" in output
    assert "ADOPTION BLOCKED" in output
    assert "Checkout adoption  0/1 ready" in output
    assert "Certification  0/1 certified" in output
    assert "--checkout-root" in output and "--manifest-sha256" in output
    assert "proposed_files" not in output


def test_published_pin_precedes_installed_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    """A stale installed channel must not select the online onboarding target."""
    monkeypatch.setattr(onboarding_batch, "profile", lambda: {"distribution": "owner/dist"})
    monkeypatch.setattr(
        onboarding_batch,
        "snapshot",
        lambda **kw: {
            "channels": {"stable": "1.2.3"},
            "versions": {"1.2.3": {"version": "1.2.3", "digest": "a" * 64}},
        },
    )
    monkeypatch.setattr(onboarding_batch, "published_pin", lambda *a: ("1.2.4", "b" * 64))
    args = argparse.Namespace(distribution=None, version=None, manifest_sha256=None)
    onboarding_batch.defaults(args)
    assert args.version == "1.2.4"
    assert args.manifest_sha256 == "b" * 64
    assert args.installed_runtime_version == "1.2.3"


@pytest.mark.parametrize("authorized", [True, False])
def test_apply_developer_credentials(
    central: Path, monkeypatch: pytest.MonkeyPatch, authorized: bool
) -> None:
    """Explicit developer credentials must pass preflight before any proposal is written."""
    calls: list[bool] = []

    def check(*args: object, use_gh_auth: bool, **kwargs: object) -> dict[str, bool]:
        calls.append(use_gh_auth)
        return {"repository_read": True, "ssh_read": True, "status_write": authorized}

    monkeypatch.setattr(onboarding_batch, "preflight", check)
    original = (central / "repositories.toml").read_bytes()
    options = ["onboard", "owner/math", "--apply", "--use-gh-auth"]
    if authorized:
        assert onboarding.main(options, root=central) == 0
    else:
        with pytest.raises(SystemExit):
            onboarding.main(options, root=central)
    assert calls == [True]
    assert (central / "repositories.toml.onboarding").exists() == authorized
    assert (central / "repositories.toml").read_bytes() == original
