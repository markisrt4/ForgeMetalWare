"""Regression coverage for accidental literal newline escape correction."""

import pytest

from forge_ci.maintenance_escapes import repair


@pytest.mark.parametrize(
    ("source", "expected", "codes"),
    [
        ("import os\\n\n", "import os\n", [(1, "FCW001")]),
        ("x = 1\\r\\n\r\n", "x = 1\r\n", [(1, "FCW002")]),
        ("x = 1\\n\ny = 2\\n\n", "x = 1\ny = 2\n", [(1, "FCW001"), (2, "FCW001")]),
        ('message = "hello\\n"\n', 'message = "hello\\n"\n', []),
        ("# comment\\n\n", "# comment\\n\n", []),
        ('text = """hello\\n\nworld"""\n', 'text = """hello\\n\nworld"""\n', []),
        ("x = 1\\n\nif:\n", "x = 1\\n\nif:\n", []),
        ("x = 1\\n + 2\n", "x = 1\\n + 2\n", []),
    ],
)
def test_repair(source, expected, codes):
    """Repair only parser-confirmed suffixes and require idempotency."""
    assert repair(source) == (expected, codes)
    assert repair(expected) == (expected, [])
