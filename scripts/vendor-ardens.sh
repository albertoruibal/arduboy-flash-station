#!/usr/bin/env bash
set -euo pipefail

VERSION="v0.25.12"
SHA256="8be4a67698ce8f71b179de59428201816513c2098617c2d41778e68406c62b3a"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TARGET="$ROOT/web/vendor/ardens"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

curl -fsSL -o "$TMP/ardens.zip" \
  "https://github.com/tiberiusbrown/Ardens/releases/download/$VERSION/Ardens_web_wasm.zip"
echo "$SHA256  $TMP/ardens.zip" | sha256sum -c -
unzip -q "$TMP/ardens.zip" -d "$TMP/out"

mkdir -p "$TARGET"
install -m 0644 "$TMP/out/ArdensPlayer.js" "$TARGET/ArdensPlayer.js"
install -m 0644 "$TMP/out/ArdensPlayer.wasm" "$TARGET/ArdensPlayer.wasm"
curl -fsSL -o "$TARGET/LICENSE" \
  "https://raw.githubusercontent.com/tiberiusbrown/Ardens/$VERSION/LICENSE.txt"
printf '%s\n%s\n' "$VERSION" "$SHA256" > "$TARGET/VERSION"

echo "Vendored Ardens $VERSION into $TARGET"
