#!/usr/bin/env bash
# Verify consumer configuration against trusted release policy without executing consumer code.
set -euo pipefail
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
source "$root/development/release_api.sh"
owner=${FORGE_CI_OWNER:?Set the consumer repository owner}
registry=${FORGE_CI_REGISTRY:-$root/repositories.toml}
targets=$(python3 -I "$root/forge_ci/registry.py" "$registry" "$owner")
[[ -n "$targets" ]] || exit 0
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
failed=0
while IFS=$'\t' read -r repo branch layout; do
    mkdir "$work/$repo"
    encoded=$(jq -rn --arg branch "$branch" '$branch|@uri')
    if ! sha=$(retry_gh_read api "repos/$owner/$repo/commits/$encoded" --jq .sha) ||
        [[ ! "$sha" =~ ^[0-9a-f]{40}$ ]]; then
        printf '%s: unable to resolve registered branch %s\n' "$repo" "$branch" >&2
        failed=1
        continue
    fi
    if [[ "$layout" == contract ]]; then
        content=$(retry_gh_read api "repos/$owner/$repo/contents/forge.toml?ref=$sha" --jq .content)
        base64 --decode <<< "$content" > "$work/$repo/forge.toml"
        python3 -I - "$root" "$work/$repo" <<'CONTRACT'
import sys, tomllib
from pathlib import Path
root, checkout = map(Path, sys.argv[1:])
sys.path.insert(0, str(root))
from forge_core.ecosystem import compatible, requirements
version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
limits = requirements(tomllib.loads((checkout / "forge.toml").read_text())["platform"])
if not compatible(version, limits):
    raise SystemExit("Consumer platform requirements conflict with release")
CONTRACT
    fi
    if ! content=$(retry_gh_read api "repos/$owner/$repo/contents/forge-ci.toml?ref=$sha" --jq .content) ||
        [[ -z "$content" ]] ||
        ! base64 --decode <<< "$content" > "$work/$repo/forge-ci.toml"; then
        printf '%s: unable to read forge-ci.toml at %s\n' "$repo" "$sha" >&2
        failed=1
        continue
    fi
    if ! python3 -I - "$root" "$work/$repo" "$repo" "$registry" <<'PY'
import sys
from pathlib import Path

engine, checkout, repository, registry_path = sys.argv[1:]
sys.path.insert(0, engine)
from forge_ci.registry import documentation_profile, static_profile
from forge_ci.static_policy import verify_static_policy

registry = Path(registry_path)
doxygen, interfaces, links, legends, legend_class = documentation_profile(registry, repository)
try:
    verify_static_policy(
        Path(checkout), *static_profile(registry, repository),
        doxygen=doxygen, interfaces=interfaces, markdown_links=links,
        mermaid_legends=legends, legend_class=legend_class,
    )
except (OSError, ValueError, TypeError) as exc:
    print(f"{repository}: {exc}", file=sys.stderr)
    raise SystemExit(1) from exc
print(f"{repository}: static policy matches")
PY
    then
        failed=1
    fi
done <<< "$targets"
exit "$failed"
