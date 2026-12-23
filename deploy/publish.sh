#!/usr/bin/env bash
# Publishes the version in pyproject.toml, if it is new. GitHub runs this on main after every check has passed (ci.yml).
# Needs: GH_TOKEN, GITHUB_REPOSITORY, and the tested Windows app at the path given.
#
# With a signing key in deploy/release-signers it does nothing: then only deploy/release.sh publishes.
set -euo pipefail
cd "$(dirname "$0")/.."
app=$(realpath "$1")
say() { printf '%s\n' "$*"; }

version=$(sed -n 's/^version = "\([0-9]*\.[0-9]*\.[0-9]*\)"$/\1/p' pyproject.toml)
[[ -n "$version" ]] || { say "pyproject.toml has no version"; exit 1; }
tag=v$version
if grep -q '^[^#]' deploy/release-signers; then say "Releases are signed by hand here. Run deploy/release.sh."; exit 0; fi
if git ls-remote --exit-code origin "refs/tags/$tag" >/dev/null; then say "$tag is already published"; exit 0; fi
awk -v v="## $version" '$0==v{on=1;next} /^## /{on=0} on' CHANGELOG.md >/tmp/notes
grep -q '[^[:space:]]' /tmp/notes || { say "CHANGELOG.md has no part for $version"; exit 1; }

export GIT_AUTHOR_NAME="github-actions[bot]" GIT_AUTHOR_EMAIL="41898282+github-actions[bot]@users.noreply.github.com"
export GIT_COMMITTER_NAME=$GIT_AUTHOR_NAME GIT_COMMITTER_EMAIL=$GIT_AUTHOR_EMAIL

# A server with a read-only deploy key can fetch git data but no release files. So the newest app is also kept under a
# reference of its own, which an ordinary clone does not download.
blob=$(git hash-object -w "$app")
tree=$(printf '100644 blob %s\tVMwareBackup.exe\n' "$blob" | git mktree)
git push -q --force origin "$(git commit-tree "$tree" -m "Windows app $version"):refs/app/windows"

printf 'Version %s\n\nsha256 %s  VMwareBackup.exe\n' "$version" "$(sha256sum <"$app" | cut -d' ' -f1)" >/tmp/message
git tag -a "$tag" -F /tmp/message
git push -q origin "refs/tags/$tag"
gh release create "$tag" "$app" --verify-tag --title "Version $version" --notes-file /tmp/notes
say "Published $tag"
