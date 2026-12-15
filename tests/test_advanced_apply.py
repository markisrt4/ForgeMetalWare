"""Exercise conservative advanced correction execution."""

from forge_ci.advanced_apply import apply_safe
from forge_ci.advanced_diagnostics import Diagnostic


def test_apply_preserves_comments_and_is_idempotent(tmp_path):
    path = tmp_path / "example.py"
    path.write_bytes(b"def example():\r\n    return None  # keep\r\n")
    finding = Diagnostic("RET501", str(path), 2, 5)
    assert apply_safe(tmp_path, [finding, finding]) == 1
    assert path.read_bytes() == b"def example():\r\n    return  # keep\r\n"
    assert apply_safe(tmp_path, [finding]) == 0


def test_exception_contract_is_not_changed(tmp_path):
    path = tmp_path / "example.py"
    original = 'raise ValueError("invalid")\n'
    path.write_text(original, encoding="utf-8")
    assert apply_safe(tmp_path, [Diagnostic("TRY004", str(path), 1, 1)]) == 0
    assert path.read_text(encoding="utf-8") == original


def test_external_and_symlink_sources_are_not_changed(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    outside = tmp_path / "outside.py"
    original = "def example():\n    return None\n"
    outside.write_text(original, encoding="utf-8")
    link = root / "linked.py"
    link.symlink_to(outside)
    findings = [
        Diagnostic("RET501", str(outside), 2, 5),
        Diagnostic("RET501", str(link), 2, 5),
    ]
    assert apply_safe(root, findings) == 0
    assert outside.read_text(encoding="utf-8") == original
