#!/usr/bin/env bash
# Dispatch and watch the full quality gate for each enrolled consumer revision.
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
owner=${FORGE_CI_OWNER:?Set the consumer repository owner}
targets=$(python3 -I "$root/forge_ci/registry.py" "${FORGE_CI_REGISTRY:-$root/repositories.toml}" "$owner" --with-dependencies)
[[ -n "$targets" ]] || { echo "No consumer targets for certification" >&2; exit 1; }
python3 -I "$root/development/release_certification.py" "$owner" <<< "$targets"
