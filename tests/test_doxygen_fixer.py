"""Regression coverage for deterministic Doxygen corrections."""

from pathlib import Path
from runpy import run_path

import pytest

_TOOL = run_path(str(Path(__file__).resolve().parents[1] / "forge_ci_engine/check_docstrings.py"))
fix = _TOOL["documentation_fixes"]
apply = _TOOL["apply_fixes"]
errors = _TOOL["documentation_errors"]


def test_scoped_vocabulary_and_idempotency(tmp_path):
    path = tmp_path / "example.py"
    path.write_text(
        '"""! @brief Example."""\n'
        "def first(value: int) -> int:\n"
        '    """Return the value."""\n'
        "    return value  # preserve this\n"
        "def second(value: int) -> int:\n"
        '    """Return the value."""\n'
        "    return value\n",
        encoding="utf-8",
    )
    vocabulary = {"example.py::first::value": "First input."}
    result = fix(path, vocabulary, root=tmp_path)
    assert result.count("@param value First input.") == 1
    assert result.count("@return The value.") == 2
    assert "return value  # preserve this" in result
    path.write_text(result, encoding="utf-8")
    assert fix(path, vocabulary, root=tmp_path) == result
    assert any("second: missing @param value" in error for error in errors(tmp_path))


def test_preview_constructor_unicode_crlf(tmp_path):
    path = tmp_path / "example.py"
    original = (
        '"""Example café."""\r\n'
        "class Example:\r\n"
        '    """Example class."""\r\n'
        "    def __init__(self, value: int) -> None:\r\n"
        "        self.value = value\r\n"
    ).encode()
    path.write_bytes(original)
    vocabulary = {"example.py::Example.__init__::value": "Initial value."}
    proposed = {}
    assert apply(tmp_path, preview=True, vocabulary=vocabulary, proposed=proposed) == 1
    assert path.read_bytes() == original
    result = proposed[path]
    assert "café" in result
    assert "@param self" in result
    assert "@param value Initial value." in result
    assert "@return" not in result
    assert "\n" not in result.replace("\r\n", "")
    assert not errors(tmp_path, proposed=proposed)
    assert apply(tmp_path, vocabulary=vocabulary) == 1
    assert apply(tmp_path, vocabulary=vocabulary) == 0


def test_async_variadic_and_compound_return(tmp_path):
    path = tmp_path / "example.py"
    path.write_text(
        '"""! @brief Example."""\n'
        "@decorator\n"
        "async def process(value, /, *args, flag=False, **kwargs) -> int:\n"
        '    """Process input and return a count."""\n'
        "    return 1\n",
        encoding="utf-8",
    )
    vocabulary = {
        f"example.py::process::{name}": f"Input {name}."
        for name in ("value", "args", "flag", "kwargs")
    }
    result = fix(path, vocabulary, root=tmp_path)
    assert "@return A count." in result
    assert "@decorator\nasync def" in result
    assert not errors(tmp_path, proposed={path: result})


def test_unsupported_literal_is_not_rewritten(tmp_path):
    path = tmp_path / "example.py"
    original = 'r"""Raw documentation."""\n'
    path.write_text(original, encoding="utf-8")
    assert fix(path, root=tmp_path) == original
    assert errors(tmp_path)


def test_multiline_preserves_indented_example(tmp_path):
    path = tmp_path / "example.py"
    original = (
        '"""! @brief Example."""\n'
        "def process(value: int) -> int:\n"
        '    """Return the value.\n'
        "\n"
        "    Example:\n"
        "        process(1)\n"
        '    """\n'
        "    return value\n"
    )
    path.write_text(original, encoding="utf-8")
    vocabulary = {"example.py::process::value": "Input value."}
    result = fix(path, vocabulary, root=tmp_path)
    assert "    Example:\n        process(1)\n" in result
    assert "@param value Input value." in result
    assert "@return The value." in result
    path.write_text(result, encoding="utf-8")
    assert fix(path, vocabulary, root=tmp_path) == result


def test_explicit_optional_return_description(tmp_path):
    path = tmp_path / "example.py"
    path.write_text(
        '"""! @brief Example."""\n'
        "def lookup() -> int | None:\n"
        '    """Look up a record."""\n'
        "    return None\n",
        encoding="utf-8",
    )
    vocabulary = {"example.py::lookup::@return": "Record or None."}
    result = fix(path, vocabulary, root=tmp_path)
    assert "@return Record or None." in result
    assert not errors(tmp_path, proposed={path: result})


def test_concatenated_literal_is_not_rewritten(tmp_path):
    path = tmp_path / "example.py"
    original = '"""First.""" """Second."""\n'
    path.write_text(original, encoding="utf-8")
    assert fix(path, root=tmp_path) == original


def test_same_filename_in_different_directories(tmp_path):
    vocabulary = {"first/example.py::process::value": "First input."}
    for directory in ("first", "second"):
        path = tmp_path / directory / "example.py"
        path.parent.mkdir()
        path.write_text(
            '"""! @brief Example."""\n'
            "def process(value: int) -> None:\n"
            '    """Process input."""\n'
            "    pass\n",
            encoding="utf-8",
        )
        result = fix(path, vocabulary, root=tmp_path)
        assert ("@param value First input." in result) == (directory == "first")


@pytest.mark.parametrize(
    "payload",
    [
        "[]",
        "{",
        '{"example.py::f::x": "One.", "example.py::f::x": "Two."}',
        '{"../example.py::f::x": "Input."}',
        '{"example.py::::x": "Input."}',
        '{"example.py::f::x": 42}',
        '{"example.py::f::x": "@return injected"}',
        '{"example.py::f::x": " "}',
        '{"example.py::f::x": "Line\\nBreak"}',
    ],
)
def test_invalid_vocabulary(tmp_path, payload):
    path = tmp_path / "vocabulary.json"
    path.write_text(payload, encoding="utf-8")
    with pytest.raises(TypeError if payload == "[]" else ValueError):
        _TOOL["load_vocabulary"](path)


def test_valid_vocabulary(tmp_path):
    path = tmp_path / "vocabulary.json"
    path.write_text('{"example.py::f::@return": "Result."}', encoding="utf-8")
    assert _TOOL["load_vocabulary"](path) == {"example.py::f::@return": "Result."}


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_restore_missing_parameter_before_return(tmp_path, newline):
    path = tmp_path / "example.py"
    original = (
        '"""! @brief Example."""\n'
        "def process(first, /, *args, flag=False, **kwargs) -> int:\n"
        '    """! @brief Process input.\n'
        "    @param first First input.\n"
        "        Additional detail.\n"
        "    @param args Extra inputs.\n"
        "    @param flag Enable processing.\n"
        "    @param kwargs Extra options.\n"
        "    @return Result.\n"
        '    """\n'
        "    return 1\n"
    ).replace("\n", newline)
    damaged = original.replace("    @param args Extra inputs." + newline, "").replace(
        "    @param kwargs Extra options." + newline, ""
    )
    path.write_bytes(damaged.encode())
    vocabulary = {
        "example.py::process::args": "Extra inputs.",
        "example.py::process::kwargs": "Extra options.",
    }
    assert fix(path, vocabulary, root=tmp_path) == original
    path.write_bytes(original.encode())
    assert fix(path, vocabulary, root=tmp_path) == original
