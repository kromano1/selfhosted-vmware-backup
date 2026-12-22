#!/usr/bin/env bash
# Publishes a release that backup servers will offer to install. Run it on your own computer, not on the backup server.
#
#   ./deploy/release.sh setup    once: make a signing key and record its public half
#   ./deploy/release.sh          sign and publish the version in pyproject.toml
#
# Needs git, ssh-keygen and the GitHub CLI (gh, signed in). On Windows, run it in Git Bash.
set -euo pipefail
cd "$(dirname "$0")/.."
key=${RELEASE_KEY:-$HOME/.ssh/vmbackup-release}
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }

if [[ "${1:-}" == setup ]]; then
  [[ -f "$key" ]] || { echo "Choose a passphrase for the new signing key."; ssh-keygen -t ed25519 -C "release signing" -f "$key"; }
  pub=$(cut -d' ' -f1,2 "$key.pub")
  printf '# SSH public keys that may sign releases. deploy/release.sh setup writes yours here.\nowner namespaces="git" %s\n' "$pub" >deploy/release-signers
  echo "Wrote deploy/release-signers. Commit and push it."
  echo "On a server that is already installed, run:"
  echo "  sudo vmbackup-update trust '$pub'"
  exit
fi

[[ -f "$key" ]] || die "no signing key yet. Run: ./deploy/release.sh setup"
[[ -z "$(git status --porcelain)" ]] || die "commit or discard your changes first"
git fetch -q --tags origin main
commit=$(git rev-parse HEAD)
[[ "$commit" == "$(git rev-parse origin/main)" ]] || die "this copy is not the same as main on GitHub. Pull or push first"
version=$(sed -n 's/^version = "\(.*\)"$/\1/p' pyproject.toml)
tag=v$version
git rev-parse -q --verify "refs/tags/$tag" >/dev/null && die "$tag is already released. Raise the version in pyproject.toml first"
grep -q "^## $version\$" CHANGELOG.md || die "CHANGELOG.md has no part for $version"

run=$(gh run list --workflow ci.yml --commit "$commit" --event push --json databaseId,conclusion --jq '[.[]|select(.conclusion=="success")][0].databaseId // empty')
[[ -n "$run" ]] || die "the checks on GitHub have not passed for this commit"

last=$(git describe --tags --abbrev=0 --match 'v*' 2>/dev/null || true)
echo "Everything in $tag${last:+ since $last}:"
git log --oneline ${last:+"$last.."}HEAD
echo
git diff --stat ${last:+"$last"} HEAD 2>/dev/null | tail -1
read -rp "Do you recognise all of these, and want to publish them? Type yes: " answer
[[ "$answer" == yes ]] || die "nothing was published"

out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT
gh run download "$run" -n windows-app -D "$out"
(cd "$out" && sha256sum --text VMwareBackup.exe | sed 's/^\\//; s/ [ *]/  /' >sums)
{
  echo "Version $version"
  echo
  sed 's/^/sha256 /' "$out/sums"
} >"$out/message"
git -c gpg.format=ssh -c user.signingkey="$key" tag -s "$tag" -F "$out/message" "$commit"
git push origin "refs/tags/$tag"
awk -v v="## $version" '$0==v{on=1;next} /^## /{on=0} on' CHANGELOG.md >"$out/notes"
gh release create "$tag" "$out/VMwareBackup.exe" --verify-tag --title "Version $version" --notes-file "$out/notes"
echo "Published. Servers will offer it within a day, or at once with Check now."
