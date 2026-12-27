"""Track stage activity and parse native and pytest progress across output chunks."""

import codecs
import re
from collections import deque
from dataclasses import dataclass

from forge_core import theme
from forge_core.diagnostics import passed_test
from forge_core.provision_activity import ProvisionActivity
from forge_core.redaction import sanitize


@dataclass(frozen=True)
class StageEvent:
    """Describe a stage transition."""

    name: str
    outcome: str
    elapsed: float = 0.0


class LiveProgress:
    """Maintain progress independently of the terminal renderer."""

    def __init__(self, stages: list[str] | None, provisioning: bool) -> None:
        self.events = [StageEvent(name, "WAIT") for name in stages or []]
        self.provision = ProvisionActivity() if provisioning else None
        self.activity: deque[str] = deque(maxlen=12)
        self.pending_cr = False
        self.last_redraw = ""
        self.partial = ""
        self.cancelling = False
        self.pytest_percent: int | None = None
        self.pytest_active = False
        self.pytest_workers = 1
        self.pytest_failed = False
        self.native_progress = ""
        self.failure_details: dict[str, str] = {}
        self.error_excerpt = ""
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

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
                self.observe_pytest(self.partial)
                self.observe_native(self.partial)
                self.observe_error(self.partial)
                self.activity.append(sanitize(self.partial))
                self.partial = ""
            elif not self.pending_cr:
                if self.provision is None:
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
            r"|\b(?:fatal error|error):|^(?:FAILED|ERROR)\s|\] (?:FAILED|ERROR) |\.py::.* (?:FAILED|ERROR) \[)",
            clean,
        ):
            self.error_excerpt = clean[:512]

    def observe_native(self, line: str) -> None:
        """Display observed build and CTest progress, not estimated stage completion."""
        if not any(
            event.name == "Native matrix" and event.outcome == "RUN" for event in self.events
        ):
            return
        clean = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
        if match := re.match(r"\[\s*(\d{1,3})%\]\s+.+", clean):
            percent = int(match[1])
            if percent <= 100:
                self.native_progress = f"Build {percent}%"
        elif match := re.match(r"(\d+)/(\d+)\s+Test\s+#\d+:.*", clean):
            done, total = int(match[1]), int(match[2])
            if 0 < done <= total and re.search(
                r"(?:Passed|Failed|Timeout|Not Run|Exception)", clean
            ):
                self.native_progress = f"CTest {done}/{total}"

    def observe_pytest(self, line: str) -> None:
        """Track standard pytest progress without clearing observed failures."""
        clean = re.sub(r"\x1b\[[0-9;]*m", "", line)
        if clean.startswith("+ ") and re.search(r"(?:^|\s)-m\s+pytest(?:\s|$)", clean):
            self.pytest_active = True
            workers = re.search(r"(?:^|\s)-n\s+(\d+)(?:\s|$)", clean)
            self.pytest_workers = int(workers[1]) if workers else 1
        if not self.pytest_active:
            return
        if match := re.search(r"\b(\d+) workers? \[\d+ items\]", clean):
            self.pytest_workers = int(match[1])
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

    def activity_style(self) -> str:
        """Keep pytest activity green until a failure marker is observed."""
        if not self.pytest_active:
            return theme.SECONDARY
        return theme.ERROR if self.pytest_failed else theme.SUCCESS

    def recent_lines(self) -> list[str]:
        """Include the unfinished line without treating chunks as new lines."""
        lines = list(self.activity)
        if self.partial:
            lines.append(sanitize(self.partial)[-160:])
        return lines[-12:]
