#!/usr/bin/env bash
set -euo pipefail
: "${FORGE_CI_OWNER:?Set the consumer repository owner}"
[[ "$FORGE_CI_OWNER" =~ ^[A-Za-z0-9-]+$ ]]
repo=${1:?Repository required}
version=${2:?Python version required}
revision=${3:?Exact revision required}
engine=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
matrix=$(bash "$engine/vps_matrix.sh" "$repo")
awk -v version="$version" '$1 == version { found=1 } END { exit !found }' <<< "$matrix" || exit 2
[[ "$revision" =~ ^[0-9a-f]{40}$ ]] || exit 2
mountpoint -q /srv/forge-ci
source "$(dirname "$(realpath "${BASH_SOURCE[0]}")")/vps_storage_lock.sh"
forge_workload_lock exclusive || exit 2
forge_storage_lock exclusive
cd /
sudo -u forge-ci -H bash -s -- "$repo" "$version" "$revision" "$FORGE_CI_OWNER" <<'REMOTE'
set -euo pipefail
repo=$1
version=$2
revision=$3
FORGE_CI_OWNER=$4
work=$(mktemp -d /srv/forge-ci/work/base-build.XXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
export GIT_TERMINAL_PROMPT=0
if [[ "$repo" == forge-ci ]]; then
    cat > "$work/Containerfile" <<'EOF'
FROM docker.io/library/python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends bash git jq && rm -rf /var/lib/apt/lists/*
RUN python -m venv /opt/quality
RUN /opt/quality/bin/python -m pip install --upgrade pip
RUN /opt/quality/bin/python -m pip install ruff==0.17.6 mypy==2.4.1 pytest==9.2.0 setuptools==80.9.0 wheel==0.45.1
EOF
    podman build --label "org.forge.source=$revision" --pull=missing --memory=768m --cpu-period=100000 --cpu-quota=100000 --tag "localhost/forge-types-cache:forge-ci-py$version" "$work"
    exit 0
fi
git init -q "$work/seed"
git -C "$work/seed" fetch --depth 1 "git@github.com:$FORGE_CI_OWNER/$repo.git" "$revision"
git -C "$work/seed" checkout --detach FETCH_HEAD
test "$(git -C "$work/seed" rev-parse HEAD)" = "$revision"
rm -rf "$work/seed/.git"
# Provision documentation tools only in the specialized matrix environment.
skip_doxygen=1
if [[ "$version" == 3.13 && "$repo" != libNetworkForge ]]; then
    skip_doxygen=0
fi
setup=scripts/setup_quality_env.sh
case "$repo" in
    OpenRoadCode|libNetworkForge) setup=ci/setup_quality_env.sh ;;
esac
cat > "$work/Containerfile" <<EOF
FROM docker.io/library/python:$version-slim
RUN apt-get update && apt-get install -y --no-install-recommends bash git curl ca-certificates build-essential pkg-config && rm -rf /var/lib/apt/lists/*
COPY seed /seed
WORKDIR /seed
ENV QUALITY_SKIP_DOXYGEN=$skip_doxygen
RUN printf '%s\\n' 'retry = 3' 'retry-all-errors' 'retry-max-time = 180' 'connect-timeout = 15' 'header = "Cache-Control: no-cache"' > /root/.curlrc
RUN bash $setup
RUN ln -s /seed/.venv-quality /opt/quality
RUN /opt/quality/bin/python -m pip check
RUN /opt/quality/bin/python -m pip install setuptools==80.9.0 wheel==0.45.1
EOF
if [[ "$repo" == OpenRoadCode ]]; then
    cat >> "$work/Containerfile" <<'EOF'
RUN apt-get update && apt-get install -y --no-install-recommends cmake libspdlog-dev rapidjson-dev libzmq3-dev cppzmq-dev tk-dev xvfb xauth && rm -rf /var/lib/apt/lists/*
RUN bash ci/install_quality_doxygen.sh
RUN /opt/quality/bin/python -m pip install nodeenv==1.9.1 && /opt/quality/bin/nodeenv --node=20.20.2 /opt/node
RUN ln -s /opt/node/bin/node /usr/local/bin/node
RUN node --version
EOF
fi
podman build --label "org.forge.source=$revision" --pull=missing --memory=768m --cpu-period=100000 --cpu-quota=100000 --tag "localhost/forge-types-cache:${repo,,}-py$version" "$work"
REMOTE
