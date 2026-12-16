#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
set -euo pipefail

if [[ $# -ne 2 || ! "$1" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Usage: bash bootstrap_quality.sh VERSION REPOSITORY_DIRECTORY" >&2
    exit 2
fi
version="$1"
cd "$2"
test -f forge-ci.toml
test -f pyproject.toml
unset PYTHONPATH PYTHONHOME
export PYTHONNOUSERSITE=1

artifact_dir="$(mktemp -d)"
trap 'rm -rf "$artifact_dir"' EXIT
: "${FORGE_CI_DIST_REPOSITORY:?Set the distribution owner/repository}"
[[ "$FORGE_CI_DIST_REPOSITORY" =~ ^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$ ]]
base="https://github.com/$FORGE_CI_DIST_REPOSITORY/releases/download/v$version"
for asset in "forge_ci-$version-py3-none-any.whl" SHA256SUMS; do
    curl --fail --silent --show-error --location \
        "$base/$asset" --output "$artifact_dir/$asset"
done
(
    cd "$artifact_dir"
    grep -E "^[0-9a-f]{64}  forge_ci-${version//./[.]}-.*[.]whl$" SHA256SUMS | sha256sum -c -
)
shopt -s nullglob
wheels=("$artifact_dir"/forge_ci-"$version"-*.whl)
test "${#wheels[@]}" -eq 1

if [[ -L .venv-quality ]]; then
    echo "Quality environment must not be a symlink" >&2
    exit 1
fi
if [[ ! -e .venv-quality ]]; then
    python -m venv .venv-quality
fi
test -f .venv-quality/pyvenv.cfg
test -x .venv-quality/bin/python
# Termux owns pip through its system package manager.
if ! .venv-quality/bin/python -c 'import os, sys; sys.exit(not (sys.platform == "android" or "TERMUX_VERSION" in os.environ))'; then
    .venv-quality/bin/python -m pip install --upgrade pip
fi
export PIP_DISABLE_PIP_VERSION_CHECK=1
.venv-quality/bin/python -m pip install --no-deps --force-reinstall "${wheels[0]}"
.venv-quality/bin/python -I -c \
    'from importlib.metadata import version; import sys; sys.exit(version("forge-ci") != sys.argv[1])' \
    "$version"
export PATH="$PWD/.venv-quality/bin:$PATH"
.venv-quality/bin/python -I -c 'from forge_ci.cli import main; raise SystemExit(main())' setup-tools

# A historical wheel may predate the user-local registration module.
if [[ "${FORGE_CI_REGISTER_COMMANDS:-1}" != 0 ]] &&
    .venv-quality/bin/python -I -c 'from importlib.util import find_spec; import sys; sys.exit(find_spec("forge_ci.register_commands") is None)'; then
    host_runtime="$HOME/.local/share/forge-ci/runtime"
    if [[ -L "$host_runtime" ]]; then
        echo "Forge CI host runtime must not be a symlink" >&2
        exit 1
    fi
    if [[ ! -e "$host_runtime" ]]; then
        python -m venv "$host_runtime"
    fi
    test -f "$host_runtime/pyvenv.cfg"
    test -x "$host_runtime/bin/python"
    # Consumer pins must not downgrade an already newer host runtime.
    if "$host_runtime/bin/python" -I -c '
from importlib.metadata import version
from packaging.version import Version
import sys
sys.exit(Version(version("forge-ci")) > Version(sys.argv[1]))
' "$version" 2>/dev/null; then
        echo "Keeping newer Forge CI host runtime"
    else
        # Reinstall even at the same version: corrected development artifacts may differ.
        "$host_runtime/bin/python" -m pip install --force-reinstall "${wheels[0]}"
        "$host_runtime/bin/python" -I -c \
            'from importlib.metadata import version; import sys; sys.exit(version("forge-ci") != sys.argv[1])' \
            "$version"
    fi
    "$host_runtime/bin/python" -m pip check
    "$host_runtime/bin/python" -I -m forge_ci.register_commands
fi
