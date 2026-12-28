#!/usr/bin/env bash
# Independent read-only validation pilot. Never publish GitHub status or changes.
set -euo pipefail
: "${FORGE_CI_OWNER:?Set the consumer repository owner}"
[[ "$FORGE_CI_OWNER" =~ ^[A-Za-z0-9-]+$ ]]
repo=$1
branch=$2
revision=$3
case "$repo" in
    OpenRoadCode|libSDRForge|libMusicForge|libNetworkForge|forge-ci) ;;
    *) exit 2 ;;
esac
git check-ref-format "refs/heads/$branch" || exit 2
[[ "$revision" =~ ^[0-9a-f]{40}$ ]] || exit 2
base=/srv/forge-ci
mountpoint -q /srv/forge-ci || exit 2
engine=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
source "$engine/infrastructure/vps_storage_lock.sh"
forge_workload_lock exclusive || exit 2
forge_storage_lock shared || exit 2
# A previous interrupted validation must be reconciled before admission.
pending=$(podman --cgroup-manager=cgroupfs ps -a --filter name=forge-vps- --format '{{.Names}}') || exit 2
if [[ -n "$pending" ]]; then
    printf 'Unreconciled independent containers:\n%s\n' "$pending" >&2
    exit 2
fi
marker=/var/lib/forge-ci-locks/admission/independent.pending
mkdir "$marker" || exit 2
work=$(mktemp -d "$base/work/independent.XXXXXXXX")
name="forge-vps-${work##*.}"
cleanup() {
    local status=$?
    trap - EXIT
    # --ignore tolerates containers already removed by podman run --rm.
    if ! podman --cgroup-manager=cgroupfs rm -f --ignore "$name" >/dev/null; then
        echo "Container cleanup failed; retaining workspace: $work" >&2
        exit 2
    fi
    local remaining
    if ! remaining=$(podman --cgroup-manager=cgroupfs ps -a --filter "name=^$name$" --format '{{.Names}}'); then
        echo "Cannot verify container cleanup; retaining workspace: $work" >&2
        exit 2
    fi
    if [[ -n "$remaining" ]]; then
        echo "Container remains; retaining workspace: $work" >&2
        exit 2
    fi
    rm -rf -- "$work" || exit 2
    rmdir "$marker" || exit 2
    exit "$status"
}
trap cleanup EXIT
trap 'exit 2' TERM INT
export GIT_TERMINAL_PROMPT=0
git init -q "$work/source" || exit 2
git -C "$work/source" remote add origin "git@github.com:$FORGE_CI_OWNER/$repo.git"
git -C "$work/source" -c core.hooksPath=/dev/null fetch --depth 1 --no-tags origin "$revision" || exit 2
git -C "$work/source" -c core.hooksPath=/dev/null checkout --detach FETCH_HEAD || exit 2
test "$(git -C "$work/source" rev-parse HEAD)" = "$revision" || exit 2
matrix=$(bash "$engine/infrastructure/vps_matrix.sh" "$repo") || exit 2
images=()
versions=()
while read -r version tag; do
    image=$(podman --cgroup-manager=cgroupfs image inspect --format '{{.Id}}' "$tag") || {
        echo "Missing matrix image: $tag" >&2
        exit 2
    }
    digest=$(podman --cgroup-manager=cgroupfs image inspect --format '{{.Digest}}' "$image") || exit 2
    printf 'Admission %s Python %s id=%s digest=%s revision=%s\n' "$repo" "$version" "$image" "$digest" "$revision"
    images+=("$image")
    versions+=("$version")
done <<< "$matrix"
parent=$(cut -d: -f3 /proc/self/cgroup)
[[ "$parent" == /system.slice/forge-ci-worker.service/* ]] || {
    echo "Refusing validation outside worker cgroup: $parent" >&2
    exit 2
}
memory=$(cat /sys/fs/cgroup/system.slice/forge-ci-worker.service/memory.max) || exit 2
test "$memory" = 1073741824 || {
    echo "Refusing worker memory.max=$memory; expected 1073741824" >&2
    exit 2
}
for index in "${!images[@]}"; do
image=${images[$index]}
version=${versions[$index]}
echo "=== Python $version ==="
git -C "$work/source" reset --hard "$revision" || exit 2
git -C "$work/source" clean -ffdx || exit 2
status=0
podman --cgroup-manager=cgroupfs run --rm --name "$name" --pull=never \
    --timeout=6900 --network=none --read-only --cap-drop=ALL --security-opt=no-new-privileges \
    --pids-limit=128 --memory=768m --cpus=1 --cgroup-parent=/system.slice/forge-ci-worker.service \
    --userns=keep-id --tmpfs /tmp:rw,nosuid,nodev,size=256m \
    --volume "$work/source:/source:rw" --volume "$engine:/engine:ro" \
    --workdir /source "$image" bash /engine/infrastructure/vps_pilot_gate.sh "$repo" "$version" || status=$?
case "$status" in
    0) ;;
    1) echo "Validation diagnostics failed"; exit 1 ;;
    *) echo "Independent container error: $status"; exit 2 ;;
esac
done
if [[ "$repo" == forge-ci ]]; then
    echo "Forge CI Python MVP validation passed"
    exit 0
fi
echo "Matrix completed; full matrix and specialized coverage not yet certified."
# Fail closed: pilot success is not full validation success.
exit 2
