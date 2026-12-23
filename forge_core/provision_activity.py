"""Interpret installer activity for the live provisioning display."""

import re
import time
from dataclasses import dataclass


@dataclass
class ProvisionActivity:
    """Track only activity reported by the current installer or verifier."""

    operation: str = "Preparing"
    dependency: str = ""
    started: float = 0.0
    finished: float | None = None
    stage_name: str = ""
    hits: int = 0
    misses: int = 0
    failure: str = ""

    def begin(self, stage: str, now: float) -> None:
        """Reset stage context while keeping observed cache totals."""
        self.operation = {
            "pip": "Resolving",
            "Dependency revisions": "Resolving",
            "Native packages": "Installing",
        }.get(stage, "Verifying")
        self.dependency = ""
        self.failure = ""
        self.stage_name = stage
        self.started = now
        self.finished = None

    def update(self, operation: str, dependency: str) -> None:
        """Keep the clock running across repeated installer messages."""
        if (operation, dependency) != (self.operation, self.dependency):
            self.operation, self.dependency = operation, dependency
            self.started = time.monotonic()

    def observe(self, line: str) -> None:
        """Interpret completed lines once, including carriage-return updates."""
        line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
        if not line or line.startswith("+ "):
            return
        if re.search(
            r"\b(?:fatal error:|error:|failed building wheel|\w+Error:)", line, re.IGNORECASE
        ):
            if not self.failure or "fatal error:" in line.lower():
                self.failure = line
            return
        if re.match(r"Using cached\s+\S|Cache hit(?:$|:| for )", line, re.IGNORECASE):
            self.hits += 1
        elif re.match(r"Cache miss(?:$|:| for )", line, re.IGNORECASE):
            self.misses += 1

        if line.startswith("Installing collected packages:"):
            packages = line.partition(":")[2].strip()
            if packages:
                self.update("Installing", packages)
            return

        for operation, pattern in (
            ("Resolving", r"Collecting|Resolving|Processing|Obtaining|Using cached"),
            ("Downloading", r"Downloading|Fetching"),
            ("Compiling", r"Building (?:wheel|editable) for|Compiling|Building"),
            ("Installing", r"Installing"),
            ("Verifying", r"Verifying|Checking|Requirement already satisfied:"),
        ):
            match = re.match(rf"(?:{pattern})\s+([^\s,]+)", line, re.IGNORECASE)
            if match:
                dependency = match[1].split("?")[0].rsplit("/", 1)[-1]
                self.update(operation, dependency)
                break
