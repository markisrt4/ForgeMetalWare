#!/usr/bin/env bash
# Publish one guarded DevCore copy. Never update, repair or replace a release.
set -euo pipefail
source development/release_api.sh
[[ "$GH_REPO" =~ ^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$ ]]
[[ "$REVISION" =~ ^[0-9a-f]{40}$ && "$REVISION" == "$GITHUB_SHA" ]]
version=$(python3 -I -c 'import tomllib; print(tomllib.load(open("pyproject.toml","rb"))["project"]["version"])')
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
tag="v$version"
wheel="forge_ci-$version-py3-none-any.whl"
target=()
case "${1:?Expected private or public}" in
    private)
        test "$GH_REPO" = "$GITHUB_REPOSITORY"
        target=(--target "$REVISION")
        notes="Validated wheel built from $REVISION."
        ;;
    public)
        test "$GH_REPO" != "$GITHUB_REPOSITORY"
        notes="Validated private source revision $REVISION."
        ;;
    *) exit 2 ;;
esac
cd dist
sha256sum --strict -c SHA256SUMS
# A failed read must never be interpreted as permission to create a release.
matches=$(gh api --paginate --slurp "repos/$GH_REPO/releases?per_page=100" |
    jq -er --arg tag "$tag" '[.[][] | select(.tag_name == $tag)] | length')
if [[ "$matches" == 0 ]]; then
    refs=$(retry_gh_read api "repos/$GH_REPO/git/matching-refs/tags/$tag")
    jq -e 'length == 0' <<< "$refs" >/dev/null
    gh release create "$tag" "$wheel" bootstrap_quality.sh SHA256SUMS \
        "${target[@]}" --title "ForgeMetalWare $version" --notes "$notes"
else
    test "$matches" = 1
fi
release=$(retry_gh_read api "repos/$GH_REPO/releases/tags/$tag")
jq -e --arg tag "$tag" --arg notes "$notes" '
    .tag_name == $tag and (.body | contains($notes))
' <<< "$release" >/dev/null
if [[ "$1" == private ]]; then
    actual=$(retry_gh_read api "repos/$GH_REPO/commits/tags/$tag" --jq .sha)
    test "$actual" = "$REVISION"
fi
verify_release_copy . "$release" "$wheel"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
for asset in "$wheel" bootstrap_quality.sh SHA256SUMS; do
    gh release download "$tag" --pattern "$asset" --dir "$work"
    cmp "$asset" "$work/$asset"
done
verify_release_copy "$work" "$release" "$wheel"
printf 'Verified %s distribution: %s\n' "$1" "$tag" >> "$GITHUB_STEP_SUMMARY"
