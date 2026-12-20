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
test -z "$(git status --porcelain --untracked-files=no)"
export SOURCE_DATE_EPOCH="$(git show -s --format=%ct HEAD)"
ruff check forge_ci forge_release forge_design forge_core forge_audit tests scripts forge_ci_engine development infrastructure webhook
ruff format --check forge_ci forge_release forge_design forge_core forge_audit tests scripts forge_ci_engine development infrastructure webhook
python -m forge_ci.python_adapter --strict forge_ci forge_release forge_design forge_core forge_audit forge_ci_engine/parallel.py forge_ci_engine/inputs.py forge_ci_engine/history.py forge_ci_engine/selection.py forge_ci_engine/check_docstrings.py forge_ci_engine/check_markdown_links.py forge_ci_engine/check_mermaid_legends.py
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
    "$work/installed/bin/forge-ci" --help
    "$work/installed/bin/forge-audit" --help
    "$work/installed/bin/forge-release" --help
    "$work/installed/bin/python" -I -c 'from importlib.resources import files; assert files("forge_ci").joinpath("preflight.cmake").is_file()'
    "$work/installed/bin/python" -I -m forge_ci.provision --help
    "$work/installed/bin/python" -I -m forge_ci.native_packages --help
    "$work/installed/bin/python" -I -c 'from importlib.resources import files; assert files("forge_ci_engine").joinpath("install_quality_doxygen.sh").is_file()'
)
python -m pip install "${wheels[0]}"
python -m forge_ci.termux_compat
python -m pytest tests
test "$(git rev-parse HEAD)" = "$revision"
test -z "$(git status --porcelain --untracked-files=no)"
cp scripts/bootstrap_quality.sh "$out/"
(
    cd "$out"
    sha256sum *.whl bootstrap_quality.sh > SHA256SUMS
    sha256sum -c SHA256SUMS
)
printf '%s\n' "$revision" > "$out/REVISION"
printf 'Validated package: %s (%s)\n' "$out" "$revision"
