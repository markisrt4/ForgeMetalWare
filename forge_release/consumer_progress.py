"""Reconcile release enrollment with advisory workflow observations."""

import re
import tempfile
from contextlib import suppress
from pathlib import Path

from forge_core.ecosystem import Record
from forge_core.lifecycle import hosted_seconds
from forge_core.redaction import sanitize
from forge_release.certification import select_run
from forge_release.provider import Provider
from forge_release.registry import _repositories, release_targets, valid_repository


class ConsumerProgress:
    """Keep coverage independent from qualification and publication decisions."""

    def __init__(self, repository: str) -> None:
        self.repository = repository
        self.reset()

    def reset(self) -> None:
        """Discard observations when the release correlation changes."""
        self.targets: dict[str, str] = {}
        self.excluded: dict[str, str] = {}
        self.consumers: dict[str, Record] = {}
        self.attempts: dict[str, dict[int, int]] = {}
        self.anchor: int | None = None
        self.loaded = False
        self.audited = False
        self.stale = False
        self.complete = False

    def load(self, provider: Provider, revision: str) -> None:
        """Use the same validated enrollment as validate_release_consumers.sh."""
        read = getattr(provider, "registry_content", None)
        if not callable(read):
            return
        owner = self.repository.partition("/")[0]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "repositories.toml"
            if not self.loaded:
                path.write_bytes(read(revision))
                targets = release_targets(path, owner)
                self.targets = {name: branch for name, branch, _ in targets}
                self.excluded = {
                    name: "no release enrollment"
                    for name in _repositories(path)
                    if name not in self.targets
                }
                self.loaded = True
            if not self.audited:
                path.write_bytes(read(revision, audit=True))
                for name in _repositories(path):
                    if name not in self.targets:
                        self.excluded.setdefault(name, "inventory only, missing registry entry")
                self.audited = True

    def observe_consumers(
        self,
        provider: Provider,
        original_run: int,
        *,
        complete: bool = False,
        revision: str = "",
        anchor: Record | None = None,
    ) -> None:
        """Preserve last observations across supplemental read failures."""
        if self.anchor is not None and self.anchor != original_run:
            self.reset()
        if self.anchor is None:
            self.anchor = original_run
        self.complete = complete
        try:
            if not revision:
                anchor = anchor or provider.run(original_run)
                revision = anchor.get("head_sha", "")
            if not self.audited and revision:
                with suppress(Exception):
                    self.load(provider, revision)
            if anchor is None:
                anchor = provider.run(original_run)
            rows = provider.history("ruff-quality.yml", anchor["created_at"])
            matches: dict[str, list[Record]] = {}
            self.stale = False
            for row in rows:
                try:
                    self.match(row, matches)
                except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                    self.stale = True
            for name, runs in matches.items():
                latest = max(runs, key=lambda item: item["id"])
                same = [r for r in runs if r["display_title"] == latest["display_title"]]
                previous = self.consumers.get(name)
                if previous is None or latest["id"] >= previous["id"]:
                    self.consumers[name] = select_run(same) or latest
        except Exception:
            self.stale = True

    def match(self, row: Record, matches: dict[str, list[Record]]) -> None:
        """Require exact correlation and ignore unrelated workflow dispatches."""
        parts = str(row.get("display_title", "")).split(" / ")
        if len(parts) != 5 or parts[0] != "Forge CI":
            return
        _, name, branch, sha, request = parts
        if (
            request != f"release-{self.anchor}-{name}-{sha}"
            or not valid_repository(f"owner/{name}")
            or not re.fullmatch("[a-f0-9]{40}", sha)
            or not branch
            or branch != self.targets.get(name, branch)
            or row.get("event") != "workflow_dispatch"
            or row.get("head_branch") != "main"
            or row.get("repository", {}).get("full_name") != self.repository
            or row.get("head_repository", {}).get("full_name") != self.repository
        ):
            return
        number = int(row["id"])
        attempts = self.attempts.setdefault(name, {})
        attempts[number] = max(attempts.get(number, 1), int(row.get("run_attempt") or 1))
        matches.setdefault(name, []).append(
            dict(row, id=number, status=str(row.get("status")), conclusion=row.get("conclusion"))
        )

    def coverage(self) -> Record:
        """Count only terminal evidence for enrolled repositories."""
        rows: dict[str, Record] = {}
        done = 0
        targets = self.targets.copy()
        excluded = self.excluded.copy()
        consumers = self.consumers.copy()
        for name in sorted(targets.keys() | excluded.keys() | consumers.keys()):
            run = consumers.get(name)
            reason = ""
            if name in excluded or (self.loaded and name not in targets):
                state = "excluded"
                reason = excluded.get(name, "missing enrollment")
            elif run is None:
                state = "unavailable" if self.complete or self.stale else "planned"
                reason = "history unavailable" if self.stale else "no matching run observed"
            elif run.get("status") == "completed":
                conclusion = run.get("conclusion")
                state = {"success": "passed", "skipped": "skipped"}.get(
                    str(conclusion), "failed" if conclusion else "unavailable"
                )
                if state != "passed":
                    reason = sanitize(str(conclusion or "missing conclusion"))[:80]
                done += int(name in targets and state != "unavailable")
            elif run.get("status") == "in_progress":
                state = "running"
            elif str(run.get("status")) in {"queued", "requested", "pending", "waiting"}:
                state = "queued"
            else:
                state, reason = "unavailable", "unknown workflow state"
            rows[name] = {
                "state": state,
                "reason": reason,
                "seconds": hosted_seconds(run) if run else None,
                "retries": sum(self.attempts[name].copy().values()) - 1 if run else None,
                "id": run["id"] if run else None,
            }
        return {
            "completed": done,
            "total": len(targets) if self.loaded else None,
            "repositories": rows,
            "history_available": not self.stale,
            "audit_available": self.audited,
        }


def coverage_lines(summary: Record) -> list[str]:
    """Format the same coverage for narrow live and permanent plain output."""
    total = summary["total"]
    count = f"{summary['completed']}/{total} complete" if total is not None else "scope unavailable"
    lines = [f"Certification · {count}"]
    if not summary["history_available"]:
        lines.append("History unavailable · last known observations")
    if not summary["audit_available"]:
        lines.append("Registry audit unavailable")
    entries = summary["repositories"].items()
    for name, row in sorted(entries, key=lambda item: item[1]["state"] == "excluded"):
        detail = row["reason"]
        if row["id"] is not None:
            detail += f" #{row['id']} · retries {row['retries']}"
        if row["seconds"] is not None:
            detail += f" · {row['seconds']:.1f}s"
        lines.append(" ".join(sanitize(f"{row['state']} {name} {detail}").split()))
    return lines
