#!/usr/bin/env bash
set -euo pipefail
case "${1:-}" in
    libnetworkforge|libmusicforge|libsdrforge|openroadcode|forge-ci) repo=$1 ;;
    *) echo "Specify a supported lowercase repository name" >&2; exit 2 ;;
esac
python_version=${2:-}
if [[ -n "$python_version" ]]; then
    case "$repo:$python_version" in
        forge-ci:3.13|openroadcode:3.12|lib*:3.11|lib*:3.12|lib*:3.13) ;;
        *) echo "Unsupported matrix version" >&2; exit 2 ;;
    esac
fi
revision=${3:-}
[[ -z $revision || $revision =~ ^[0-9a-f]{40}$ ]] || exit 2
base=/srv/forge-ci
mountpoint -q /srv/forge-ci
source "$(dirname "$(realpath "${BASH_SOURCE[0]}")")/vps_storage_lock.sh"
forge_workload_lock exclusive || exit 2
forge_storage_lock exclusive
cd /
sudo -u forge-ci -H bash -s -- "$base" "$repo" "$python_version" "${FORGE_CI_DIST_REPOSITORY:-}" "$revision" <<'REMOTE'
set -euo pipefail
base=$1
repo=$2
source="localhost/forge-types-cache:$repo"
target="localhost/forge-validation:$repo"
python_version=$3
FORGE_CI_DIST_REPOSITORY=$4
revision=$5
if [[ -n "$python_version" ]]; then
    source="$source-py$python_version"
    target="$target-py$python_version"
fi
podman image exists "$source" || {
    echo "Missing cached base image: $source" >&2
    exit 2
}
source_id=$(podman image inspect --format '{{.Id}}' "$source")
if [[ -n $revision ]]; then
    actual=$(podman image inspect --format '{{index .Labels "org.forge.source"}}' "$source_id")
    [[ $actual == "$revision" ]] || { echo "Base revision changed; reprovision matrix" >&2; exit 2; }
fi
promote() {
    local candidate=$1 previous digest
    digest=$(podman image inspect --format '{{.Digest}}' "$candidate")
    [[ $digest =~ ^sha256:[a-f0-9]{64}$ ]] || exit 2
    podman run --rm --pull=never --network=none --read-only --cap-drop=ALL \
        --security-opt=no-new-privileges --memory=256m --pids-limit=64 \
        --entrypoint /opt/quality/bin/python "$candidate" -I -c '
import sys, importlib.metadata as m
if sys.argv[1]:
    assert ".".join(map(str, sys.version_info[:2])) == sys.argv[1]
    assert m.version("mypy") == "2.4.1" and m.version("ruff") == "0.17.6"
if sys.argv[2] != "forge-ci":
    from forge_ci.cli import main
' "$python_version" "$repo"
    if podman image exists "$target"; then
        previous=$(podman image inspect --format '{{.Id}}' "$target")
        if [[ $previous != "$candidate" ]]; then
            podman tag "$previous" "$target-rollback"
        fi
    else
        [[ $? == 1 ]] || exit 2
    fi
    podman tag "$candidate" "$target"
    [[ $(podman image inspect --format '{{.Id}}' "$target") == "$candidate" ]]
    printf 'Qualified %s id=%s digest=%s source=%s\n' "$target" "$candidate" "$digest" "$revision"
}
if [[ "$repo" == forge-ci ]]; then
    promote "$source_id"
    exit 0
fi
work=$(mktemp -d "$base/work/image-build.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
version=0.8.1
wheel="forge_ci-${version}-py3-none-any.whl"
: "${FORGE_CI_DIST_REPOSITORY:?Set the distribution owner/repository}"
[[ "$FORGE_CI_DIST_REPOSITORY" =~ ^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$ ]]
release="https://github.com/$FORGE_CI_DIST_REPOSITORY/releases/download/v$version"
for asset in "$wheel" SHA256SUMS; do
    echo "Downloading verified release asset: $asset"
    curl --fail --silent --show-error --location --retry 3 --retry-all-errors \
        --retry-max-time 180 --connect-timeout 15 --max-time 120 \
        --header "Cache-Control: no-cache" \
        "$release/$asset?download=$(date +%s%N)" --output "$work/$asset"
done
(
    cd "$work"
    grep -F "  $wheel" SHA256SUMS | sha256sum -c -
)
cat > "$work/Containerfile" <<EOF
FROM $source
COPY $wheel /tmp/$wheel
RUN /opt/quality/bin/python -m pip install --no-index --no-deps --force-reinstall /tmp/$wheel && rm /tmp/$wheel
RUN /opt/quality/bin/python -I -c "from forge_ci.cli import main; from importlib.metadata import version; assert version('forge-ci') == '$version'"
RUN /opt/quality/bin/python -m pip install --no-cache-dir setuptools==80.9.0 wheel==0.45.1
RUN /opt/quality/bin/python -m pip check
RUN /opt/quality/bin/python -I -c "import setuptools.build_meta; import wheel"
EOF
case "$repo" in
    openroadcode)
        cat >> "$work/Containerfile" <<'EOF'
RUN apt-get update && apt-get install -y --no-install-recommends tk8.6 xvfb xauth && rm -rf /var/lib/apt/lists/*
RUN /opt/quality/bin/python -I -c "import tkinter"
RUN xvfb-run -a /opt/quality/bin/python -I -c "import tkinter; root = tkinter.Tk(); root.destroy()"
EOF
        ;;
esac
podman build --pull=never --label org.forge.managed=validation --iidfile "$work/id" \
    --file "$work/Containerfile" "$work"
promote "$(podman image inspect --format '{{.Id}}' "$(cat "$work/id")")"
REMOTE
