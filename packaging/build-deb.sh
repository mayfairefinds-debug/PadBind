#!/bin/sh
set -eu
src=$(CDPATH='' cd "$(dirname "$0")/.." && pwd)
out=${1:-"$src/dist"}
version=$(sed -n 's/^VERSION = "\([^"]*\)"$/\1/p' "$src/padbind.py")
test -n "$version"
stage=$(mktemp -d)
chmod 0755 "$stage"
trap 'rm -rf "$stage"' EXIT
mkdir -p "$out" "$stage/DEBIAN"
cat > "$stage/DEBIAN/control" <<CONTROL
Package: padbind
Version: $version
Section: games
Priority: optional
Architecture: all
Maintainer: PadBind Project
Depends: python3 (>= 3.9), python3-evdev, python3-tk
Recommends: acl
Description: Map USB controller buttons and axes to keyboard keys
 PadBind is a desktop controller mapper with profiles, live input display,
 and a Linux virtual keyboard. It can filter duplicate native inputs and
 pause key output while its editor has focus.
CONTROL
install -D -m 0644 "$src/padbind.py" "$stage/usr/lib/padbind/padbind.py"
install -D -m 0644 "$src/controller_catalog.py" "$stage/usr/lib/padbind/controller_catalog.py"
mkdir -p "$stage/usr/lib/padbind/controller-db"
find "$src/controller-db" -maxdepth 1 -type f -name '*.json' -exec install -m 0644 -t "$stage/usr/lib/padbind/controller-db" '{}' +
install -D -m 0755 "$src/packaging/padbind" "$stage/usr/bin/padbind"
install -D -m 0644 "$src/packaging/padbind.desktop" "$stage/usr/share/applications/padbind.desktop"
install -D -m 0644 "$src/packaging/padbind.svg" "$stage/usr/share/icons/hicolor/scalable/apps/padbind.svg"
install -D -m 0644 "$src/packaging/padbind.png" "$stage/usr/share/icons/hicolor/128x128/apps/padbind.png"
install -D -m 0644 "$src/README.md" "$stage/usr/share/doc/padbind/README.md"
dpkg-deb --root-owner-group --build "$stage" "$out/padbind_${version}_all.deb"
