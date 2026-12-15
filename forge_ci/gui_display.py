"""Provision a private X11 display for GUI regression tests."""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class GuiConfig:
    """Validated GUI execution settings."""

    backend: str = "xvfb"
    width: int = 1280
    height: int = 720
    depth: int = 24

    @classmethod
    def parse(cls, value: object) -> GuiConfig:
        """Validate a repository GUI configuration."""
        if not isinstance(value, dict) or value.keys() - {
            "backend",
            "width",
            "height",
            "depth",
        }:
            raise ValueError("Invalid testing.gui configuration")
        backend = value.get("backend", "xvfb")
        if backend not in ("xvfb", "interactive", "none"):
            raise ValueError("Invalid testing.gui.backend")
        width = value.get("width", 1280)
        height = value.get("height", 720)
        depth = value.get("depth", 24)
        if any(type(n) is not int or not 1 <= n <= 16384 for n in (width, height)):
            raise ValueError("GUI dimensions must be integers between 1 and 16384")
        if type(depth) is not int or depth not in (8, 16, 24, 32):
            raise ValueError("GUI depth must be 8, 16, 24 or 32")
        return cls(backend, width, height, depth)

    def description(self) -> str:
        """Describe the selected display policy."""
        return (
            f"GUI backend={self.backend} resolution={self.width}x{self.height} "
            f"depth={self.depth} isolation={self.backend != 'interactive'}"
        )


@contextmanager
def display_environment(
    config: GuiConfig | None, environment: dict[str, str], *, android: bool = False
) -> Iterator[dict[str, str]]:
    """Yield a test environment and release its private server on exit."""
    if config is None or config.backend == "interactive":
        yield environment.copy()
        return
    env = environment.copy()
    for key in (
        "DISPLAY",
        "WAYLAND_DISPLAY",
        "WAYLAND_SOCKET",
        "XAUTHORITY",
        "XDG_RUNTIME_DIR",
        "MIR_SOCKET",
    ):
        env.pop(key, None)
    env.update(QT_QPA_PLATFORM="xcb", GDK_BACKEND="x11", SDL_VIDEODRIVER="x11")
    if config.backend == "none":
        yield env
        return
    if not (sys.platform.startswith("linux") or android):
        raise OSError("Xvfb isolation requires Linux or Termux")
    binaries = {
        name: shutil.which(name, path=env.get("PATH"))
        for name in ("Xvfb", "xauth", "xdpyinfo")
    }
    if not all(binaries.values()):
        hint = (
            "pkg install x11-repo; pkg search xvfb"
            if android
            else "sudo apt install xvfb xauth x11-utils"
        )
        raise OSError(f"GUI isolation requires Xvfb, xauth and xdpyinfo. {hint}")
    with tempfile.TemporaryDirectory(prefix="forge-gui-") as directory:
        authority = Path(directory) / "Xauthority"
        authority.touch(mode=0o600)
        # X server owns display allocation; wildcard authority is private to this run.
        cookie = secrets.token_hex(16)
        record = (
            f"ffff 0000 0000 0012 4d49542d4d414749432d434f4f4b49452d31 0010 {cookie}\n"
        )
        subprocess.run(
            ["xauth", "-f", str(authority), "nmerge", "-"],
            input=record.encode(),
            env=env,
            check=True,
            capture_output=True,
            timeout=10,
        )
        env["XAUTHORITY"] = str(authority)
        read_fd, write_fd = os.pipe()
        server = None
        try:
            with tempfile.TemporaryFile() as diagnostics:
                try:
                    server = subprocess.Popen(
                        [
                            "Xvfb",
                            "-displayfd",
                            str(write_fd),
                            "-screen",
                            "0",
                            f"{config.width}x{config.height}x{config.depth}",
                            "-nolisten",
                            "tcp",
                            "-auth",
                            str(authority),
                        ],
                        env=env,
                        pass_fds=(write_fd,),
                        stdout=diagnostics,
                        stderr=diagnostics,
                        start_new_session=True,
                    )
                finally:
                    os.close(write_fd)
                os.set_blocking(read_fd, False)
                deadline = time.monotonic() + 15
                data = b""
                while time.monotonic() < deadline and server.poll() is None:
                    try:
                        data += os.read(read_fd, 64)
                    except BlockingIOError:
                        pass
                    if b"\n" in data:
                        number = data.strip()
                        if not number.isdigit():
                            raise OSError("Invalid Xvfb display allocation")
                        env["DISPLAY"] = ":" + number.decode()
                        probe = subprocess.run(
                            ["xdpyinfo"],
                            env=env,
                            capture_output=True,
                            timeout=3,
                            check=False,
                        )
                        if probe.returncode == 0:
                            yield env
                            return
                    time.sleep(0.05)
                diagnostics.seek(0)
                raise OSError(
                    "Xvfb startup failed: "
                    + diagnostics.read().decode(errors="replace")
                )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
            raise OSError(f"GUI display setup failed: {exc}") from exc
        finally:
            os.close(read_fd)
            if server is not None:
                if server.poll() is None:
                    server.terminate()
                    try:
                        server.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait()
