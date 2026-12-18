"""! @brief Hold host coordination locks for the lifetime of a GitHub job worker."""

import fcntl
import os
import select
import subprocess
import sys
from pathlib import Path

LOCK_ROOT = Path("/var/lib/forge-ci-locks")


def worker_pid() -> int:
    """! @brief Locate the GitHub job worker in the hook's process ancestry."""
    pid = os.getppid()
    while pid > 1:
        if Path(f"/proc/{pid}/comm").read_text().strip() == "Runner.Worker":
            return pid
        status = Path(f"/proc/{pid}/status").read_text().splitlines()
        pid = int(next(line.split()[1] for line in status if line.startswith("PPid:")))
    raise RuntimeError("GitHub job worker not found")


def hold(pidfd: int, ready: int, root: Path, worker: int | None = None) -> None:
    """! @brief Retain locks until the original worker process exits."""
    poll = select.poll()
    poll.register(pidfd, select.POLLIN)
    with (root / "workload.lock").open("rb") as workload:
        fcntl.flock(workload, fcntl.LOCK_EX)
        with (root / "storage.lock").open("rb") as storage:
            fcntl.flock(storage, fcntl.LOCK_SH)
            if poll.poll(0):
                return
            # Persistent admission marker survives a killed holder.
            # Only offline reconciliation may clear it.
            admission = root / "admission"
            if not admission.is_dir() or admission.is_symlink():
                return
            independent = admission / "independent.pending"
            if independent.exists() or independent.is_symlink():
                return
            marker = admission / "runner.pending"
            marker.mkdir()
            if worker is not None:
                # Installed script and repository imports have different roots.
                from importlib import import_module

                module = import_module(
                    f"{__package__}.runner_cgroup" if __package__ else "runner_cgroup"
                )

                membership = Path(f"/proc/{worker}/cgroup").read_text().strip()
                if not membership.startswith("0::/") or not membership.endswith("/runner"):
                    return
                parent = (Path("/sys/fs/cgroup") / membership[4:]).parent
                module.create_job_group(parent, worker)
            os.write(ready, b"1")
            os.close(ready)
            poll.poll()
            # External Podman scopes require offline reconciliation.


def main() -> int:
    """! @brief Start a detached lock holder and wait for acquisition."""
    if len(sys.argv) == 5 and sys.argv[1] == "--hold":
        hold(int(sys.argv[2]), int(sys.argv[3]), LOCK_ROOT, int(sys.argv[4]) or None)
        return 0
    if len(sys.argv) != 1:
        return 2
    worker = worker_pid()
    pidfd = os.pidfd_open(worker)
    read_fd, write_fd = os.pipe()
    env = os.environ.copy()
    env.pop("RUNNER_TRACKING_ID", None)
    try:
        child = subprocess.Popen(
            [
                sys.executable,
                __file__,
                "--hold",
                str(pidfd),
                str(write_fd),
                str(worker if env.get("FORGE_CGROUP_PILOT") == "1" else 0),
            ],
            pass_fds=(pidfd, write_fd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=env,
        )
    finally:
        os.close(write_fd)
        os.close(pidfd)
    try:
        if os.read(read_fd, 1) != b"1":
            child.wait()
            return 1
    finally:
        os.close(read_fd)
    print("Forge workload and storage locks acquired", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
