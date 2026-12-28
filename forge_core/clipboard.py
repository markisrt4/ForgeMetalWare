"""Copy diagnostic text using the available platform clipboard."""

import argparse
import base64
import os
import re
import shlex
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from types import FrameType
from typing import IO

from forge_core.clipboard_progress import compact_pytest
from forge_core.diagnostic_store import DiagnosticStore, history_json
from forge_core.diagnostics import compact_commands, fit_report


def clipboard_command() -> list[str] | None:
    """Return the available clipboard command for the current session."""
    candidates: list[list[str]] = []
    if (
        sys.platform == "android"
        or os.environ.get("TERMUX_VERSION")
        or os.environ.get("PREFIX", "").endswith("/com.termux/files/usr")
    ):
        candidates.append(["termux-clipboard-set"])
    if os.environ.get("WAYLAND_DISPLAY"):
        candidates.append(["wl-copy"])
    if os.environ.get("DISPLAY"):
        candidates.extend(
            [["xclip", "-selection", "clipboard"], ["xsel", "--clipboard", "--input"]]
        )
    if sys.platform == "darwin":
        candidates.append(["pbcopy"])
    if sys.platform == "win32" or os.environ.get("WSL_DISTRO_NAME"):
        candidates.extend([["clip.exe"], ["clip"]])
    for command in candidates:
        if shutil.which(command[0]):
            return command
    return None


def summarize_builds(lines: list[str]) -> list[str]:
    """Collapse only completed successful local package-build stages."""
    result: list[str] = []
    pending: list[str] = []
    for line in lines:
        if line.startswith("+ ") and line.endswith(" -m build"):
            result.extend(pending)
            pending = [line]
        elif pending:
            pending.append(line)
            if line.startswith("Stage completed:"):
                if line.startswith("Stage completed: exit 0 ") and any(
                    item.startswith("Successfully built ") for item in pending
                ):
                    result.append(pending[0])
                    result.extend(
                        item
                        for item in pending[1:-1]
                        if item.startswith("Successfully built ")
                        or re.search(r"warning|error", item, re.IGNORECASE)
                    )
                    result.append(line)
                else:
                    result.extend(pending)
                pending = []
        else:
            result.append(line)
    result.extend(pending)
    return result


def summarize(data: bytes) -> bytes:
    """Condense complete successful pytest runs; preserve all uncertain diagnostics."""
    try:
        value = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    lines = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", value).splitlines()
    lines = [line for line in lines if not line.startswith("FORGE_TEST ")]
    outcome = re.compile(
        r"^(?:=+\s*)?\d+ (?:passed|failed|skipped|error[s]?|xfailed|xpassed|deselected)"
        r".*\bin \d+(?:\.\d+)?s(?: \(\d+:\d+:\d+\))?(?:\s*=+)?$"
    )
    # Only remove known pytest boilerplate from complete runs. Unknown lines
    # (including tracebacks, setup failures and other tools) remain intact.
    progress = re.compile(r"^\S+\.py\s+[.sSxX]+\s+\[\s*\d+%\]$")
    verbose_progress = re.compile(r"^\S+\.py::\S+\s+(?:PASSED|SKIPPED|XFAIL)\s+\[\s*\d+%\]$")
    result: list[str] = []
    pending: list[str] = []
    for line in lines:
        if re.fullmatch(r"=+ test session starts =+", line):
            result.extend(pending)
            pending = [line]
        elif pending:
            pending.append(line)
            if outcome.fullmatch(line):
                boundary = next(
                    (
                        index
                        for index, item in enumerate(pending)
                        if re.match(
                            r"^=+ (?:FAILURES|ERRORS|WARNINGS|short test summary)",
                            item,
                        )
                    ),
                    len(pending),
                )
                result.extend(
                    item
                    for item in pending[:boundary]
                    if not (
                        progress.fullmatch(item)
                        or verbose_progress.fullmatch(item)
                        or re.fullmatch(r"=+ test session starts =+", item)
                        or item.startswith(
                            (
                                "platform ",
                                "rootdir: ",
                                "configfile: ",
                                "testpaths: ",
                                "plugins: ",
                                "collected ",
                            )
                        )
                    )
                )
                result.extend(pending[boundary:])
                pending = []
        else:
            result.append(line)
    result.extend(pending)
    result = summarize_builds(result)
    if not any(outcome.fullmatch(line) for line in lines):
        if result == lines and "FORGE_TEST " not in value:
            return data
        return ("\n".join(result) + "\n").encode("utf-8")
    # Do not apply global progress filters to diagnostic bodies.
    if any(
        re.match(r"^=+ (?:FAILURES|ERRORS|WARNINGS|short test summary)", line) for line in lines
    ):
        return ("\n".join(result) + "\n").encode("utf-8")
    # Preserve unknown output, but discard successful hosted job step chatter.
    result = [
        line
        for line in result
        if not re.fullmatch(r"[.sSxX]+\s+\[\s*\d+%\]", line)
        and not re.fullmatch(r"\s+✓ (?:Run |Post Run |Set up job$|Complete job$).*", line)
    ]
    return ("\n".join(result) + "\n").encode("utf-8")


def quality_report(
    root: Path,
    log: IO[bytes],
    ranges: Sequence[tuple[int, int] | tuple[str, int, int]],
    summary: str,
    log_path: str | None,
) -> bytes:
    """Build a focused report without discarding the original diagnostic log."""

    def revision(*args: str) -> str:
        try:
            result = subprocess.run(
                ["git", *args],
                cwd=root,
                capture_output=True,
                text=True,
                check=False,
                timeout=5,
            )
            return result.stdout.strip() if result.returncode == 0 else "unknown"
        except (OSError, subprocess.TimeoutExpired):
            return "unknown"

    header = (
        f"Repository: {root.name}\n"
        f"Branch: {revision('rev-parse', '--abbrev-ref', 'HEAD')}\n"
        f"Commit: {revision('rev-parse', 'HEAD')}\n"
        f"Diagnostic log: {log_path or 'not persisted (configuration)'}\n\n"
        f"{summary}\n\n"
    ).encode()
    mode = os.environ.get("FORGE_CLIPBOARD_MODE", "failures")
    if mode == "summary":
        return sanitize_report(header)
    if mode == "full":
        log.seek(0)
        complete = compact_commands(
            sanitize_report(header + log.read().removesuffix((summary + "\n").encode()))
        )
        if not ranges or len(complete) <= _output_limit(None):
            return complete
    sections = []
    for index, entry in enumerate(ranges, 1):
        if len(entry) == 3:
            name, start, end = entry
        else:
            start, end = entry
            name = str(index)
        log.seek(start)
        section = summarize(log.read(end - start))
        sections.append(f"--- Forge stage: {name} ---\n".encode() + compact_pytest(section))
    return compact_commands(sanitize_report(header + b"\n".join(sections)))


MAX_RELAY_BYTES = 1024 * 1024


def sanitize_report(data: bytes) -> bytes:
    """Suppress recognizable credentials in automatic validation reports."""
    text = data.decode("utf-8", errors="replace")
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    text = re.sub(r"(?m)^[ \t\r\x1e]*FORGE_TEST [^\n]*\n?", "", text)
    text = re.sub(
        r"-----BEGIN [^-\n]*PRIVATE KEY-----.*?(?:-----END [^-\n]*PRIVATE KEY-----|\Z)",
        "[REDACTED PRIVATE KEY]",
        text,
        flags=re.DOTALL,
    )
    text = re.sub(
        r"(?im)^.*(?:password|passwd|secret|api[_-]?key|access[_-]?token|authorization)"
        r"\s*['\"]?\s*[:=].*$",
        "[REDACTED CREDENTIAL LINE]",
        text,
    )
    text = re.sub(
        r"(?i)(https?://)[^\s/@]+:[^\s/@]+@",
        r"\1[REDACTED]@",
        text,
    )
    text = re.sub(
        r"(?i)\b(?:gh[pousr]_[a-z0-9_]{20,}|github_pat_[a-z0-9_]{20,}|"
        r"AKIA[A-Z0-9]{16}|Bearer\s+[a-z0-9._~+/=-]{12,})\b",
        "[REDACTED TOKEN]",
        text,
    )
    return text.encode()


def _output_limit(max_bytes: int | None, *, transport: bool = True) -> int:
    limit = max_bytes
    if limit is None:
        try:
            limit = max(1024, int(os.environ.get("FORGE_CLIPBOARD_MAX_BYTES", "131072")))
        except ValueError:
            limit = 131072
    if not transport:
        return limit
    limit = min(limit, MAX_RELAY_BYTES)
    command = clipboard_command()
    if command and Path(command[0]).name == "termux-clipboard-set":
        limit = min(limit, 240000)
    elif (
        not command
        and not os.environ.get("FORGE_CLIPBOARD_SOCKET")
        and os.environ.get("SSH_CONNECTION")
    ):
        limit = min(limit, 75000)
    return limit


def bounded_report(data: bytes, max_bytes: int | None = None) -> bytes:
    """Fit automatic and interactive reports within transport limits."""
    return fit_report(data, _output_limit(max_bytes))


def relay(data: bytes, path: str, *, verify: bool = False) -> bool:
    """Send bounded clipboard data and require a backend acknowledgment."""
    if len(data) > MAX_RELAY_BYTES:
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(20)
            client.connect(path)
            client.sendall(data)
            client.shutdown(socket.SHUT_WR)
            if client.recv(1) != b"1":
                return False
            return not verify or client.recv(1) == b"V"
    except OSError:
        return False


def probe_relay(path: str) -> bool:
    """Check the relay using the empty health request (requires an updated listener)."""
    return relay(b"", path)


def stop_listener(_signum: int, _frame: FrameType | None) -> None:
    """Allow normal socket cleanup on service termination."""
    raise KeyboardInterrupt


def remove_owned_socket(path: Path, identity: os.stat_result) -> None:
    """Remove only the socket created by this listener."""
    try:
        current = path.lstat()
        if (current.st_dev, current.st_ino) == (identity.st_dev, identity.st_ino):
            path.unlink()
    except FileNotFoundError:
        pass


def listen(path: Path) -> int:
    """Serve an explicitly configured private local clipboard socket."""
    if clipboard_command() is None:
        print("No native clipboard backend available.", file=sys.stderr)
        return 1
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        print("Relay requires a private socket directory.", file=sys.stderr)
        return 1
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        previous = os.umask(0o077)
        try:
            server.bind(str(path))
        finally:
            os.umask(previous)
        identity = path.lstat()
        previous_handler = signal.signal(signal.SIGTERM, stop_listener)
        try:
            server.listen(4)
            print(f"Clipboard relay listening: {path}", file=sys.stderr)
            while True:
                connection, _ = server.accept()
                with connection:
                    connection.settimeout(5)
                    deadline = time.monotonic() + 5
                    data = bytearray()
                    try:
                        while len(data) <= MAX_RELAY_BYTES:
                            remaining = deadline - time.monotonic()
                            if remaining <= 0:
                                raise TimeoutError
                            connection.settimeout(remaining)
                            chunk = connection.recv(65536)
                            if not chunk:
                                break
                            data.extend(chunk)
                        success = (
                            clipboard_command() is not None
                            if not data
                            else len(data) <= MAX_RELAY_BYTES and copy_native(bytes(data))
                        )
                        connection.sendall(b"1" if success else b"0")
                        if success and (
                            verify_termux(bytes(data))
                            if data
                            else shutil.which("termux-clipboard-get") is not None
                        ):
                            connection.sendall(b"V")
                    except OSError:
                        continue
        except KeyboardInterrupt:
            return 0
        finally:
            signal.signal(signal.SIGTERM, previous_handler)
            remove_owned_socket(path, identity)


def copy_native(data: bytes) -> bool:
    """Deliver data using only a native clipboard backend."""
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("FORGE_CLIPBOARD_DISABLED") == "1":
        return False
    command = clipboard_command()
    if command and Path(command[0]).name == "termux-clipboard-set" and len(data) > 240000:
        print(
            "Clipboard limit exceeded. Use forge-clipboard --last or --json.",
            file=sys.stderr,
        )
        return False
    if command is None:
        return False
    try:
        return (
            subprocess.run(
                command,
                input=data,
                timeout=5,
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def copy(data: bytes, *, verify: bool = False) -> bool:
    """Copy bytes without turning clipboard failure into a quality failure."""
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("FORGE_CLIPBOARD_DISABLED") == "1":
        return False
    if clipboard_command() is not None:
        return copy_native(data) and (not verify or verify_termux(data))
    path = os.environ.get("FORGE_CLIPBOARD_SOCKET")
    if path:
        return relay(data, path, verify=True) if verify else relay(data, path)
    if verify:
        return False
    if not os.environ.get("SSH_CONNECTION") or len(data) > 75000:
        return False
    try:
        with open("/dev/tty", "wb") as terminal:
            terminal.write(b"\x1b]52;c;" + base64.b64encode(data) + b"\x07")
        print("OSC 52 transmitted; clipboard delivery is unconfirmed.", file=sys.stderr)
    except OSError:
        return False
    else:
        return True


def verify_termux(data: bytes) -> bool:
    """Compare native clipboard contents without printing private text."""
    reader = shutil.which("termux-clipboard-get")
    if reader is None:
        return False
    try:
        result = subprocess.run([reader], capture_output=True, timeout=10, check=False)
        return result.returncode == 0 and result.stdout == data
    except (OSError, subprocess.TimeoutExpired):
        return False


def redirected_file() -> str | None:
    """Return a reusable stdin filename when the platform exposes one."""
    try:
        if not stat.S_ISREG(os.fstat(sys.stdin.fileno()).st_mode):
            return None
        path = os.readlink(f"/proc/self/fd/{sys.stdin.fileno()}")
        if os.path.isabs(path) and os.path.isfile(path):
            return path
    except (OSError, ValueError):
        pass
    return None


def run_capture(command: list[str], args: argparse.Namespace) -> int:
    """Stream command output and retain a private log before clipboard delivery."""
    with tempfile.NamedTemporaryFile(prefix="forge-command-", suffix=".log", delete=False) as log:
        path = Path(log.name)
        try:
            with subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
            ) as child:
                assert child.stdout is not None
                while chunk := os.read(child.stdout.fileno(), 65536):
                    log.write(chunk)
                    sys.stdout.buffer.write(chunk)
                    sys.stdout.buffer.flush()
                status = child.wait()
        except OSError as exc:
            message = f"Command capture: {exc}\n"
            log.write(message.encode())
            print(message, end="", file=sys.stderr)
            status = 127 if isinstance(exc, FileNotFoundError) else 126
        except KeyboardInterrupt:
            status = 130
    status = 128 - status if status < 0 else status
    print(f"Command exit: {status}\nDiagnostic log: {path}", file=sys.stderr)
    print(f"forge-clipboard --full < {shlex.quote(str(path))}", file=sys.stderr)
    try:
        data = path.read_bytes()
        report = sanitize_report(
            f"Command exit: {status}\nDiagnostic log: {path}\n\n".encode() + data
        )
        try:
            DiagnosticStore(args.repo).append(report)
        except (OSError, sqlite3.Error, subprocess.CalledProcessError) as exc:
            print(f"Diagnostic retention unavailable: {exc}", file=sys.stderr)
        payload = (
            data if args.full else bounded_report(compact_pytest(summarize(report)), args.max_bytes)
        )
        if not copy(payload, verify=args.verify):
            print("Clipboard unavailable; original log retained.", file=sys.stderr)
    except (OSError, ValueError) as exc:
        print(f"Clipboard capture unavailable: {exc}", file=sys.stderr)
    return status


def main() -> int:
    """Copy a file or standard input and report the capture on stderr."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("filename", nargs="?", type=Path)
    parser.add_argument("--full", action="store_true", help="Copy unfiltered input")
    parser.add_argument("--listen", type=Path, help="Serve a private clipboard socket")
    parser.add_argument("--summary", action="store_true", help="Print without copying")
    parser.add_argument("--doctor", action="store_true", help="Report clipboard transport")
    parser.add_argument(
        "--probe",
        action="store_true",
        help="Check an updated relay without copying text",
    )
    parser.add_argument("--verify", action="store_true", help="Verify Termux clipboard readback")
    parser.add_argument("--last", action="store_true", help="Copy latest retained report")
    parser.add_argument("--status", action="store_true", help="Count retained reports")
    parser.add_argument("--clear", action="store_true", help="Clear current branch reports")
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--history", action="store_true", help="List retained reports")
    parser.add_argument("--json", action="store_true", help="Print retained reports as JSON")
    parser.add_argument(
        "--active",
        action="store_true",
        help="Select open diagnostics even when stdin is redirected",
    )
    parser.add_argument(
        "--max-bytes", type=int, help="Report byte limit (minimum 1024, default 131072)"
    )
    parser.add_argument(
        "--run", nargs=argparse.REMAINDER, help="Capture a command and its arguments"
    )
    args = parser.parse_args()
    if args.max_bytes is not None and args.max_bytes < 1024:
        parser.error("--max-bytes must be at least 1024")
    if args.run is not None:
        if (
            not args.run
            or args.filename is not None
            or any(
                (
                    args.listen,
                    args.summary,
                    args.doctor,
                    args.probe,
                    args.last,
                    args.status,
                    args.clear,
                    args.history,
                    args.json,
                    args.active,
                )
            )
        ):
            parser.error("--run requires a command and cannot be combined with other modes")
        return run_capture(args.run, args)
    limit = _output_limit(args.max_bytes, transport=False)
    if args.probe:
        path = os.environ.get("FORGE_CLIPBOARD_SOCKET")
        if path and probe_relay(path):
            print("Relay acknowledged health request.")
            if relay(b"", path, verify=True):
                print("Relay advertises Termux readback support.")
            else:
                print("Relay readback support not advertised.")
            return 0
        print(
            "Relay unavailable: check SSH forwarding and local listener.",
            file=sys.stderr,
        )
        return 1
    if args.doctor:
        print(f"Native backend: {clipboard_command()}")
        print(f"Relay socket: {os.environ.get('FORGE_CLIPBOARD_SOCKET', 'not configured')}")
        print(f"SSH session: {bool(os.environ.get('SSH_CONNECTION'))}")
        path = os.environ.get("FORGE_CLIPBOARD_SOCKET")
        if path:
            try:
                info = Path(path).stat()
                print(f"Relay socket exists: {stat.S_ISSOCK(info.st_mode)}")
            except OSError as exc:
                print(f"Relay socket unavailable: {exc}")
                return 1
            print("Use --probe after updating both relay endpoints.")
        return 0
    if args.listen is not None:
        try:
            return listen(args.listen)
        except OSError as exc:
            print(f"Clipboard listener: {exc}", file=sys.stderr)
            return 1
    if (
        args.last
        or args.active
        or args.status
        or args.history
        or args.json
        or args.clear
        or (args.filename is None and sys.stdin.isatty())
    ):
        if (
            args.filename is not None
            or sum(
                (
                    args.active,
                    args.last,
                    args.status,
                    args.clear,
                    args.history,
                    args.json,
                )
            )
            > 1
        ):
            parser.error("Choose one diagnostic session operation")
        try:
            store = DiagnosticStore(args.repo)
            if args.clear:
                store.clear()
                print("Current branch diagnostics cleared.")
                return 0
            if args.status:
                print(f"Retained reports: {len(store.reports())}")
                return 0
            if args.history or args.json:
                reports = store.reports()
                if args.json:
                    sys.stdout.buffer.write(history_json(store, reports, limit))
                else:
                    entries = []
                    for index, report in enumerate(reports, 1):
                        header = report.decode("utf-8", errors="replace").splitlines()[:4]
                        entries.append(f"Report {index}: " + " | ".join(header) + "\n")
                    sys.stdout.buffer.write(fit_report("".join(entries).encode(), limit))
                return 0
            data = store.render(last=True) if args.last else store.active()
        except (OSError, sqlite3.Error, subprocess.CalledProcessError) as exc:
            print(f"Diagnostic session unavailable: {exc}", file=sys.stderr)
            return 1
        if not data:
            print("No retained diagnostics." if args.last else "No active diagnostics.")
            return 0
        if args.summary:
            sys.stdout.buffer.write(fit_report(data, limit))
            return 0
        return 0 if copy(bounded_report(data, limit), verify=args.verify) else 1
    source = str(args.filename) if args.filename is not None else redirected_file()
    try:
        data = args.filename.read_bytes() if args.filename is not None else sys.stdin.buffer.read()
    except OSError as exc:
        print(f"Cannot read clipboard input: {exc}", file=sys.stderr)
        return 1
    if not args.full:
        data = compact_pytest(summarize(data))
        data = fit_report(data, limit) if args.summary else bounded_report(data, limit)
    if args.summary:
        sys.stdout.buffer.write(data)
        return 0
    delivered = copy(data, verify=True) if args.verify else copy(data)
    if delivered:
        if args.verify:
            print("Clipboard readback matches submitted bytes.", file=sys.stderr)
        lines = data.count(b"\n") + int(bool(data) and not data.endswith(b"\n"))
        print(f"{lines:,} lines submitted to clipboard transport.", file=sys.stderr)
        if source is not None:
            print(
                f"To copy full log:\nforge-clipboard --full < {shlex.quote(source)}",
                file=sys.stderr,
            )
        return 0
    if args.verify:
        print(
            "Clipboard delivery could not be verified; clipboard may have changed.",
            file=sys.stderr,
        )
    else:
        print("Clipboard unavailable; original input is unchanged.", file=sys.stderr)
    return 1
