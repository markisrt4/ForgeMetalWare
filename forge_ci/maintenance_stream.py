"""Stream maintenance subprocess diagnostics without owning the transaction."""

import subprocess
import sys
import tempfile
from pathlib import Path

from forge_core.live_report import LiveReport


def stream_command(root: Path, env: dict[str, str], report: LiveReport, command: list[str]) -> int:
    """Follow setup and qualification on the same terminal."""
    from forge_ci.native_diagnostics import run_followed

    env = {**env, "FORGE_STAGE_STREAM": "1", "FORGE_CLIPBOARD_MODE": "off"}
    with tempfile.NamedTemporaryFile(prefix="forge-stage-", suffix=".log", delete=False) as log:
        result = run_followed(
            log,
            report,
            subprocess.run,
            command,
            cwd=root,
            env=env,
            check=False,
        )
        from forge_ci.clipboard import copy, sanitize_report
        from forge_ci.clipboard_session import submit
        from forge_core.clipboard import report_header
        from forge_core.clipboard_progress import qualification_report
        from forge_core.diagnostics import compact_commands, fit_report

        report.diagnostic_log = log.name
        log.seek(0)
        header = report_header(root, f"Command exit: {result.returncode}", log.name)
        diagnostic = compact_commands(sanitize_report(header + qualification_report(log.read())))
        if result.returncode:
            report.maintenance(f"Diagnostic log: {log.name}")
        submit(diagnostic, copy)
        if result.returncode and report.live is not None:
            print(fit_report(diagnostic, 4096).decode(errors="replace"), file=sys.stderr)
        return result.returncode
