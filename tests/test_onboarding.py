"""Test read-only onboarding discovery."""

import json
from pathlib import Path

from pytest import MonkeyPatch

from forge_ci import onboarding


def test_inspect(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Detect Python without executing repository code."""
    responses = iter(
        [
            json.dumps({"default_branch": "main", "private": False}),
            "a" * 40,
            json.dumps([{"name": "pyproject.toml"}, {"name": ".github"}]),
            json.dumps({"tree": [], "truncated": False}),
            '[project]\nname = "library"\n',
        ]
    )
    monkeypatch.setattr(onboarding, "capture", lambda *args: next(responses))
    plan = onboarding.inspect(tmp_path, "example/library")
    assert plan["quality_extras"] == []
    assert plan["language"] == "python"
    assert plan["revision"] == "a" * 40
    assert plan["existing_workflows"] is False
    assert plan["certified"] is False


def test_nested_mixed(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Recognize a nested native project alongside Python."""
    responses = iter(
        [
            json.dumps({"default_branch": "main", "private": False}),
            "a" * 40,
            json.dumps([{"name": "pyproject.toml"}]),
            json.dumps(
                {
                    "tree": [
                        {"path": "apps/map/CMakeLists.txt", "type": "blob"},
                        {"path": "apps/map/main.cpp", "type": "blob"},
                    ],
                    "truncated": False,
                }
            ),
            '[project.optional-dependencies]\ndev = ["pytest"]\n',
        ]
    )
    monkeypatch.setattr(onboarding, "capture", lambda *args: next(responses))
    plan = onboarding.inspect(tmp_path, "example/library")
    assert plan["quality_extras"] == ["dev"]
    assert plan["language"] == "mixed"
    assert plan["cmake_projects"] == ["apps/map/CMakeLists.txt"]


def test_dry_run_reads_selected_branch_tip(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Inspect a slash-named branch and pin the selected commit for all reads."""
    revision = "b" * 40
    responses = {
        "repos/example/library": json.dumps({"default_branch": "main", "private": False}),
        "repos/example/library/branches/feature%2Fci-onboarding": revision,
        f"repos/example/library/contents?ref={revision}": json.dumps([{"name": "pyproject.toml"}]),
        f"repos/example/library/git/trees/{revision}?recursive=1": json.dumps(
            {"tree": [{"path": "CMakeLists.txt", "type": "blob"}], "truncated": False}
        ),
        f"repos/example/library/contents/pyproject.toml?ref={revision}": (
            '[project.optional-dependencies]\ndev = ["pytest"]\n'
        ),
    }

    def capture(_root: Path, *args: str) -> str:
        return responses.pop(args[2])

    monkeypatch.setattr(onboarding, "capture", capture)
    assert (
        onboarding.main(
            [
                "onboard",
                "example/library",
                "--dry-run",
                "--branch",
                "feature/ci-onboarding",
            ],
            root=tmp_path,
        )
        == 2
    )
    assert not responses


def test_declared_native_policy(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Prefer declared native roots over Python packaging and detect actual workflows."""
    workflow = ".github/workflows/build.yaml"
    responses = iter(
        [
            json.dumps({"default_branch": "main", "private": False}),
            "a" * 40,
            json.dumps([{"name": "pyproject.toml"}, {"name": "forge-ci.toml"}]),
            json.dumps({"tree": [{"type": "blob", "path": workflow}]}),
            'language = "cpp"\n[native]\nsource_roots = ["include", "src", "tests"]',
        ]
    )
    monkeypatch.setattr(onboarding, "capture", lambda *args: next(responses))
    plan = onboarding.inspect(tmp_path, "example/library")
    assert plan["language"] == "cpp"
    assert plan["native_roots"] == ["include", "src", "tests"]
    assert plan["workflows"] == [workflow]
    assert plan["quality_extras"] == []


def test_override_scopes(tmp_path: Path, monkeypatch: MonkeyPatch, capsys) -> None:
    """Explicit lists replace policy scopes without losing the selected branch policy."""
    responses = iter(
        [
            json.dumps({"default_branch": "main", "private": False}),
            "a" * 40,
            json.dumps([{"name": "forge-ci.toml"}]),
            json.dumps({"tree": [{"type": "blob", "path": "forge-ci.toml"}]}),
            'language = "cpp"\n[native]\nsource_roots = ["original"]',
        ]
    )
    monkeypatch.setattr(onboarding, "capture", lambda *args: next(responses))
    arguments = [
        "onboard",
        "example/library",
        "--dry-run",
        "--language",
        "mixed",
        "--module-root",
        "tools/builder",
        "--module-root",
        "python/library",
        "--native-root",
        "include",
        "--native-root",
        "src",
    ]
    assert onboarding.main([*arguments, "--json"], root=tmp_path) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["language"] == "mixed"
    assert result["module_roots"] == ["tools/builder", "python/library"]
    assert result["native_roots"] == ["include", "src"]


def test_missing_workflow_proposal(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """A native project with only placeholders needs a workflow proposal."""
    inventory = [
        {"path": ".github/workflows/.gitkeep", "type": "blob"},
        {"path": ".github/workflows/nested/build.yml", "type": "blob"},
        {"path": ".github/workflows/link.yaml", "type": "blob", "mode": "120000"},
        {"path": "forge-ci.toml", "type": "blob"},
    ]
    responses = iter(
        [
            json.dumps({"default_branch": "trunk", "private": False}),
            "d" * 40,
            json.dumps([{"name": "forge-ci.toml"}, {"name": ".github"}]),
            json.dumps({"tree": inventory}),
            'schema_version = 1\nlanguage = "cpp"\n[native]\nsource_roots = ["include", "src", "tests"]',
        ]
    )
    monkeypatch.setattr(onboarding, "capture", lambda *args: next(responses))
    plan = onboarding.inspect(tmp_path, "owner/math", branch="feature/local")
    assert plan["default_branch"] == "trunk"
    assert plan["branch"] == "feature/local"
    assert not plan["existing_workflows"]
    assert ".github/workflows/forge-quality.yml" in plan["workflow_action"]
