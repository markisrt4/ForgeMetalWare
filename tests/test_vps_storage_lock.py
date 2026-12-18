"""Exercise shared and exclusive storage lock semantics without VPS hardware."""

import subprocess
from pathlib import Path


def test_storage_lock_contention(tmp_path: Path) -> None:
    """Readers coexist and an exclusive writer must wait for readers."""
    source = Path(__file__).resolve().parents[1] / "infrastructure" / "vps_storage_lock.sh"
    lock = tmp_path / "storage.lock"
    lock.touch()
    helper = tmp_path / "helper.sh"
    helper.write_text(source.read_text().replace("/var/lib/forge-ci-locks/storage.lock", str(lock)))
    command = 'source "$1"; forge_storage_lock shared; flock -sn "$2" true && ! flock -xn "$2" true'
    result = subprocess.run(
        ["bash", "-ec", command, "bash", str(helper), str(lock)],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    result = subprocess.run(
        [
            "bash",
            "-ec",
            'source "$1"; forge_storage_lock try-exclusive',
            "bash",
            str(helper),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr


def test_workload_lock_contention(tmp_path: Path) -> None:
    """! @brief Verify exclusive workload acquisition and release on process exit."""
    source = Path(__file__).resolve().parents[1] / "infrastructure/vps_storage_lock.sh"
    lock = tmp_path / "workload.lock"
    lock.touch()
    (tmp_path / "admission").mkdir()
    helper = tmp_path / "helper.sh"
    helper.write_text(source.read_text().replace("/var/lib/forge-ci-locks", str(tmp_path)))
    result = subprocess.run(
        [
            "bash",
            "-ec",
            'source "$1"; forge_workload_lock exclusive; ! flock -xn "$2" true',
            "bash",
            str(helper),
            str(lock),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    result = subprocess.run(
        ["flock", "-xn", str(lock), "true"],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
