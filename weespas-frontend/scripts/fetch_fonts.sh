#!/usr/bin/env bash
#
# Fetch the application's two web fonts into public/fonts/ so they are SELF-HOSTED:
#
#   Nunito             400 500 600 700 800   headings and body          (--font-heading, --font-body)
#   Plus Jakarta Sans  700 800               the "weespas" wordmark only (--font-logo)
#
# Why (UX sweep F-06, 2026-12-22): index.html loaded both from fonts.googleapis.com / fonts.gstatic.com with
# `display=optional`. Every visit told a third party the visitor's address and the page; and a visitor whose network
# is slow or filtered got NEITHER font — headings, body and the wordmark all fell back to the system face. With the
# files under public/fonts/ the build serves them from the application's own origin (vite.config.ts: when
# public/fonts/fonts.css exists the Google <link>s are not emitted, and the policy's font-src is 'self').
#
# What it does:
#   1. asks Google Fonts' CSS API for the two families (a current-browser User-Agent, so the answer names .woff2);
#   2. keeps the `latin` and `latin-ext` subsets (the application's languages: English, Kiswahili);
#   3. downloads each .woff2 into public/fonts/ (one file per distinct source — Nunito is a variable font, one file
#      serves all five weights) and writes public/fonts/fonts.css — the same @font-face rules with local URLs and
#      `font-display: optional`, as index.html had it (round 5, 2026-12-20: with `swap` the late font re-flowed the
#      navbar and the storefront — e2e/storefront-defects.e2e.cjs D6 / D7). Self-hosted and preloaded by the build,
#      the font is there for the first paint, so `optional` now means "used", not "skipped";
#   4. PINS what it fetched: public/fonts/fonts.lock holds one "<sha256>  <file>  <source url>" line per file. With a
#      lock present, a re-run VERIFIES every file against it and refuses a file whose content changed
#      (--update-lock accepts a new upstream version on purpose).
#
# This repository's machines have no route out, so the lock could not be created here: the FIRST run on a machine
# with network creates it — commit public/fonts/ (the .woff2 files, fonts.css, fonts.lock, OFL-*.txt) together.
#
# Licence: both families are under the SIL Open Font License 1.1, which requires the licence text to travel with
# the fonts. The script downloads each family's OFL.txt into public/fonts/ (OFL-Nunito.txt,
# OFL-PlusJakartaSans.txt) from the google/fonts repository; keep them beside the files.
#
# Not done here (the numbers could not be verified offline, and a guessed override is worse than none):
# metric-matched fallback faces (`size-adjust`, `ascent-override`, `descent-override`, `line-gap-override` for
# Nunito and for Plus Jakarta Sans against the system fallback). With them `font-display` can become `swap` without
# the re-flow that made round 5 choose `optional`. To add them: read unitsPerEm / hhea ascender / descender / lineGap
# and the average advance from the downloaded files (e.g. `fonttools ttx -t head -t hhea -t OS/2`), and write the
# `@font-face { font-family: 'Nunito Fallback'; src: local('Arial'); … }` rules into src/styles/typography.css.
#
# Requires: curl, sha256sum, an internet connection. No keys, no accounts.
#   scripts/fetch_fonts.sh [--update-lock]

set -euo pipefail
cd "$(dirname "$0")/.."

OUT_DIR="public/fonts"
LOCK="$OUT_DIR/fonts.lock"
CSS_URL="https://fonts.googleapis.com/css2?family=Nunito:wght@400;500;600;700;800&family=Plus+Jakarta+Sans:wght@700;800&display=swap"
# A current Chromium: the CSS API answers with woff2 and unicode-range subsets for it.
UA="Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
KEEP_SUBSETS="latin latin-ext"
OFL_NUNITO="https://raw.githubusercontent.com/google/fonts/main/ofl/nunito/OFL.txt"
OFL_JAKARTA="https://raw.githubusercontent.com/google/fonts/main/ofl/plusjakartasans/OFL.txt"

update_lock=0
[[ "${1:-}" == "--update-lock" ]] && update_lock=1

mkdir -p "$OUT_DIR"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT

echo "fetching the stylesheet…"
curl -fsSL --max-time 60 -A "$UA" "$CSS_URL" -o "$tmp/google.css"
grep -q "format('woff2')" "$tmp/google.css" || { echo "the CSS API did not answer with woff2 sources" >&2; exit 1; }

# Split the stylesheet into its "/* subset */ @font-face { … }" blocks; keep the wanted subsets; download each file
# under a name that says what it is; write the local rule.
: > "$tmp/fonts.css"
: > "$tmp/lock"
awk -v keep="$KEEP_SUBSETS" '
  /^\/\* / { subset = $2 }
  /@font-face/ { block = ""; inblock = 1 }
  inblock { block = block $0 "\n" }
  /^}/ && inblock {
    inblock = 0
    n = split(keep, wanted, " ")
    for (i = 1; i <= n; i++) if (wanted[i] == subset) { printf "%s\t%s", subset, block; printf "\0" }
  }' "$tmp/google.css" > "$tmp/blocks"

count=0
while IFS= read -r -d '' entry; do
  subset="${entry%%$'\t'*}"
  block="${entry#*$'\t'}"
  family="$(printf '%s' "$block" | sed -n "s/.*font-family: '\([^']*\)'.*/\1/p" | head -1)"
  weight="$(printf '%s' "$block" | sed -n 's/.*font-weight: \([0-9 ]*\);.*/\1/p' | head -1 | tr ' ' '-')"
  style="$(printf '%s' "$block" | sed -n 's/.*font-style: \([a-z]*\);.*/\1/p' | head -1)"
  url="$(printf '%s' "$block" | sed -n "s/.*url(\(https:[^)]*\)) format('woff2').*/\1/p" | head -1)"
  [[ -n "$family" && -n "$weight" && -n "$url" ]] || { echo "could not read a @font-face block of subset $subset" >&2; exit 1; }
  # one local file per distinct source URL (a variable font answers several weights with the same file)
  file="$(printf '%s' "$family" | tr -d ' ')-${subset}-$(basename "$url")"
  if [[ ! -f "$tmp/$file" ]]; then
    curl -fsSL --max-time 120 "$url" -o "$tmp/$file"
    sum="$(sha256sum "$tmp/$file" | cut -d' ' -f1)"
    printf '%s  %s  %s\n' "$sum" "$file" "$url" >> "$tmp/lock"
  fi
  printf '/* %s */\n' "$subset" >> "$tmp/fonts.css"
  printf '%s' "$block" \
    | sed "s#url(https:[^)]*) format('woff2')#url('/fonts/$file') format('woff2')#" \
    | sed 's/font-display: [a-z]*;/font-display: optional;/' >> "$tmp/fonts.css"
  count=$((count + 1))
done < "$tmp/blocks"
[[ "$count" -gt 0 ]] || { echo "no @font-face block of the wanted subsets ($KEEP_SUBSETS) in the stylesheet" >&2; exit 1; }

curl -fsSL --max-time 60 "$OFL_NUNITO" -o "$tmp/OFL-Nunito.txt"
curl -fsSL --max-time 60 "$OFL_JAKARTA" -o "$tmp/OFL-PlusJakartaSans.txt"
grep -q "SIL OPEN FONT LICENSE" "$tmp/OFL-Nunito.txt" && grep -q "SIL OPEN FONT LICENSE" "$tmp/OFL-PlusJakartaSans.txt" \
  || { echo "a licence file is not the SIL Open Font License text" >&2; exit 1; }

# Verify against the pin, or create it.
if [[ -f "$LOCK" && "$update_lock" -eq 0 ]]; then
  if ! diff <(sort "$LOCK" | awk '{print $1, $2}') <(sort "$tmp/lock" | awk '{print $1, $2}') >/dev/null; then
    echo "REFUSED: the downloaded fonts differ from $LOCK (file set or content)." >&2
    diff <(sort "$LOCK" | awk '{print $1, $2}') <(sort "$tmp/lock" | awk '{print $1, $2}') >&2 || true
    echo "If a new upstream version is intended, re-run with --update-lock and review the change." >&2
    exit 1
  fi
  echo "verified $(wc -l < "$tmp/lock") files against $LOCK"
else
  cp "$tmp/lock" "$LOCK"
  echo "pinned $(wc -l < "$tmp/lock") files in $LOCK — commit it with the fonts"
fi

cp "$tmp"/*.woff2 "$OUT_DIR"/
{
  echo "/* Generated by scripts/fetch_fonts.sh — do not edit. Nunito and Plus Jakarta Sans, self-hosted (SIL OFL 1.1:"
  echo "   OFL-Nunito.txt, OFL-PlusJakartaSans.txt beside this file). Pinned in fonts.lock. */"
  cat "$tmp/fonts.css"
} > "$OUT_DIR/fonts.css"
cp "$tmp/OFL-Nunito.txt" "$tmp/OFL-PlusJakartaSans.txt" "$OUT_DIR"/
echo "done: $OUT_DIR/ ($(ls "$OUT_DIR"/*.woff2 | wc -l) woff2 files for $count rules, fonts.css, fonts.lock, two licence files). Build again: the Google <link>s are no longer emitted."
