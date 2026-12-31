"""Generate reviewable Python consumer provisioning files."""

import re

from forge_ci.agent_policy import managed_policy
from forge_ci.consumer_policy import defaults, render_policy
from forge_ci.registry import valid_repository
from forge_release.registry import validate_roots


def render_lock(distribution: str, version: str, manifest: str) -> str:
    """Serialize the three trusted release pins in canonical order."""
    return f'version = "{version}"\nrepository = "{distribution}"\nmanifest = "{manifest}"\n'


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
    module_roots: list[str] | None = None,
    native_roots: list[str] | None = None,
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
        not ((shared or language in ("c", "cpp")) and module_root == ".")
        and not re.fullmatch(
            r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*",
            module_root,
        )
        or docs not in {"interfaces", "docstrings"}
    ):
        raise ValueError("Invalid consumer static policy")
    if language not in {"python", "c", "cpp", "mixed"}:
        raise ValueError("Unsupported consumer language")
    if native_roots:
        native_root = validate_roots(native_roots, allow_dot=True)[0]
    if language != "python" and (
        not native_root
        or not all(
            re.fullmatch(
                r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*",
                path,
            )
            or path == "."
            for path in (native_root, cmake_directory)
        )
    ):
        raise ValueError("Explicit native source and CMake directories required")
    if manifest and not re.fullmatch("[0-9a-f]{64}", manifest):
        raise ValueError("Invalid release manifest digest")
    shell = '#!/usr/bin/env bash\nset -euo pipefail\ncd "$(dirname "${BASH_SOURCE[0]}")/.."\n'
    defaults_extras = ["dev", "quality"] if language in {"python", "mixed"} else []
    extras = defaults_extras if quality_extras is None else quality_extras
    if any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name) for name in extras):
        raise ValueError("Unsupported automatic quality extra")
    settings = defaults(
        language,
        "library",
        validate_roots(module_roots) if module_roots else [module_root],
        native_roots or [native_root or "."],
        cmake_directory,
        extras,
    )
    if len(module_roots or []) <= 1 and docs == "docstrings" and language in {"python", "mixed"}:
        settings["doxygen_root"] = module_root
    config = render_policy(settings)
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
        else (
            'if [[ $# == 1 && ( "$1" == -h || "$1" == --help ) ]]; then\n'
            '    echo "Usage: bash ci/setup_quality_env.sh"\n    exit 0\nfi\n'
            'if (( $# )); then echo "Unexpected setup arguments" >&2; exit 2; fi\n'
            "exec bash scripts/install_forge_ci.sh --consumer\n"
        )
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
        + r"""if (( $# )) && [[ $# != 1 || ( "$1" != --consumer && "$1" != --host-only ) ]]; then
    echo "Expected --consumer, --host-only or no arguments" >&2
    exit 2
fi
pin=$(python -I - <<'PYTHON'
import re, tomllib
with open("ci/forge.lock", "rb") as stream:
    pin = tomllib.load(stream)
for key, pattern in (("version", r"\d+\.\d+\.\d+"),
                     ("repository", r"[A-Za-z0-9-]+/[A-Za-z0-9_][A-Za-z0-9_.-]*"),
                     ("manifest", "[0-9a-f]{64}")):
    if not re.fullmatch(pattern, pin[key]):
        raise SystemExit("Invalid ci/forge.lock " + key)
modern = int(tuple(map(int, pin["version"].split("."))) >= (0, 12, 11))
print(pin["version"], pin["repository"], pin["manifest"], modern)
PYTHON
)
read -r version FORGE_CI_DIST_REPOSITORY FORGE_CI_MANIFEST_SHA256 modern <<< "$pin"
export FORGE_CI_DIST_REPOSITORY FORGE_CI_MANIFEST_SHA256
base="https://github.com/$FORGE_CI_DIST_REPOSITORY/releases/download/v$version"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
for file in bootstrap_quality.sh SHA256SUMS; do
    if [[ -n "${FORGE_CI_OFFLINE:-}" ]]; then
        [[ -d "$FORGE_CI_OFFLINE" && ! -L "$FORGE_CI_OFFLINE" ]]
        [[ -f "$FORGE_CI_OFFLINE/$file" && ! -L "$FORGE_CI_OFFLINE/$file" ]]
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
if [[ "$modern" == 0 && "${1:-}" == --consumer && $# == 1 ]]; then
    bash "$work/bootstrap_quality.sh" "$version" "$PWD"
    ci/forge consumer-setup
else
    bash "$work/bootstrap_quality.sh" "$version" "$PWD" "$@"
fi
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
            "ci/forge.lock": render_lock(distribution, version, manifest),
            "forge-ci-exceptions.toml": "# Reviewed module exceptions\n",
            "scripts/install_forge_ci.sh": installer,
            ".github/workflows/forge-quality.yml": workflow,
        }
    )
    return files
