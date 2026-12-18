"""Generate reviewable Python consumer provisioning files."""

import json
import re

from forge_ci.registry import valid_repository


def consumer_files(
    module_root: str,
    docs: str,
    distribution: str,
    version: str,
    *,
    language: str = "python",
    quality_extras: list[str] | None = None,
    native_root: str | None = None,
    cmake_directory: str = ".",
) -> dict[str, str]:
    """Render configuration and a checksum-verifying pinned installer."""
    if not valid_repository(distribution) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Invalid distribution repository or release version")
    if not re.fullmatch(
        r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*",
        module_root,
    ) or docs not in {"interfaces", "docstrings"}:
        raise ValueError("Invalid consumer static policy")
    root = json.dumps(module_root)
    doc_root = f"doxygen_root = {root}\n" if docs == "docstrings" else ""
    doc_requirements = "doxygen_docstrings = true\ninterface_contracts = true\n"
    config = (
        'schema_version = 1\npolicy_version = 1\nlanguage = "python"\n'
        'profile = "library"\n'
        f"{doc_root}\n[documentation]\n{doc_requirements}"
        "markdown_links = true\nmermaid_legends = true\n"
        'mermaid_legend_class = "forge-diagram-legend"\n'
        f"\n[quality]\nmodule_root = {root}\nmax_module_lines = 500\n"
        'stages = ["check", "types", "docs", "size", "test", "build"]\n'
        "\n[diagnostics]\npersist_logs = true\nclipboard_on_failure = true\n"
    )
    if language not in {"python", "c", "cpp", "mixed"}:
        raise ValueError("Unsupported consumer language")
    if language != "python":
        if not native_root or not all(
            re.fullmatch(
                r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*",
                path,
            )
            or path == "."
            for path in (native_root, cmake_directory)
        ):
            raise ValueError("Explicit native source and CMake directories required")
        native = (
            f"\n[native]\nsource_roots = [{json.dumps(native_root)}]\n"
            f"\n[native.build]\nsource_directory = {json.dumps(cmake_directory)}\n"
            '\n[native.documentation]\nconfig = "Doxyfile"\n'
        )
        if language == "mixed":
            config = config.replace('language = "python"', 'language = "mixed"')
        else:
            config = f'schema_version = 1\nlanguage = "{language}"\n'
        config += native
    installer = (
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'cd "$(dirname "${BASH_SOURCE[0]}")/.."\n'
        f"version={version}\n"
        'artifact_dir="$(mktemp -d)"\n'
        "trap 'rm -rf \"$artifact_dir\"' EXIT\n"
        f'export FORGE_CI_DIST_REPOSITORY="${{FORGE_CI_DIST_REPOSITORY:-{distribution}}}"\n'
        'base="https://github.com/$FORGE_CI_DIST_REPOSITORY/releases/download/v$version"\n'
        "for asset in bootstrap_quality.sh SHA256SUMS; do\n"
        '    curl --fail --silent --show-error --location "$base/$asset" '
        '--output "$artifact_dir/$asset"\n'
        "done\n"
        "(cd \"$artifact_dir\"; grep -E '^[0-9a-f]{64}  bootstrap_quality[.]sh$' "
        "SHA256SUMS | sha256sum -c -)\n"
        'bash "$artifact_dir/bootstrap_quality.sh" "$version" "$PWD"\n'
    )
    workflow = """name: Forge CI quality
on:
  workflow_dispatch:
  pull_request:
permissions:
  contents: read
jobs:
  quality:
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@v6
        with:
          persist-credentials: false
      - uses: actions/setup-python@v7
        with:
          python-version: '3.12'
      - name: Install pinned Forge CI
        run: bash scripts/install_forge_ci.sh
      - name: Provision dependencies
        run: |
          source .venv-quality/bin/activate
          forge-ci setup --extra dev --extra quality
      - name: Shared quality gate
        run: |
          source .venv-quality/bin/activate
          forge-ci quality
"""
    extras = ["dev", "quality"] if quality_extras is None else quality_extras
    if any(name not in {"dev", "quality"} for name in extras):
        raise ValueError("Unsupported automatic quality extra")
    workflow = workflow.replace(
        "forge-ci setup --extra dev --extra quality",
        "forge-ci setup" + "".join(f" --extra {name}" for name in extras),
    )
    if language != "python":
        workflow = workflow.replace(
            "    runs-on: ubuntu-latest", "    runs-on: ubuntu-24.04"
        ).replace(
            "      - name: Install pinned Forge CI",
            "      - name: Install native tools\n"
            "        run: sudo apt-get update && sudo apt-get install -y "
            "clang-18 clang-format-18 clang-tidy-18 libclang-rt-18-dev "
            "gcc g++ cmake make doxygen\n"
            "      - name: Install pinned Forge CI",
        )
        if language != "mixed":
            start = workflow.index("      - name: Provision dependencies")
            end = workflow.index("      - name: Shared quality gate")
            workflow = workflow[:start] + workflow[end:]
    files = {
        "forge-ci.toml": config,
        "scripts/install_forge_ci.sh": installer,
        ".github/workflows/forge-quality.yml": workflow,
    }
    if language != "python":
        files["Doxyfile"] = (
            "PROJECT_NAME = Consumer\n"
            "GENERATE_HTML = NO\n"
            "GENERATE_LATEX = NO\n"
            "GENERATE_XML = NO\n"
            "QUIET = YES\n"
        )
    return files
