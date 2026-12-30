#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
set -euo pipefail
export PIP_DISABLE_PIP_VERSION_CHECK=1

if [[ $# -lt 2 || ! "$1" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Usage: bash bootstrap_quality.sh VERSION REPOSITORY_DIRECTORY [--consumer | --host-only | -- PROVISION_COMMAND [ARGS...]]" >&2
    exit 2
fi
version="$1"
cd "$2"
shift 2
host_only=0
consumer_setup=0
if [[ "${1:-}" == --consumer && $# == 1 ]]; then
    consumer_setup=1
    shift
elif [[ "${1:-}" == --host-only && $# == 1 ]]; then
    host_only=1
    shift
elif (( $# )); then
    if [[ "$1" != -- ]] || (( $# < 2 )); then
        echo "Pass the optional project provisioning command after --" >&2
        exit 2
    fi
    shift
fi
test -f forge-ci.toml
language=$(python -I -c 'import tomllib; print(tomllib.load(open("forge-ci.toml","rb")).get("language","python"))')
if [[ "$language" != c && "$language" != cpp ]]; then
    test -f pyproject.toml
fi
unset PYTHONPATH PYTHONHOME VIRTUAL_ENV
export PYTHONNOUSERSITE=1

artifact_dir="$(mktemp -d)"
lock=.venv-quality.setup.lock
locked=0
rebuilding=0
qualifying=0
baseline=""
phase=repository
cleanup() {
    local status=$?
    trap - EXIT
    if (( status != 0 )); then
        if [[ "$phase" == repository ]]; then
            echo "Repository provisioning failed. Host installation was not started." >&2
        else
            printf 'Host %s failed (exit %s). Repository environment retained.\n' "$phase" "$status" >&2
            echo "Resolve the host error and retry the verified bootstrap with --host-only." >&2
        fi
    fi
    if (( locked )); then
        if (( status != 0 && rebuilding )); then
            rm -rf -- .venv-quality
            if [[ -d "$lock/previous" ]]; then
                mv -- "$lock/previous" .venv-quality || {
                    printf 'Previous environment retained at %s/previous\n' "$lock" >&2
                    rm -rf -- "$artifact_dir"
                    exit 1
                }
            fi
        fi
        if (( status != 0 && !rebuilding && qualifying )); then
            rm -f -- "$baseline"
        fi
        rm -rf -- "$lock"
    fi
    rm -rf -- "$artifact_dir"
    exit "$status"
}
trap cleanup EXIT
: "${FORGE_CI_DIST_REPOSITORY:?Set the distribution owner/repository}"
[[ "$FORGE_CI_DIST_REPOSITORY" =~ ^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$ ]]
base="https://github.com/$FORGE_CI_DIST_REPOSITORY/releases/download/v$version"
for asset in "forge_ci-$version-py3-none-any.whl" SHA256SUMS; do
    if [[ -n "${FORGE_CI_OFFLINE:-}" ]]; then
        : "${FORGE_CI_MANIFEST_SHA256:?Offline installation requires a trusted manifest}"
        [[ -d "$FORGE_CI_OFFLINE" && ! -L "$FORGE_CI_OFFLINE" ]]
        [[ -f "$FORGE_CI_OFFLINE/$asset" && ! -L "$FORGE_CI_OFFLINE/$asset" ]]
        cp -- "$FORGE_CI_OFFLINE/$asset" "$artifact_dir/$asset"
        continue
    fi
    curl -q --proto "=https" --proto-redir "=https" --fail --silent --show-error --location \
        "$base/$asset" --output "$artifact_dir/$asset"
done
(
    cd "$artifact_dir"
    if [[ -n "${FORGE_CI_MANIFEST_SHA256:-}" ]]; then
        [[ "$FORGE_CI_MANIFEST_SHA256" =~ ^[0-9a-f]{64}$ ]]
        echo "$FORGE_CI_MANIFEST_SHA256  SHA256SUMS" | sha256sum -c -
    fi
    grep -E "^[0-9a-f]{64}  forge_ci-${version//./[.]}-py3-none-any[.]whl$" SHA256SUMS | sha256sum -c -
)
if [[ -n "${FORGE_CI_OFFLINE:-}" ]]; then
    : "${FORGE_CI_WHEELS_SHA256:?Offline installation requires a trusted wheel manifest}"
    unset PIP_REQUIREMENT PIP_CONSTRAINT PIP_BUILD_CONSTRAINT PIP_INDEX_URL PIP_EXTRA_INDEX_URL
    export PIP_NO_INDEX=1 PIP_NO_CACHE_DIR=1 PIP_CONFIG_FILE=/dev/null
    export PIP_FIND_LINKS="$artifact_dir/dependencies"
    mkdir "$PIP_FIND_LINKS"
    python -I - "$FORGE_CI_OFFLINE" "$PIP_FIND_LINKS" <<'VERIFY'
import hashlib, os, pathlib, re, shutil, sys
source, dest = map(pathlib.Path, sys.argv[1:])
def asset(name):
    path = source / name
    if path.is_symlink() or not path.is_file() or path.resolve() != path.absolute():
        raise SystemExit("Unsafe offline dependency path")
    return path

manifest = asset("WHEELS.sha256").read_bytes()
if hashlib.sha256(manifest).hexdigest() != os.environ.get("FORGE_CI_WHEELS_SHA256"):
    raise SystemExit("Untrusted offline dependency manifest")
if not manifest.strip():
    raise SystemExit("Empty offline dependency manifest")
for line in manifest.decode("ascii").splitlines():
    match = re.fullmatch(r"([a-f0-9]{64})  ([a-zA-Z0-9_][a-zA-Z0-9_+.!-]*[.]whl)", line)
    if not match:
        raise SystemExit("Invalid dependency manifest")
    digest, name = match.groups()
    wheel = dest / name
    with asset(name).open("rb") as original, wheel.open("xb") as copy:
        shutil.copyfileobj(original, copy)
    with wheel.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise SystemExit("Offline dependency checksum mismatch")
VERIFY
fi
shopt -s nullglob
wheels=("$artifact_dir"/forge_ci-"$version"-*.whl)
test "${#wheels[@]}" -eq 1

# Compare verified artifact identity, not just the package version.
wheel_digest="$(sha256sum "${wheels[0]}")"
wheel_digest="${wheel_digest%% *}"

installed_wheel_matches() {
    "$1" -I - "$version" "$wheel_digest" <<'PYTHON'
import json
import sys
from importlib.metadata import distribution, PackageNotFoundError

try:
    dist = distribution("forge-ci")
    origin = json.loads(dist.read_text("direct_url.json") or "{}")
    archive = origin.get("archive_info", {})
    digest = archive.get("hashes", {}).get("sha256")
    if digest is None:
        digest = archive.get("hash", "").removeprefix("sha256=")
    matches = (
        dist.version == sys.argv[1]
        and digest == sys.argv[2]
        and not origin.get("dir_info")
        and not origin.get("vcs_info")
    )
except (PackageNotFoundError, ValueError, TypeError, AttributeError):
    matches = False

raise SystemExit(0 if matches else 1)
PYTHON
}

install_verified_wheel() {
    local interpreter="$1"
    if installed_wheel_matches "$interpreter"; then
        echo "Forge CI $version: verified wheel identity unchanged"
        return 0
    fi

    echo "Installing verified Forge CI $version artifact"
    "$interpreter" -m pip install --force-reinstall --no-deps \
        "${wheels[0]}"
    "$interpreter" -m pip install \
        --only-binary=ruff "${wheels[0]}"
    if ! installed_wheel_matches "$interpreter"; then
        echo "Installed Forge CI wheel identity verification failed" >&2
        return 1
    fi
}

quality_python=.venv-quality/bin/python
provision_repository() {
if ! mkdir -- "$lock"; then
    echo "Quality environment setup is already active or $lock needs review." >&2
    exit 1
fi
locked=1

base_python="${QUALITY_PYTHON:-python}"
if [[ -z "${QUALITY_PYTHON:-}" && "${PREFIX:-}" == */com.termux/files/usr ]]; then
    base_python="$PREFIX/bin/python"
fi
base_python="$("$base_python" -I -c 'import sys; print(sys._base_executable)')"
printf 'Repository: %s\nQuality interpreter: %s/%s\nBase Python: %s\n' \
    "$PWD" "$PWD" "$quality_python" "$base_python"
if [[ -L .venv-quality ]]; then
    echo "Quality environment must not be a symlink" >&2
    exit 1
fi
if [[ -e .venv-quality ]]; then
    if [[ ! -d .venv-quality ]]; then
        echo "Existing .venv-quality is not a directory." >&2
        exit 1
    fi
    if [[ ! -f .venv-quality/pyvenv.cfg ]] || ! "$quality_python" -I - "$base_python" <<'PYTHON'
import json
import shlex
import subprocess
import sys
import sysconfig
from importlib import metadata
from pathlib import Path

base = Path(sys.argv[1]).resolve()
expected = Path.cwd() / ".venv-quality"
for line in (expected / "pyvenv.cfg").read_text(encoding="utf-8").splitlines():
    key, _, value = line.partition("=")
    if key.strip() == "command" and " -m venv " in value:
        if not value.rstrip().endswith(" " + str(expected.resolve())):
            raise SystemExit("Quality environment relocated; rebuilding required")
activation = expected / "bin/activate"
if activation.is_file():
    for line in activation.read_text(encoding="utf-8").splitlines():
        assignment = line.strip().removeprefix("export ")
        if assignment.startswith("VIRTUAL_ENV="):
            values = shlex.split(assignment.partition("=")[2])
            if (len(values) == 1 and Path(values[0]).is_absolute()
                    and Path(values[0]).resolve() != expected.resolve()):
                raise SystemExit("Quality activation path is stale; rebuilding required")
for name in ("forge-ci", "pip", "pytest", "mypy"):
    launcher = expected / "bin" / name
    if launcher.is_file():
        with launcher.open("rb") as stream:
            header = stream.readline(4096).decode("utf-8", errors="replace").strip()
        if header.startswith("#!"):
            target = Path(header[2:].strip())
            if (target.is_absolute() and target.name.startswith("python")
                    and target.parent.resolve() != (expected / "bin").resolve()):
                raise SystemExit(f"Quality launcher {name} is stale; rebuilding required")
abi = subprocess.check_output(
    [str(base), "-I", "-c",
     "import json,sys,sysconfig; print(json.dumps([sys.version_info[:2], sysconfig.get_config_var('SOABI')]))"],
    text=True,
)
if (Path(sys.prefix).resolve() != expected
        or Path(sys._base_executable).resolve() != base
        or json.loads(abi) != [list(sys.version_info[:2]), sysconfig.get_config_var("SOABI")]):
    raise SystemExit("Quality interpreter no longer matches the selected base Python")

if sys.platform == "android":
    native_versions = json.loads(subprocess.check_output(
        [str(base), "-I", "-c", """
import json
from importlib import metadata
versions = {}
for name in ("numpy", "scipy", "pillow", "pyzmq"):
    try:
        versions[name] = metadata.version(name)
    except metadata.PackageNotFoundError:
        pass
print(json.dumps(versions))
"""],
        text=True,
    ))
    for name, native in native_versions.items():
        try:
            installed = metadata.version(name)
        except metadata.PackageNotFoundError:
            continue
        if native and installed != native:
            raise SystemExit(
                f"Quality environment has {name} {installed!r}, native Python has {native!r}"
            )
PYTHON
    then
        echo "Rebuilding this repository's quality environment." >&2
        mv -- .venv-quality "$lock/previous"
        rebuilding=1
    fi
fi
if [[ ! -d .venv-quality ]]; then
    rebuilding=1
    "$base_python" -I -m venv .venv-quality
fi
# The installed engine owns pip maintenance during setup-tools.
export FORGE_CI_PIP_MODE=auto
baseline_key=$(printf '%s' "$(pwd -P)" | sha256sum)
baseline=".venv-quality/.forge-environment-${baseline_key%% *}.sha256"
qualifying=1
rm -f -- "$baseline"
install_verified_wheel "$quality_python"
.venv-quality/bin/python -I -c \
    'from importlib.metadata import version; import sys; sys.exit(version("forge-ci") != sys.argv[1])' \
    "$version"
export PATH="$PWD/.venv-quality/bin:$PATH"
export FORGE_PROJECT_PYTHON="$PWD/$quality_python"
export FORGE_CI_PYTHON="$FORGE_PROJECT_PYTHON"
if (( consumer_setup )); then
    "$quality_python" -I -m forge_ci consumer-setup
    "$quality_python" -I -m forge_ci.environment_health --require-baseline
else
    if [[ "$language" != c && "$language" != cpp ]]; then
        "$quality_python" -I -c 'from forge_ci.cli import main; raise SystemExit(main())' setup-tools
    fi
    if (( $# )); then
        "$@"
        # The project hook may have changed the qualified dependencies.
        "$quality_python" -I -m forge_ci setup-tools
    elif [[ "$language" == c || "$language" == cpp ]]; then
        "$quality_python" -I -m forge_ci setup-tools
    fi
    if [[ "$language" == mixed ]]; then
        "$quality_python" -I -m forge_ci doctor
    fi
fi

# End the repository transaction before attempting any user-local changes.
rebuilding=0
qualifying=0
rm -rf -- "$lock"
locked=0
echo "Repository provisioning: qualified"
}

if (( host_only )); then
    phase=recovery
    [[ ! -L .venv-quality && -f .venv-quality/pyvenv.cfg ]]
    installed_wheel_matches "$quality_python" || {
        echo "Host recovery requires the matching verified repository wheel." >&2
        exit 1
    }
    echo "Repository provisioning: unchanged"
else
    provision_repository "$@"
fi

phase=installation
# A historical wheel may predate the user-local registration module.
if [[ "${FORGE_CI_REGISTER_COMMANDS:-1}" == 0 ]]; then
    echo "Host registration: disabled"
    exit 0
fi
if "$quality_python" -I -c 'from importlib.util import find_spec; import sys; sys.exit(10 if find_spec("forge_ci.register_commands") is None else 0)'; then
    host_runtime="$HOME/.local/share/forge-ci/runtime"
    if [[ -L "$host_runtime" ]]; then
        echo "Forge CI host runtime must not be a symlink" >&2
        exit 1
    fi
    if [[ ! -e "$host_runtime" ]]; then
        "$quality_python" -I -m venv "$host_runtime"
    fi
    test -f "$host_runtime/pyvenv.cfg"
    test -x "$host_runtime/bin/python"
    # Consumer pins must not downgrade an already newer host runtime.
    if "$host_runtime/bin/python" -I -c '
from importlib.metadata import PackageNotFoundError, version
import sys
try:
    installed = version("forge-ci")
except PackageNotFoundError:
    sys.exit(10)
from packaging.version import Version
sys.exit(0 if Version(installed) > Version(sys.argv[1]) else 10)
' "$version" 2>/dev/null; then
        echo "Keeping newer Forge CI host runtime"
    elif [[ $? == 10 ]]; then
        install_verified_wheel "$host_runtime/bin/python"
        "$host_runtime/bin/python" -I -c \
            'from importlib.metadata import version; import sys; sys.exit(version("forge-ci") != sys.argv[1])' \
            "$version"
    else
        echo "Cannot determine existing host version safely." >&2
        exit 1
    fi
    "$host_runtime/bin/python" -m pip check
    echo "Host installation: verified"
    phase=registration
    "$host_runtime/bin/python" -I -m forge_ci.register_commands
    echo "Host registration: complete"
elif [[ $? == 10 ]]; then
    echo "Host registration: unavailable in this release"
else
    echo "Cannot inspect registration support in the repository environment." >&2
    exit 1
fi
