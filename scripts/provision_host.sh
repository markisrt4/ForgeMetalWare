#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Explicit host provisioning; never invoked by read-only validation.
set -euo pipefail

network=0
gui=0
ssh=0
keychain=0
for arg in "$@"; do
    case "$arg" in
        --network) network=1 ;;
        --ssh) ssh=1 ;;
        --keychain) ssh=1; keychain=1 ;;
        --gui) gui=1 ;;
        *) echo "Usage: bash scripts/provision_host.sh [--network] [--gui] [--ssh] [--keychain]" >&2; exit 2 ;;
    esac
done

if [[ -n "${TERMUX_VERSION:-}" || "${PREFIX:-}" == */com.termux/files/usr ]]; then
    packages=(python curl git jq termux-api)
    if (( network )); then packages+=(iputils dnsutils nmap); fi
    if (( ssh )); then packages+=(openssh); fi
    if (( keychain )); then
        apt-cache show keychain >/dev/null || { echo "Keychain unavailable" >&2; exit 1; }
        packages+=(keychain)
    fi
    missing=()
    for package in "${packages[@]}"; do
        if ! dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -qx 'install ok installed'; then
            missing+=("$package")
        fi
    done
    if (( ${#missing[@]} )); then
        pkg install -y "${missing[@]}"
    fi
    if (( gui )); then
        echo "GUI provisioning requires a separately configured Termux X11 environment."
    fi
    command -v termux-clipboard-set >/dev/null
else
    if [[ ! -r /etc/os-release ]]; then
        echo "Unsupported host distribution" >&2; exit 1
    fi
    . /etc/os-release
    case "$ID" in
        debian|ubuntu) ;;
        *) echo "Unsupported host distribution: $ID" >&2; exit 1 ;;
    esac
    packages=(python3 python3-venv python-is-python3 curl git jq)
    if [[ -n "${WAYLAND_DISPLAY:-}" ]]; then packages+=(wl-clipboard); fi
    if [[ -n "${DISPLAY:-}" ]]; then packages+=(xclip); fi
    if (( gui )); then packages+=(xvfb xauth); fi
    if (( network )); then packages+=(iputils-ping dnsutils nmap iproute2); fi
    if (( ssh )); then packages+=(openssh-client); fi
    if (( keychain )); then packages+=(keychain); fi
    missing=()
    for package in "${packages[@]}"; do
        if ! dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -qx 'install ok installed'; then
            missing+=("$package")
        fi
    done
    if (( ${#missing[@]} )); then
        elevate=()
        if (( EUID != 0 )); then elevate=(sudo); fi
        "${elevate[@]}" apt-get update
        if (( keychain )); then apt-cache show keychain >/dev/null; fi
        "${elevate[@]}" apt-get install -y "${missing[@]}"
    fi
    if (( gui )); then command -v xvfb-run; command -v xauth; fi
fi
if (( ssh )); then command -v ssh; command -v ssh-add; fi
if (( keychain )); then command -v keychain; fi
command -v python
command -v curl
command -v jq
if (( network )); then
    command -v ping
    command -v dig
    command -v nmap
fi
echo "Host prerequisites available. Run repository bootstrap to register Forge commands."
