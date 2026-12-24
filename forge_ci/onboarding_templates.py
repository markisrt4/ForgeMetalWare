"""Generate reviewable Python consumer provisioning files."""

import json
import re

from forge_ci.agent_policy import managed_policy
from forge_ci.policy import DEFAULT_MODULE_LIMIT, MANDATORY_STAGES, POLICY_VERSION
from forge_ci.registry import valid_repository


def consumer_files(
    module_root: str,
    docs: str,
    distribution: str = "",
    version: str = "",
    *,
    shared: bool = False,
    manifest: str = "",
    language: str = "python",
    quality_extras: list[str] | None = None,
    native_root: str | None = None,
    cmake_directory: str = ".",
) -> dict[str, str]:
    """Render configuration and a checksum-verifying pinned installer."""
    if shared and (distribution or version or manifest):
        raise ValueError("Cannot combine shared and locked provisioning")
    if not shared and (
        not valid_repository(distribution) or not re.fullmatch(r"\d+\.\d+\.\d+", version)
    ):
        raise ValueError("Invalid distribution repository or release version")
    if (
        not (shared and module_root == ".")
        and not re.fullmatch(
            r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*",
            module_root,
        )
        or docs not in {"interfaces", "docstrings"}
    ):
        raise ValueError("Invalid consumer static policy")
    root = json.dumps(module_root)
    doc_root = f"doxygen_root = {root}\n" if docs == "docstrings" else ""
    doc_requirements = "doxygen_docstrings = true\ninterface_contracts = true\n"
    config = (
        f'schema_version = 1\npolicy_version = {POLICY_VERSION}\nlanguage = "python"\n'
        'profile = "library"\n'
        f"{doc_root}\n[documentation]\n{doc_requirements}"
        "markdown_links = true\nmermaid_legends = true\n"
        'mermaid_legend_class = "forge-diagram-legend"\n'
        f"\n[quality]\nmodule_root = {root}\nmax_module_lines = {DEFAULT_MODULE_LIMIT}\n"
        f"stages = {json.dumps(MANDATORY_STAGES)}\n"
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
    if manifest and not re.fullmatch("[0-9a-f]{64}", manifest):
        raise ValueError("Invalid release manifest digest")
    shell = '#!/usr/bin/env bash\nset -euo pipefail\ncd "$(dirname "${BASH_SOURCE[0]}")/.."\n'
    extras = ["dev", "quality"] if quality_extras is None else quality_extras
    if any(name not in {"dev", "quality"} for name in extras):
        raise ValueError("Unsupported automatic quality extra")
    config += "\n[consumer]\nextras = " + json.dumps(extras) + "\n"
    launcher = (
        'exec forge-ci "$@"\n'
        if shared
        else (
            'unset PYTHONHOME PYTHONPATH\nexport PATH="$PWD/.venv-quality/bin:$PATH"\n'
            'exec .venv-quality/bin/forge-ci "$@"\n'
        )
    )
    setup = (
        'exec forge init --provision "$@"\n'
        if shared
        else ('bash scripts/install_forge_ci.sh\nexec ci/forge consumer-setup "$@"\n')
    )
    files = {
        "forge-ci.toml": config,
        "ci/forge": shell + launcher,
        "ci/dev_check.sh": shell + 'exec ci/forge validate "$@"\n',
        "ci/open_pr.sh": shell + 'exec ci/forge open-pr "$@"\n',
        "ci/setup_quality_env.sh": shell + setup,
    }
    if language != "python":
        files["Doxyfile"] = (
            "PROJECT_NAME = Consumer\n"
            "GENERATE_HTML = NO\n"
            "GENERATE_LATEX = NO\n"
            "GENERATE_XML = NO\n"
            "QUIET = YES\n"
        )
    files["AGENTS.md"] = managed_policy()
    if shared:
        files["forge.toml"] = '[platform]\nminimum = "0.12.2"\nchannel = "stable"\n'
        return files
    installer = (
        shell
        + r"""pin=$(python -I - <<'PYTHON'
import re, tomllib
with open("ci/forge.lock", "rb") as stream:
    pin = tomllib.load(stream)
for key, pattern in (("version", r"\d+\.\d+\.\d+"),
                     ("repository", r"[A-Za-z0-9-]+/[A-Za-z0-9_][A-Za-z0-9_.-]*"),
                     ("manifest", "[0-9a-f]{64}")):
    if not re.fullmatch(pattern, pin[key]):
        raise SystemExit("Invalid ci/forge.lock " + key)
print(pin["version"], pin["repository"], pin["manifest"])
PYTHON
)
read -r version FORGE_CI_DIST_REPOSITORY FORGE_CI_MANIFEST_SHA256 <<< "$pin"
export FORGE_CI_DIST_REPOSITORY FORGE_CI_MANIFEST_SHA256
base="https://github.com/$FORGE_CI_DIST_REPOSITORY/releases/download/v$version"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
for file in bootstrap_quality.sh SHA256SUMS; do
    if [[ -n "${FORGE_CI_OFFLINE:-}" ]]; then
        cp -- "$FORGE_CI_OFFLINE/$file" "$work/$file"
        continue
    fi
    curl -q -fsSL --proto '=https' --proto-redir '=https' "$base/$file" -o "$work/$file"
done
(
    cd "$work"
    echo "$FORGE_CI_MANIFEST_SHA256  SHA256SUMS" | sha256sum -c -
    grep -E '^[0-9a-f]{64}  bootstrap_quality[.]sh$' SHA256SUMS | sha256sum -c -
)
bash "$work/bootstrap_quality.sh" "$version" "$PWD"
"""
    )
    workflow = """name: Forge CI quality
on:
  workflow_dispatch:
  pull_request:
    types: [opened, reopened, ready_for_review, synchronize]
permissions:
  contents: read
jobs:
  quality:
    if: github.event_name != 'pull_request' || !github.event.pull_request.draft
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@v6
        with:
          persist-credentials: false
          ref: ${{ github.event.pull_request.head.sha || github.sha }}
      - uses: actions/setup-python@v7
        with:
          python-version: '3.12'
      - name: Provision quality environment
        env:
          FORGE_CI_REGISTER_COMMANDS: '0'
        run: bash ci/setup_quality_env.sh
      - name: Shared quality gate
        run: bash ci/forge quality --check --plain
"""
    if language != "python":
        workflow = workflow.replace(
            "      - name: Provision quality environment",
            "      - name: Install native tools\n"
            "        run: sudo apt-get update && sudo apt-get install -y "
            "clang-18 clang-format-18 clang-tidy-18 libclang-rt-18-dev "
            "gcc g++ cmake make doxygen ccache\n"
            "      - name: Provision quality environment",
        )
    files.update(
        {
            "ci/forge.lock": (
                f'version = "{version}"\nrepository = "{distribution}"\nmanifest = "{manifest}"\n'
            ),
            "forge-ci-exceptions.toml": "# Reviewed module exceptions\n",
            "scripts/install_forge_ci.sh": installer,
            ".github/workflows/forge-quality.yml": workflow,
        }
    )
    return files
