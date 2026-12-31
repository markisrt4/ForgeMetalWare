#!/usr/bin/env bash
# Validate and package a trusted Forge CI checkout without GitHub Actions.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
out=${1:?Specify a new absolute artifact directory}
[[ "$out" = /* ]]
mkdir "$out"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
revision=$(git rev-parse HEAD)
test -z "$(git status --porcelain --untracked-files=all)"
export SOURCE_DATE_EPOCH="$(git show -s --format=%ct HEAD)"
# Independent hosted packaging must qualify the actual runner from scratch.
options=()
case "${CI:-}:${GITHUB_ACTIONS:-}" in
    true:*|1:*|*:true|*:1) options+=(--no-cache-results) ;;
esac
forge-ci validate --profile release "${options[@]}"
test "$(git rev-parse HEAD)" = "$revision"
test -z "$(git status --porcelain --untracked-files=all)"
for script in scripts/*.sh forge_ci_engine/*.sh development/*.sh infrastructure/*.sh; do
    bash -n "$script"
done
python -m build --wheel --outdir "$out"
wheels=("$out"/forge_ci-*.whl)
test "${#wheels[@]}" -eq 1
test -f "${wheels[0]}"
python -m venv "$work/installed"
"$work/installed/bin/python" -m pip install "${wheels[0]}"
(
    cd "$work"
    "$work/installed/bin/python" -I -c 'import forge_ci, forge_ci_engine.check_docstrings'
    "$work/installed/bin/forge" --help
    "$work/installed/bin/forge-ci" --help
    mkdir consumer
    "$work/installed/bin/forge-ci" --repo "$work/consumer" consumer sync --shared
    "$work/installed/bin/forge-ci" --repo "$work/consumer" consumer audit --shared --json
    "$work/installed/bin/forge-audit" --help
    "$work/installed/bin/forge-release" --help
    "$work/installed/bin/python" -I -c 'from importlib.resources import files; assert files("forge_ci").joinpath("preflight.cmake").is_file()'
    "$work/installed/bin/python" -I -m forge_ci.provision --help
    "$work/installed/bin/python" -I -m forge_ci.native_packages --help
    "$work/installed/bin/python" -I -c 'from importlib.resources import files; assert files("forge_ci_engine").joinpath("install_quality_doxygen.sh").is_file()'
)
"$work/installed/bin/python" -I -m forge_ci.termux_compat
test "$(git rev-parse HEAD)" = "$revision"
test -z "$(git status --porcelain --untracked-files=no)"
cp scripts/bootstrap_quality.sh "$out/"
python -m forge_release.artifact_metadata "$out" "$revision"
(
    cd "$out"
    sha256sum -c SHA256SUMS
)
printf '%s\n' "$revision" > "$out/REVISION"
python -c 'import sys, tomllib; from pathlib import Path; from forge_release.cli import verify_candidate; verify_candidate(Path(sys.argv[1]), tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"], sys.argv[2])' "$out" "$revision"
printf 'Validated package: %s (%s)\n' "$out" "$revision"
