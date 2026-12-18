"""Keep structural metrics independent of formatting and execution."""

import hashlib

from forge_ci.metrics_analysis import analyze, coverage, structure


def test_normalized_blocks_and_complexity(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    source = (
        b"def original(x):\n    if x and x > 1:\n        for i in range(x):\n            print(i)\n"
        + b"    x += 1\n" * 7
    )
    digest = hashlib.sha256(source).hexdigest()
    first = analyze(source, digest)
    assert first == analyze(source, digest)
    assert first["functions"] == [{"line": 1, "lines": 11, "complexity": 4, "nesting": 2}]
    assert (
        first["blocks"]
        == structure(source.replace(b"original", b"renamed").replace(b"x +=", b"x  +="))["blocks"]
    )
    assert structure(b"def broken")["unparsed"]


def test_optional_coverage(tmp_path):
    assert coverage(tmp_path) is None
    report = tmp_path / "coverage.json"
    report.write_text('{"totals":{"percent_covered":87.5}}')
    assert coverage(tmp_path) == 87.5
    report.write_text("malformed")
    assert coverage(tmp_path) is None
