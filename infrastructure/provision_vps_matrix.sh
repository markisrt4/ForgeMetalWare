#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
repo=${1:?Repository required}
revision=${2:?Exact revision required}
matrix=$(bash vps_matrix.sh "$repo")
[[ "$revision" =~ ^[0-9a-f]{40}$ ]] || exit 2
sudo -v
while read -r version tag; do
    echo "=== Provision $repo Python $version ==="
    bash build_vps_base.sh "$repo" "$version" "$revision"
    bash provision_vps_image.sh "${repo,,}" "$version" "$revision"
done <<< "$matrix"
