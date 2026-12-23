"""Generate native documentation with Doxygen's own diagnostic engine."""

from __future__ import annotations

import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from forge_ci.doxygen import warnings
from forge_ci.environment import platform_tool
from forge_ci.native_adapter import sources
from forge_ci.native_diagnostics import run_logged
from forge_ci.policy import documentation_status, severity_options


def documentation(
    root: Path, roots: list[str], config: str, severity: dict[str, str] | None = None
) -> int:
    """Run Doxygen against tracked native sources with configurable warnings."""
    path = root / config
    if path.resolve() != path or not path.is_relative_to(root) or not path.is_file():
        raise ValueError("Doxygen configuration must be a repository-local file")
    executable = platform_tool("doxygen")
    if executable is None:
        raise ValueError("doxygen is required")
    files = sources(root, roots)
    # Doxygen accepts quoted paths; reject characters that could inject directives.
    if any(any(char in str(file) for char in ('"', "\n", "\r", "\\")) for file in files):
        raise ValueError("Unsupported Doxygen input path")
    inputs = " ".join(f'"{file}"' for file in files)
    settings = (
        path.read_text(encoding="utf-8")
        + "\n"
        + "\n".join(
            (
                f"INPUT = {inputs}",
                "EXTRACT_ALL = NO",
                "WARNINGS = YES",
                "WARN_IF_UNDOCUMENTED = YES",
                "WARN_IF_DOC_ERROR = YES",
                "WARN_NO_PARAMDOC = YES",
                "WARN_AS_ERROR = YES" if severity is None else "WARN_AS_ERROR = NO",
            )
        )
        + "\n"
    )
    with tempfile.TemporaryDirectory(prefix="forge-doxygen-") as directory:
        log = Path(directory) / "warnings.log"
        status = run_logged(
            subprocess.run,
            [executable, "-"],
            input=settings + f'WARN_LOGFILE = "{log}"\n',
            text=True,
            cwd=root,
            check=False,
        ).returncode
        findings = warnings(log)
        if status:
            return 1
        # Inventory compounds Doxygen omits when EXTRACT_ALL is disabled.
        inventory = (
            settings
            + "\n".join(
                (
                    f'OUTPUT_DIRECTORY = "{directory}"',
                    "XML_OUTPUT = xml",
                    "GENERATE_XML = YES",
                    "GENERATE_HTML = NO",
                    "GENERATE_LATEX = NO",
                    "GENERATE_MAN = NO",
                    "GENERATE_RTF = NO",
                    "GENERATE_DOCBOOK = NO",
                    "EXTRACT_ALL = YES",
                    "HAVE_DOT = NO",
                    "WARN_AS_ERROR = NO",
                )
            )
            + "\n"
        )
        status = run_logged(
            subprocess.run,
            [executable, "-"],
            input=inventory,
            text=True,
            cwd=root,
            check=False,
        ).returncode
        if status:
            return 1
        xml_root = Path(directory) / "xml"
        index = ET.parse(xml_root / "index.xml")
        missing = []
        for compound in index.findall("compound"):
            if compound.get("kind") not in {"class", "struct", "union", "interface"}:
                continue
            ref = compound.attrib["refid"]
            definition = ET.parse(xml_root / f"{ref}.xml").find("compounddef")
            if definition is None:
                raise ValueError(f"Missing Doxygen compound definition: {ref}")
            if not any(
                "".join(description.itertext()).strip()
                for tag in ("briefdescription", "detaileddescription")
                for description in definition.findall(tag)
            ):
                missing.append(compound.findtext("name", ref))
        for name in missing:
            print(f"Undocumented native compound: {name}")
        if severity is None:
            return int(bool(missing))
        return documentation_status(findings + missing, severity_options(severity))
