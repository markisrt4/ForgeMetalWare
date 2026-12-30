"""Track stage activity and parse native and pytest progress across output chunks."""

import codecs
import json
import re
from collections import deque

from forge_core import theme
from forge_core.diagnostics import hidden_activity, passed_test
from forge_core.lifecycle import StageEvent as StageEvent
from forge_core.provision_activity import ProvisionActivity
from forge_core.redaction import sanitize
from forge_core.work_activity import WorkActivity


class LiveProgress:
    """Maintain progress independently of the terminal renderer."""

    def __init__(self, stages: list[str] | None, provisioning: bool) -> None:
        self.work = WorkActivity()
        self.events = [StageEvent(name, "WAIT") for name in stages or []]
        self.provision = ProvisionActivity() if provisioning else None
        self.activity: deque[str] = deque(maxlen=12)
        self.pending_cr = False
        self.last_redraw = ""
        self.partial = ""
        self.cancelling = False
        self.pytest_percent: int | None = None
        self.pytest_active = False
        self.pytest_workers: int | None = None
        self.pytest_total: int | None = None
        self.pytest_reported: int | None = None
        self.pytest_completed: set[str] = set()
        self.pytest_failed = False
        self.native_progress = ""
        self.failure_details: dict[str, str] = {}
        self.error_excerpt = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    @staticmethod
    def test_record(line: str) -> bool:
        """Recognize pytest protocol lines even after terminal control sequences."""
        clean = re.sub(r"\x1b\[[0-9;]*m", "", line)
        return clean.lstrip(" \r\t\x1e").startswith("FORGE_TEST ")

    def capture_activity(self, chunk: bytes) -> None:
        """Assemble logical lines across arbitrary subprocess read boundaries."""
        for character in self.decoder.decode(chunk):
            if self.provision is not None and (
                character == "\r" or (character == "\n" and not self.pending_cr)
            ):
                if self.partial != self.last_redraw:
                    self.provision.observe(self.partial)
                self.last_redraw = self.partial if character == "\r" else ""
            if character == "\n":
                self.last_redraw = ""
            if self.pending_cr and character != "\n":
                self.partial = ""
            self.pending_cr = character == "\r"
            if character == "\n":
                if self.partial.startswith('Forge live {"work":'):
                    try:
                        self.work.receive(json.loads(self.partial[11:]).get("work"))
                    except (ValueError, AttributeError):
                        pass
                self.observe_pytest(self.partial)
                if not self.test_record(self.partial):
                    self.observe_test_completion(self.partial)
                    self.work.observe(self.partial.strip())
                    self.observe_native(self.partial)
                    self.observe_error(self.partial)
                    if not hidden_activity(self.partial):
                        self.activity.append(sanitize(self.partial))
                self.partial = ""
            elif not self.pending_cr:
                if self.provision is None:
                    if len(self.partial) < 2048 or not self.partial.startswith("\x1e"):
                        self.partial = (self.partial + character)[-2048:]
                elif len(self.partial) < 512:
                    self.partial += character

        self.observe_pytest(self.partial)
        self.observe_native(self.partial)

    def observe_error(self, line: str) -> None:
        """Retain the first recognizable diagnostic in the current stage."""
        clean = sanitize(line).strip()
        if clean.startswith("+ ") or passed_test(clean):
            return
        if not self.error_excerpt and re.search(
            r"(?:\b(?:ModuleNotFoundError|ImportError|RuntimeError|ValueError):"
            r"|^Would reformat:|: \d+ lines \(limit \d+\)|^E\s+(?:assert\b|AssertionError\b)"
            r"|\b(?i:fatal error|error):|^(?:FAILED|ERROR)\s|\] (?:FAILED|ERROR) |\.py::.* (?:FAILED|ERROR) \[)",
            clean,
        ):
            self.error_excerpt = clean[:512]

    def observe_native(self, line: str) -> None:
        """Display observed build and CTest progress, not estimated stage completion."""
        if not any(
            event.name.startswith("Native ") and event.outcome == "RUN" for event in self.events
        ):
            return
        clean = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
        if match := re.match(
            r"CTest passed=(\d+) failures=(\d+) skipped=(\d+) disabled=(\d+)", clean
        ):
            self.native_progress = (
                f"CTest {match[1]} pass {match[2]} fail {match[3]} skip {match[4]} off"
            )
        elif match := re.match(r"\[\s*(\d{1,3})%\]\s+.+", clean):
            percent = int(match[1])
            if percent <= 100:
                self.native_progress = f"Build {percent}%"
        elif match := re.match(r"(\d+)/(\d+)\s+Test\s+#\d+:.*", clean):
            done, total = int(match[1]), int(match[2])
            if 0 < done <= total and re.search(
                r"(?:Passed|Failed|Timeout|Not Run|Exception|Skipped|Disabled)", clean
            ):
                self.native_progress = f"CTest {done}/{total}"

    def observe_pytest(self, line: str) -> None:
        """Track standard pytest progress without clearing observed failures."""
        clean = re.sub(r"\x1b\[[0-9;]*m", "", line)
        if clean.startswith("+ ") and re.search(r"(?:^|\s)-m\s+pytest(?:\s|$)", clean):
            self.pytest_active = True
            workers = re.search(r"(?:^|\s)-n\s+(\d+)(?:\s|$)", clean)
            self.pytest_workers = int(workers[1]) if workers else None
        if self.test_record(clean):
            try:
                completed, total, failed, nodeid = json.loads(clean.partition("FORGE_TEST ")[2])
                if (
                    type(completed) is int
                    and type(total) is int
                    and type(failed) is int
                    and isinstance(nodeid, str)
                    and 0 <= completed <= total
                    and failed >= 0
                ):
                    self.pytest_active = True
                    self.pytest_total = total
                    self.pytest_reported = max(self.pytest_reported or 0, completed)
                    if total:
                        self.pytest_percent = max(
                            self.pytest_percent or 0, 100 * completed // total
                        )
                    self.pytest_failed |= failed > 0
            except (ValueError, TypeError):
                pass
            return
        if not self.pytest_active:
            return
        if match := re.search(r"\b(\d+) workers? \[(\d+) items\]", clean):
            self.pytest_workers = int(match[1])
            self.pytest_total = int(match[2])
        elif match := re.search(r"\bcollected (\d+) items?\b", clean):
            self.pytest_total = int(match[1])
        distributed = re.fullmatch(
            r"\[gw\d+\]\s+\[\s*(\d{1,3})%\]\s+"
            r"(PASSED|FAILED|SKIPPED|ERROR|XFAIL|XPASS|XFAILED|XPASSED)\s+(.+)",
            clean.strip(),
        )
        if distributed:
            value = int(distributed[1])
            if value <= 100:
                self.pytest_percent = max(self.pytest_percent or 0, value)
            if distributed[2] in {"FAILED", "ERROR", "XPASS", "XPASSED"}:
                self.pytest_failed = True
        percentage = re.fullmatch(
            r"(?:\S+\.py\s+)?[.FEsxX]+\s+"
            r"\[\s*(\d{1,3})%\]\s*"
            r"|\S+\.py::.+?\s+"
            r"(?:PASSED|FAILED|SKIPPED|ERROR|XFAIL|XPASS|XFAILED|XPASSED)"
            r"\s+\[\s*(\d{1,3})%\]\s*",
            clean,
        )
        if percentage:
            value = int(percentage[1] or percentage[2])
            if 0 <= value <= 100:
                self.pytest_percent = max(self.pytest_percent or 0, value)
        if passed_test(clean):
            return
        progress = re.fullmatch(r"(?:\S+\.py\s+)?([.FEsxX]+)(?:\s+\[\s*\d+%\])?\s*", clean)
        if (
            progress
            and any(marker in progress[1] for marker in "FEX")
            or re.match(r"^\s*(?:FAILED|ERROR)\s+", clean)
            or re.search(r"\] (?:FAILED|ERROR) |\.py::.* (?:FAILED|ERROR) \[", clean)
            or re.search(r"\b[1-9]\d* (?:failed|errors?)\b", clean)
        ):
            self.pytest_failed = True

    def observe_test_completion(self, line: str) -> None:
        """Count unique completed node IDs only from complete result lines."""
        if not self.pytest_active:
            return
        clean = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
        result = re.fullmatch(
            r"\[gw\d+\]\s+\[\s*\d{1,3}%\]\s+"
            r"(?:PASSED|FAILED|SKIPPED|ERROR|XFAIL|XPASS|XFAILED|XPASSED)\s+(.+)",
            clean,
        )
        if result:
            self.pytest_completed.add(result[1])
            self.work.last = sanitize(clean)[:160]

    def pytest_status(self) -> str:
        """Describe observed test progress without inferring counts."""
        parts = [f"{self.pytest_workers} workers"] if self.pytest_workers else []
        if self.pytest_percent is not None:
            parts.append(f"{self.pytest_percent}%")
        if self.pytest_total is not None:
            if self.pytest_reported is not None:
                parts.append(f"{self.pytest_reported}/{self.pytest_total} tests")
            elif self.pytest_completed:
                parts.append(f"{len(self.pytest_completed)}/{self.pytest_total} tests")
            else:
                parts.append(f"{self.pytest_total} collected")
        return " | ".join(parts) or "pytest …"

    def activity_style(self) -> str:
        """Keep pytest activity green until a failure marker is observed."""
        if not self.pytest_active:
            return theme.SECONDARY
        return theme.ERROR if self.pytest_failed else theme.SUCCESS

    def recent_lines(self) -> list[str]:
        """Include the unfinished line without treating chunks as new lines."""
        lines = list(self.activity)
        if (
            self.partial
            and not hidden_activity(self.partial)
            and not self.test_record(self.partial)
            and "\x1e" not in self.partial
        ):
            lines.append(sanitize(self.partial)[-160:])
        return lines[-12:]
