#!/usr/bin/env bash
set -euo pipefail
source_dir=$1
expected=${2:-}
repository=${3:-${TARGET_REPO:-}}
engine_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
[[ -z "$expected" || "$expected" =~ ^[0-9a-f]{64}$ ]]
quality_python=${FORGE_CI_PYTHON:-python3}
ruff=$("$quality_python" -I -B - "$engine_dir/../forge_ci/environment.py" <<'PYTHON'
from runpy import run_path
import sys

print(run_path(sys.argv[1])["ruff_executable"]())
PYTHON
)
registry=$(realpath "${FORGE_CI_REGISTRY:-$engine_dir/../repositories.toml}")
cd "$source_dir"
actual_version=$("$ruff" --version)
expected_version=$("$quality_python" -I -B "$engine_dir/quality_policy.py" version ruff)
if [[ "$actual_version" != "ruff $expected_version" ]]; then
    printf 'Expected Ruff %s at %s, got %s. Run forge-ci sync-tools.\n' "$expected_version" "$ruff" "$actual_version" >&2
    exit 1
fi
if [[ -n "$repository" ]]; then
    profile=$("$quality_python" -I "$engine_dir/../forge_ci/registry.py" "$registry" --static "$repository")
    while IFS=$'\t' read -r docs_root docs _; do
        [[ "$docs" == docstrings ]] || continue
        test -d "$docs_root"
        test -z "$(find "$docs_root" -type l -print -quit)"
        test "$(realpath "$docs_root")" = "$PWD/$docs_root"
        "$quality_python" -I -B "$engine_dir/../forge_ci_engine/check_docstrings.py" --root "$docs_root" --fix
    done <<< "$profile"
fi
lint_status=0
"$ruff" check --extend-select E4,E7,E9,F,B,I --line-length 100 --fix --no-fix-only --no-unsafe-fixes . || lint_status=$?
if [[ "$lint_status" == 1 ]]; then
  echo "WARN: Ruff advisory violations remain"
elif [[ "$lint_status" != 0 ]]; then
  exit "$lint_status"
fi
"$ruff" check --isolated --no-fix --select E9,F821,F822,F823 .
"$ruff" format --line-length 100 .
actual=$(git diff --binary --no-ext-diff --no-textconv | sha256sum | cut -d ' ' -f1)
if [[ -n "$expected" ]]; then
    test "$actual" = "$expected"
fi
lint_status=0
"$ruff" check --extend-select E4,E7,E9,F,B,I --line-length 100 --no-fix --no-fix-only . || lint_status=$?
if [[ "$lint_status" == 1 ]]; then
  echo "WARN: Ruff advisory violations remain"
elif [[ "$lint_status" != 0 ]]; then
  exit "$lint_status"
fi
"$ruff" check --isolated --no-fix --select E9,F821,F822,F823 .
"$ruff" format --line-length 100 --check .
