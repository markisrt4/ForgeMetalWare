#!/usr/bin/env bash
# Synchronize only registered release pins after distribution verification.
set -euo pipefail
: "${FORGE_CI_OWNER:?Set the consumer repository owner}"
[[ "$FORGE_CI_OWNER" =~ ^[A-Za-z0-9-]+$ ]]
version=$1
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
central=${GITHUB_REPOSITORY:?Set GITHUB_REPOSITORY to the central owner/repository}
[[ "$central" =~ ^[A-Za-z0-9-]+/[A-Za-z0-9_][A-Za-z0-9_.-]*$ ]]
[[ "$central" == "$FORGE_CI_OWNER/"* ]]
targets=$(python3 -I "$root/forge_ci/registry.py" "${FORGE_CI_REGISTRY:-$root/repositories.toml}" "$FORGE_CI_OWNER")
rows=$(printf '%s\t%s\tengine\n' "${central#*/}" "${FORGE_CI_CENTRAL_BRANCH:-main}")
[[ -z "$targets" ]] || rows+=$'\n'"$targets"
while IFS=$'\t' read -r repo branch layout; do
    [[ "$layout" != contract ]] || continue
    git check-ref-format "refs/heads/$branch"
    full="$FORGE_CI_OWNER/$repo"
    test "$(gh api "repos/$full" --jq .default_branch)" = "$branch"
    git clone --quiet --depth 1 --branch "$branch" "git@github.com:$full.git" "$work/$repo"
    (
        cd "$work/$repo"
        original=$(git rev-parse HEAD)
        python3 -I - "$layout" "$version" "$root/dist/SHA256SUMS" <<'PY'
import re
import sys
from pathlib import Path

layout, version = sys.argv[1:3]
registry = {
    "engine": [
        (".github/actions/provision-quality/action.yml", r"(?<=version=)\d+\.\d+\.\d+"),
        (".github/actions/provision-quality/action.yml", r'(?<= == ")\d+\.\d+\.\d+'),
    ],
    "application": [
        ("scripts/install_forge_ci.sh", r"(?<=version=)\d+\.\d+\.\d+"),
        ("ci/quality_gate.py", r'(?<=installed != ")\d+\.\d+\.\d+'),
        ("ci/unit_test/test_quality_gate.py", r'(?<=commands = \[\]\n    monkeypatch.setattr\(quality_gate, "version", lambda name: ")\d+\.\d+\.\d+'),
    ],
}
registry["installer"] = [
    ("scripts/install_forge_ci.sh", r"(?<=version=)\d+\.\d+\.\d+"),
]
entries = registry[layout]
for name, pattern in entries:
    path = Path(name)
    if path.resolve() != Path.cwd() / path or not path.is_file():
        raise SystemExit(f"Invalid pin path: {path}")
    source = path.read_text()
    if name == "scripts/install_forge_ci.sh" and "ci/forge.lock" in source:
        import hashlib
        import tomllib

        path = Path("ci/forge.lock")
        if path.resolve() != Path.cwd() / path or not path.is_file():
            raise SystemExit("Unsafe consumer lock")
        source = path.read_text()
        pin = tomllib.loads(source)
        if not re.fullmatch("[0-9a-f]{64}", pin["manifest"]):
            raise SystemExit("Invalid consumer digest")
        if len(sys.argv) != 4:
            raise SystemExit("A verified manifest is required for consumer locks")
        digest = hashlib.sha256(Path(sys.argv[3]).read_bytes()).hexdigest()
        if pin["version"] == version and digest != pin["manifest"]:
            raise SystemExit("Refusing changed assets at the same version")
        pattern = r'(?m)(?<=^version = ")\d+\.\d+\.\d+(?="$)'
        source = source.replace(pin["manifest"], digest)
    matches = re.findall(pattern, source)
    if len(matches) != 1:
        raise SystemExit(f"Unexpected pin count: {path}")
    if tuple(map(int, matches[0].split("."))) > tuple(map(int, version.split("."))):
        raise SystemExit(f"Refusing downgrade: {path}")
    updated = re.sub(pattern, version, source)
    if updated != path.read_text():
        path.write_text(updated)
PY
        if git diff --quiet; then
            echo "$repo: already synchronized"
        else
            git add -u
            git -c user.name=forge-ci -c user.email=forge-ci@users.noreply.github.com -c core.hooksPath=/dev/null commit -m "chore: synchronize Forge CI $version"
            test "$(gh api "repos/$full/commits/$branch" --jq .sha)" = "$original"
            git -c core.hooksPath=/dev/null push origin "HEAD:refs/heads/$branch"
        fi
        printf '%s: %s (%s)\n' "$repo" "$version" "$(git rev-parse HEAD)" >> "${GITHUB_STEP_SUMMARY:-/dev/stdout}"
    )
done <<< "$rows"
