"""Exercise native Doxygen validation."""

import shutil
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from forge_ci.native_docs import documentation


def test_missing_config(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="repository-local"):
        documentation(tmp_path, ["src"], "missing")


def test_strict_settings(tmp_path: Path) -> None:
    (tmp_path / "Doxyfile").write_text("WARNINGS = NO\n")
    with (
        patch("forge_ci.native_docs.sources", return_value=[tmp_path / "main.h"]),
        patch("forge_ci.native_docs.platform_tool", return_value="/usr/bin/doxygen"),
        patch("forge_ci.native_docs.subprocess.run") as run,
    ):
        run.return_value.returncode = 1
        assert documentation(tmp_path, ["src"], "Doxyfile", cache=False) == 1
        settings = run.call_args_list[0].kwargs["input"]
        assert "WARN_AS_ERROR = FAIL_ON_WARNINGS" in settings
        assert "WARN_IF_UNDOCUMENTED = YES" in settings


@pytest.mark.parametrize("documented", [True, False])
def test_real_doxygen(tmp_path: Path, documented: bool) -> None:
    if not shutil.which("doxygen"):
        pytest.skip("Doxygen unavailable")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "src").mkdir()
    comment = "/** A documented class. */\n" if documented else ""
    (tmp_path / "src/example.hpp").write_text(comment + "class Example {};\n")
    subprocess.run(["git", "add", "src/example.hpp"], cwd=tmp_path, check=True)
    (tmp_path / "Doxyfile").write_text(
        "PROJECT_NAME = Example\nOUTPUT_DIRECTORY = docs\n"
        "GENERATE_HTML = YES\nGENERATE_LATEX = NO\nQUIET = YES\n"
    )
    assert (documentation(tmp_path, ["src"], "Doxyfile") == 0) is documented


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """Use tracked files so Git discovery and dirty edits are exercised."""
    if not shutil.which("doxygen"):
        pytest.skip("Doxygen unavailable")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/api.hpp").write_text("/** Public API. */\nstruct Api {};\n")
    subprocess.run(["git", "add", "src"], cwd=tmp_path, check=True)
    (tmp_path / "Doxyfile").write_text("GENERATE_HTML = YES\nOUTPUT_DIRECTORY = stray\n")
    return tmp_path


def test_all_diagnostics(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A warning must not suppress inventory or later signature diagnostics."""
    (project / "src/api.hpp").write_text(
        "class Missing {};\n/** Public API. */\nstruct Api {\n"
        "int count;\nvoid reset();\n/** Read. */\nint read(int index);\n};\n"
    )
    assert documentation(project, ["src"], "Doxyfile") != 0
    text = capsys.readouterr().out
    for name in ("Missing", "count", "reset", "read", "@param index", "@return"):
        assert name in text
    assert not list(project.rglob("*.sha256"))


def test_cache_and_output(project: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Skip successful validation only when every fingerprint still matches."""
    from forge_ci.native_docs import run_logged

    def validate() -> int:
        return documentation(project, ["src"], "Doxyfile")

    assert validate() == 0
    assert not (project / "stray").exists()
    assert not list(project.rglob("*.html"))
    with patch("forge_ci.native_docs.run_logged", wraps=run_logged) as runner:
        assert validate() == 0
        runner.assert_not_called()
        (project / "Doxyfile").write_text("PROJECT_NAME = Changed\n")
        assert validate() == 0
        assert runner.called
        runner.reset_mock()
        with patch(
            "forge_ci.native_docs.run_owned", return_value=subprocess.CompletedProcess([], 0, "new")
        ):
            assert validate() == 0
        assert runner.called
    assert "cached" in capsys.readouterr().out
    with patch("forge_ci.native_docs.run_logged", wraps=run_logged) as runner:
        assert documentation(project, ["src"], "Doxyfile", cache=False) == 0
        assert runner.call_count == 2
        runner.reset_mock()
        with patch("forge_ci.native_docs.run_owned", side_effect=OSError("unknown version")):
            assert validate() == 0
            assert validate() == 0
        assert runner.call_count == 4
    assert documentation(project, ["src"], "Doxyfile", html=True) == 0
    assert (project / "build/forge-ci/documentation/html/index.html").exists()
    (project / "src/api.hpp").write_text("struct Broken {};\n")
    assert validate() != 0


def test_profile_scope(project: Path) -> None:
    (project / "src/api.hpp").write_text(
        "/** API. */\nclass Api {\npublic:\n"
        "/** Read.\n * @param index Position.\n * @return Result.\n */\n"
        "int read(int index);\nprivate:\nint secret;\n};\n"
    )
    assert documentation(project, ["src"], "Doxyfile") == 0
    assert documentation(project, ["src"], "Doxyfile", profile="release") != 0


def test_cmake_target(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Recheck changed headers on an otherwise up-to-date build."""
    import sys

    cmake = shutil.which("cmake")
    if not cmake:
        pytest.skip("CMake unavailable")
    engine = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PYTHONPATH", str(engine))
    (project / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "cpp"\n[native]\nsource_roots = ["src"]\n'
    )
    (project / "CMakeLists.txt").write_text(
        "cmake_minimum_required(VERSION 3.18)\nproject(example NONE)\n"
        f'include("{engine}/forge_ci/ForgeDocumentation.cmake")\n'
        "add_custom_target(example ALL)\n"
        f'forge_enforce_documentation(example PYTHON "{sys.executable}" PROFILE release)\n'
    )
    subprocess.run([cmake, "-S", ".", "-B", "out"], cwd=project, check=True)
    build = [cmake, "--build", "out"]
    subprocess.run(build, cwd=project, check=True)
    assert not (project / "out/forge-documentation/release.sha256").exists()
    (project / "src/api.hpp").write_text("struct Broken {};\n")
    assert subprocess.run(build, cwd=project, check=False).returncode != 0


@pytest.mark.parametrize(("action", "html"), [("docs", False), ("docs-build", True)])
@pytest.mark.parametrize("hosted", [False, True])
def test_cli_documentation(
    tmp_path: Path, action: str, html: bool, hosted: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The public commands share policy and only docs-build requests HTML."""
    for name in ("CI", "GITHUB_ACTIONS"):
        if hosted:
            monkeypatch.setenv(name, "true")
        else:
            monkeypatch.delenv(name, raising=False)
    import sys

    from forge_ci.cli import main

    (tmp_path / "src").mkdir()
    (tmp_path / "Doxyfile").touch()

    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "cpp"\n[native]\nsource_roots = ["src"]\n'
        '[native.documentation]\nconfig = "Doxyfile"\nprofile = "release"\n'
    )
    with (
        patch.object(sys, "argv", ["forge-ci", "--repo", str(tmp_path), action]),
        patch("forge_ci.native_docs.documentation", return_value=0) as validate,
    ):
        assert main(_environment_checked=True) == 0
        validate.assert_called_once_with(
            tmp_path, ["src"], "Doxyfile", {}, profile="release", html=html, cache=not hosted
        )


def test_advisory_policy_cannot_hide_placeholders(project: Path) -> None:
    """Keep annotation severity separate from unresolved scaffolding."""
    from forge_ci.policy import DOCUMENTATION_WARNING

    header = project / "src/api.hpp"
    header.write_text("/** Public API. */\nstruct Api {\n/** Read. */\nint read(int index);\n};\n")
    assert documentation(project, ["src"], "Doxyfile", {}) == DOCUMENTATION_WARNING
    assert documentation(project, ["src"], "Doxyfile", {"annotations": "error"}) == 1
    header.write_text("/** @brief FORGE_DOC_REQUIRED */\nstruct Api {};\n")
    assert documentation(project, ["src"], "Doxyfile", {}) == 1


@pytest.mark.parametrize(("profile", "scope"), [("full", "development"), ("release", "release")])
def test_fresh_qualification(tmp_path: Path, profile: str, scope: str) -> None:
    """Inspect the configured gate without running compilation or validation."""
    import sys

    from forge_ci.cli import main

    (tmp_path / "src").mkdir()
    (tmp_path / "Doxyfile").touch()
    (tmp_path / "forge-ci.toml").write_text(
        'schema_version = 1\nlanguage = "cpp"\n[severity]\nannotations = "error"\n'
        '[native]\nsource_roots = ["src"]\n[native.documentation]\nconfig = "Doxyfile"\n'
    )
    with (
        patch.object(
            sys, "argv", ["forge-ci", "--repo", str(tmp_path), "validate", "--profile", profile]
        ),
        patch("forge_ci.environment_health.host_readiness", return_value=0),
        patch("forge_ci.native_diagnostics.validate_native", return_value=0) as stages,
        patch("forge_ci.native_docs.documentation", return_value=0) as validate,
    ):
        assert main(_environment_checked=True) == 0
        assert dict(stages.call_args.args[1])["Native documentation"]() == 0
        validate.assert_called_once_with(
            tmp_path,
            ["src"],
            "Doxyfile",
            {"annotations": "error"},
            profile=scope,
            html=False,
            cache=False,
        )


def test_xml_and_output_boundaries(tmp_path: Path) -> None:
    from forge_ci.native_docs import _inventory

    xml = tmp_path / "xml"
    xml.mkdir()
    (xml / "index.xml").write_text('<index><compound kind="class" refid="../outside"/></index>')
    with pytest.raises(ValueError, match="Unsafe"):
        _inventory(xml, tmp_path, "release", [])
    (tmp_path / "Doxyfile").touch()
    (tmp_path / "out").symlink_to(xml, target_is_directory=True)
    with (
        patch("forge_ci.native_docs.platform_tool", return_value="/usr/bin/doxygen"),
        patch("forge_ci.native_docs.sources", return_value=[]),
        pytest.raises(ValueError, match="Unsafe"),
    ):
        documentation(tmp_path, ["src"], "Doxyfile", output=tmp_path / "out")
