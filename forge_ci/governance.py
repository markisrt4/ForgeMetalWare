"""Combine redacted credential checks with dependency and SBOM evidence."""

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

from forge_audit.secrets import scan_secrets


def run(root: Path, arguments: list[str]) -> int:
    """Keep tool logs private and refuse to overwrite existing evidence."""
    parser = argparse.ArgumentParser(prog="forge-ci governance")
    parser.add_argument("--gitleaks-config", required=True, type=Path)
    parser.add_argument("--sbom", required=True, type=Path, help="New CycloneDX output file")
    parser.add_argument("--history", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(arguments)
    secrets = scan_secrets(root, history=args.history, config=args.gitleaks_config)
    dependencies = 2
    digest = None
    with tempfile.TemporaryDirectory(prefix="forge-scan-") as directory:
        output = Path(directory) / "inventory.json"
        try:
            result = subprocess.run(
                [
                    "trivy",
                    "fs",
                    "--scanners",
                    "vuln",
                    "--format",
                    "cyclonedx",
                    "--exit-code",
                    "10",
                    "--output",
                    str(output),
                    str(root),
                ],
                cwd=directory,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=600,
                check=False,
            )
            if result.returncode in {0, 10} and output.is_file():
                content = output.read_bytes()
                document = json.loads(content)
                if isinstance(document, dict) and document.get("bomFormat") == "CycloneDX":
                    with args.sbom.open("xb") as stream:
                        stream.write(content)
                    digest = hashlib.sha256(content).hexdigest()
                    dependencies = int(
                        result.returncode == 10 or bool(document.get("vulnerabilities"))
                    )
        except (OSError, ValueError, subprocess.TimeoutExpired):
            dependencies = 2
    print(
        json.dumps(
            dict(credentials=secrets, dependencies=dependencies, sbom_sha256=digest),
            indent=None if args.json else 2,
        )
    )
    return max(secrets, dependencies)
