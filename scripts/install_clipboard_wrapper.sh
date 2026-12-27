#!/usr/bin/env bash
# Install a user-local launcher backed by the maintained quality environment.
set -euo pipefail
export PIP_DISABLE_PIP_VERSION_CHECK=1
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
python="$root/.venv-quality/bin/python"
if [[ ! -x "$python" ]]; then
    echo "Missing quality environment: $python" >&2
    exit 1
fi
"$python" -m pip install --no-deps -e "$root"
"$python" -c 'import forge_ci.clipboard'
destination="$HOME/.local/bin/forge-clipboard"
mkdir -p -- "$(dirname -- "$destination")"
temporary=$(mktemp "${destination}.XXXXXX")
trap 'rm -f -- "$temporary"' EXIT
{
    printf '#!/usr/bin/env bash\n'
    printf 'exec %q -c %q "$@"\n' "$python" 'from forge_ci.clipboard import main; raise SystemExit(main())'
} > "$temporary"
chmod 755 "$temporary"
mv -f -- "$temporary" "$destination"
printf 'Installed %s\n' "$destination"
printf 'Ensure ~/.local/bin is on PATH; run hash -r or reconnect.\n'
"$destination" --doctor
