#!/usr/bin/env bash
#
# deploy-frontend.sh — publish the web app with a cache-busting stamp.
#
# WHY THIS EXISTS
# The app has no build step: GeoCrop.html loads app.js as an ES module and the
# browser follows its relative imports. app.js carried a ?v= cache-buster but
# `import ... from './local-layers.js'` did not, so after a deploy the browser
# re-fetched app.js and kept serving the OLD modules around it — fixes appeared
# not to have shipped at all. New files were also easy to miss when copying by
# hand, and a missing module breaks the whole import graph.
#
# This copies the app, stamps every relative import with a version derived from
# the file contents, and (optionally) rsyncs the result. Because the stamp is a
# content hash, an unchanged release reuses the same URLs and stays cached,
# while any real change gets a URL the browser has never seen.
#
# Usage:
#   ./scripts/deploy-frontend.sh                          # build ./frontend/dist
#   ./scripts/deploy-frontend.sh user@host:/your/path/geocrop/frontend/dist
#
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$REPO_ROOT/frontend/app"
TARGET="${1:-}"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

[ -d "$SRC" ] || { echo "error: $SRC not found" >&2; exit 1; }

# ── Stage a copy ─────────────────────────────────────────────────────────────
cp -r "$SRC/." "$STAGE/"

# mktemp -d creates the staging directory mode 0700. Without this, `rsync -a`
# faithfully copies that mode onto the web root and nginx — running as
# www-data — can no longer traverse it, so every page 404s with
# "stat() failed (13: Permission denied)" in the error log. Files must be
# world-readable and directories world-traversable to be served.
chmod -R u=rwX,go=rX "$STAGE"

# ── Version = hash of all JS/CSS/HTML content ────────────────────────────────
STAMP="$(find "$STAGE" -type f \( -name '*.js' -o -name '*.css' -o -name '*.html' \) \
          -exec cat {} + | sha1sum | cut -c1-10)"
echo "version stamp: $STAMP"

# ── Stamp relative module imports ────────────────────────────────────────────
# Matches:  from './x.js'   from '../a/x.js'   import './x.js'
# Leaves alone anything that already carries a query string.
mapfile -t JS_FILES < <(find "$STAGE" -type f -name '*.js' -not -path '*/vendor/*')
for f in "${JS_FILES[@]}"; do
  # '~' as the delimiter: the pattern itself contains '|' for the alternation.
  sed -i -E "s~(from|import)([[:space:]]+)'(\.{1,2}/[^']*\.js)'~\1\2'\3?v=$STAMP'~g" "$f"
done

# ── Stamp <script src> in HTML, replacing any existing ?v= ───────────────────
mapfile -t HTML_FILES < <(find "$STAGE" -type f -name '*.html')
for f in "${HTML_FILES[@]}"; do
  sed -i -E "s|(src=\"[^\"]*\.js)(\?v=[^\"]*)?\"|\1?v=$STAMP\"|g" "$f"
  sed -i -E "s|(href=\"[^\"]*\.css)(\?v=[^\"]*)?\"|\1?v=$STAMP\"|g" "$f"
done

STAMPED=$(grep -rl "?v=$STAMP" "$STAGE" --include='*.js' --include='*.html' | wc -l)
echo "stamped $STAMPED file(s)"

# ── Build marker ─────────────────────────────────────────────────────────────
# Printed to the browser console on load. If this does not match the stamp
# above, the browser is running an older copy — which is the first thing to
# check when a change "did not take effect".
cat >> "$STAGE/src/js/app.js" <<MARKER

console.info('GeoCrop build $STAMP');
MARKER

# ── Publish ──────────────────────────────────────────────────────────────────
# download/ holds the published APK and IPA. Those are release artifacts built
# by CI and uploaded separately, so a code deploy must neither overwrite nor
# (with --delete) remove them.
RSYNC_EXCLUDES=(--exclude 'download/' --chmod=D755,F644)

if [ -z "$TARGET" ]; then
  DEST="$REPO_ROOT/frontend/dist"
  mkdir -p "$DEST"
  rsync -a --delete "${RSYNC_EXCLUDES[@]}" "$STAGE/" "$DEST/"
  echo "built -> $DEST"
else
  # --delete so files removed from the repo do not linger on the server.
  rsync -az --delete "${RSYNC_EXCLUDES[@]}" "$STAGE/" "$TARGET/"
  echo "deployed -> $TARGET"
fi

echo
echo "Every module URL changed, so browsers cannot serve a stale module graph."
