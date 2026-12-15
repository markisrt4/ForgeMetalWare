"""Serialize redacted audit findings for automated consumers."""

import json
from dataclasses import asdict, dataclass
from urllib.parse import quote


@dataclass(frozen=True)
class Record:
    """A finding with a sanitized source reference."""

    line: int
    detector: str
    severity: str
    file: str
    blob: str | None = None


def render_report(
    records: list[Record],
    skipped: int,
    secret_status: int | None,
    format_name: str,
    *,
    omissions: dict[str, int] | None = None,
) -> str:
    """Serialize findings without matched source values."""
    summary: dict[str, object] = {
        "findings": len(records),
        "skipped": skipped,
        "gitleaks_status": secret_status,
    }
    if omissions:
        summary["omissions"] = omissions
    if format_name == "json":
        return json.dumps({"summary": summary, "results": [asdict(r) for r in records]})
    if format_name == "sarif":
        results = [
            {
                "ruleId": record.detector,
                "level": "error"
                if record.severity in ("high", "critical")
                else "warning",
                "message": {"text": "Privacy candidate: " + record.detector},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {
                                "uri": quote(record.file, errors="replace")
                            },
                            "region": {"startLine": record.line},
                        }
                    }
                ],
                "properties": {"severity": record.severity, "blob": record.blob},
            }
            for record in records
        ]
        return json.dumps(
            {
                "version": "2.1.0",
                "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
                "runs": [
                    {
                        "tool": {"driver": {"name": "forge-audit"}},
                        "results": results,
                        "properties": summary,
                    }
                ],
            }
        )
    return "\n".join(
        [json.dumps(asdict(record)) for record in records] + [json.dumps(summary)]
    )


def render_registry(reports: list[tuple[str, int, str]], format_name: str) -> str:
    """Combine repository reports into one format-valid document."""
    if format_name == "sarif":
        runs = []
        for name, status, report in reports:
            for run in json.loads(report)["runs"]:
                run["properties"].update(repository=name, status=status)
                runs.append(run)
        return json.dumps(
            {
                "version": "2.1.0",
                "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
                "runs": runs,
            }
        )
    if format_name == "json":
        return json.dumps(
            {
                "status": max((status for _, status, _ in reports), default=2),
                "repositories": [
                    {"repository": name, "status": status, **json.loads(report)}
                    for name, status, report in reports
                ],
            }
        )
    return "\n".join(
        json.dumps({"repository": name, "status": status, **json.loads(line)})
        for name, status, report in reports
        for line in report.splitlines()
    )
