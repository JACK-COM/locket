#!/usr/bin/env bash
# Release Locket: test, stamp the version, tag, push, and move the Homebrew
# formula to the new tarball. Run from anywhere:  scripts/release.sh 0.1.3
#
# The tap is a sibling checkout (../homebrew-panoply) unless PANOPLY_TAP names it.
# Every step stops the release on failure; a tarball that cannot be fetched, or a
# hash that is not 64 hex characters, never reaches the formula.
# A failure after the tag is pushed leaves the release tagged and the formula
# unmoved: fix the cause, then set the formula's url and sha256 by hand.
set -euo pipefail

version="${1:-}"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "usage: $0 X.Y.Z" >&2; exit 2; }

repo="$(cd "$(dirname "$0")/.." && pwd)"
tap="${PANOPLY_TAP:-$repo/../homebrew-panoply}"
formula="$tap/Formula/locket.rb"
src="$repo/src/locket"
[[ -f "$formula" ]] || { echo "no formula at $formula; set PANOPLY_TAP" >&2; exit 1; }

for r in "$repo" "$tap"; do
  [[ -z "$(git -C "$r" status --porcelain)" ]] || { echo "$r has uncommitted changes" >&2; exit 1; }
  [[ "$(git -C "$r" branch --show-current)" == main ]] || { echo "$r is not on main" >&2; exit 1; }
  git -C "$r" pull -q --ff-only
done
git -C "$repo" rev-parse -q --verify "refs/tags/v$version" >/dev/null && { echo "v$version is already tagged" >&2; exit 1; }

# A module past this many lines is a component that has not been named yet; split it
# before releasing. Every check runs before the stamp, so a refused release leaves the tree clean.
ceiling=800
over="$(find "$src" -name "*.py" -not -path "*/__pycache__/*" -exec wc -l {} + | awk -v c="$ceiling" '$2 != "total" && $1 > c {print "  " $2 ": " $1}')"
[[ -z "$over" ]] || { printf 'modules over %s lines:\n%s\n' "$ceiling" "$over" >&2; exit 1; }

# the panoply-lib copies, the type check, tests/ and the install smoke check
make -C "$repo" test

# The GitHub release's notes: the file NOTES names, or the draft from the commits since
# the last tag. A range holding only version stamps drafts nothing and stops here.
notes="$(mktemp)"; tarball=""; trap 'rm -f "$notes" "$tarball"' EXIT
if [[ -n "${NOTES:-}" ]]; then cp "$NOTES" "$notes"; else "$repo/../panoply-lib/release-notes.sh" draft "$repo" > "$notes"; fi
[[ -n "$(tr -d '[:space:]' < "$notes")" ]] || { echo "no release notes since the last tag; pass NOTES=<file>" >&2; exit 1; }

sed -i.bak -E "s/^__version__ = \"[^\"]+\"/__version__ = \"$version\"/" "$src/locket.py" && rm "$src/locket.py.bak"
[[ "$(python3 "$src/locket.py" --version)" == *"$version"* ]] || {
  git -C "$repo" checkout -- src/locket/locket.py; echo "could not stamp the version" >&2; exit 1; }

git -C "$repo" commit -qam "$version"
git -C "$repo" tag -a "v$version" -m "$version"
git -C "$repo" push -q origin main "v$version"

# LOCKET_RELEASE_BASE lets a dry run fetch from a local directory instead of GitHub
url="${LOCKET_RELEASE_BASE:-https://github.com/JACK-COM/locket/archive/refs/tags}/v$version.tar.gz"
tarball="$(mktemp)"
curl -fsSL -o "$tarball" "$url"
sha="$(shasum -a 256 "$tarball" | cut -d' ' -f1)"
[[ "$sha" =~ ^[0-9a-f]{64}$ ]] || { echo "bad sha256 for $url" >&2; exit 1; }

sed -i.bak -E "s|^  url \".*\"|  url \"$url\"|; s|^  sha256 \".*\"|  sha256 \"$sha\"|" "$formula" && rm "$formula.bak"
grep -q "v$version.tar.gz" "$formula" && grep -q "$sha" "$formula" || { echo "formula not updated" >&2; exit 1; }
git -C "$tap" commit -qam "feat: updates Locket to $version

- Points the formula at the v$version tarball"
git -C "$tap" push -q origin main
"$repo/../panoply-lib/release-notes.sh" publish "$repo" "$version" "$notes" ||
  echo "no GitHub release made; run ../panoply-lib/release-notes.sh publish $repo $version" >&2

echo "released $version ($sha)"
echo "upgrade:  brew update && brew upgrade locket"
# Names each guide page this release moved past; it warns and never blocks
[[ -x "$tap/scripts/guides-behind.sh" ]] && "$tap/scripts/guides-behind.sh" locket "$version" || true
