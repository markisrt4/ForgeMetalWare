#!/usr/bin/env bash
# Bound individual GitHub reads so transient API failures cannot block rollout indefinitely.
retry_gh_read() {
    local attempt
    for attempt in 1 2 3 4; do
        if timeout 20s gh "$@"; then
            return 0
        fi
        if (( attempt < 4 )); then
            sleep "$((2 ** (attempt - 1)))"
        fi
    done
    return 1
}

# Require the exact stable release, payload names and provider digests before use.
verify_release_copy() {
    local directory=$1 release=$2 wheel=$3 asset digest
    jq -e --arg wheel "$wheel" '
        .draft == false and .prerelease == false and .published_at != null and
        ([.assets[].name] | sort) == ([$wheel, "bootstrap_quality.sh", "SHA256SUMS"] | sort)
    ' <<< "$release" >/dev/null
    for asset in "$wheel" bootstrap_quality.sh SHA256SUMS; do
        [[ -f "$directory/$asset" && ! -L "$directory/$asset" ]]
        digest=$(sha256sum "$directory/$asset" | cut -d ' ' -f1)
        jq -e --arg asset "$asset" --arg digest "sha256:$digest" '
            [.assets[] | select(.name == $asset and .state == "uploaded") | .digest] == [$digest]
        ' <<< "$release" >/dev/null
    done
}
