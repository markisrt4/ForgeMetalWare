# Shared storage lock. Open the existing inode without truncating it.
forge_storage_lock() {
    local mode=$1
    exec 8</var/lib/forge-ci-locks/storage.lock || return 1
    case "$mode" in
        shared) flock -s 8 ;;
        exclusive) flock -x 8 ;;
        try-exclusive) flock -xn 8 ;;
        *) return 2 ;;
    esac
}

# Acquire workload before storage; retain both descriptors until cleanup exits.
forge_workload_lock() {
    exec 7</var/lib/forge-ci-locks/workload.lock || return 1
    case "$1" in
        exclusive) flock -x 7 || return 1 ;;
        try-exclusive) flock -xn 7 || return 1 ;;
        *) return 2 ;;
    esac
    if [[ ! -d /var/lib/forge-ci-locks/admission ||
          -L /var/lib/forge-ci-locks/admission ||
          ! -r /var/lib/forge-ci-locks/admission ||
          ! -x /var/lib/forge-ci-locks/admission ||
          -e /var/lib/forge-ci-locks/admission/runner.pending ||
          -L /var/lib/forge-ci-locks/admission/runner.pending ||
          -L /var/lib/forge-ci-locks/admission/independent.pending ||
          -e /var/lib/forge-ci-locks/admission/independent.pending ]]; then
        echo "Workload admission requires offline reconciliation. Inspect pending markers and runner units." >&2
        ls -ld /var/lib/forge-ci-locks/admission{,/runner.pending,/independent.pending} >&2 || true
        df -h /srv/forge-ci >&2 || true
        exec 7<&-
        return 1
    fi
}
