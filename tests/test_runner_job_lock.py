"""! @brief Exercise runner lock lifetime using real Linux process descriptors."""

import os
import select
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(not hasattr(os, "pidfd_open"), reason="Linux pidfd required")
@pytest.mark.parametrize("kill_holder", [False, True])
def test_lock_holder_releases_after_worker_exit(tmp_path: Path, kill_holder: bool) -> None:
    """! @brief Verify locks survive hook return and release after worker exit."""
    for name in ("workload", "storage"):
        (tmp_path / f"{name}.lock").touch()
    (tmp_path / "admission").mkdir()
    worker = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    pidfd = os.pidfd_open(worker.pid)
    read_fd, write_fd = os.pipe()
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            (
                "from infrastructure.runner_job_lock import hold; import sys; from pathlib import Path; "
                "hold(int(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3]))"
            ),
            str(pidfd),
            str(write_fd),
            str(tmp_path),
        ],
        pass_fds=(pidfd, write_fd),
    )
    os.close(write_fd)
    os.close(pidfd)
    try:
        assert select.select([read_fd], [], [], 5)[0]
        assert os.read(read_fd, 1) == b"1"
        for name in ("workload", "storage"):
            result = subprocess.run(
                ["flock", "-xn", str(tmp_path / f"{name}.lock"), "true"],
                check=False,
                timeout=5,
            )
            assert result.returncode != 0
        if kill_holder:
            holder.kill()
            holder.wait(timeout=5)
            assert worker.poll() is None
        else:
            worker.terminate()
            worker.wait(timeout=5)
            assert holder.wait(timeout=5) == 0
        assert (tmp_path / "admission" / "runner.pending").is_dir()
        for name in ("workload", "storage"):
            subprocess.run(
                ["flock", "-xn", str(tmp_path / f"{name}.lock"), "true"],
                check=True,
                timeout=5,
            )
    finally:
        os.close(read_fd)
        worker.kill()
        worker.wait()
        holder.kill()
        holder.wait()


@pytest.mark.skipif(not hasattr(os, "pidfd_open"), reason="Linux pidfd required")
@pytest.mark.parametrize("marker", ["runner.pending", "independent.pending"])
def test_runner_rejects_stale_admission(tmp_path: Path, marker: str) -> None:
    """! @brief Reject a stale marker before acknowledging a runner job."""
    for name in ("workload", "storage"):
        (tmp_path / f"{name}.lock").touch()
    (tmp_path / "admission" / marker).mkdir(parents=True)
    pidfd = os.pidfd_open(os.getpid())
    read_fd, write_fd = os.pipe()
    try:
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "from infrastructure.runner_job_lock import hold; import sys; "
                    "from pathlib import Path; "
                    "hold(int(sys.argv[1]), int(sys.argv[2]), Path(sys.argv[3]))"
                ),
                str(pidfd),
                str(write_fd),
                str(tmp_path),
            ],
            pass_fds=(pidfd, write_fd),
            check=False,
            timeout=5,
        )
        assert result.returncode != 0 or marker == "independent.pending"
    finally:
        os.close(write_fd)
        os.close(pidfd)
        try:
            assert os.read(read_fd, 1) == b""
        finally:
            os.close(read_fd)
