#!/bin/sh
# Build a flat signed APT directory. Do not put private keys in this directory.
set -eu
if [ "$#" -ne 3 ]; then
    echo 'Usage: build-apt-repo.sh OUTPUT_DIRECTORY SIGNING_KEY_FINGERPRINT PADBIND_DEB' >&2
    exit 2
fi
out=$1
key=$2
package=$3
version=$(dpkg-deb -f "$package" Version)
test "$(dpkg-deb -f "$package" Package)" = padbind
test "$(dpkg-deb -f "$package" Architecture)" = all
case "$version" in *[!0-9.]*|'') echo 'Expected a numeric PadBind release version' >&2; exit 2;; esac
mkdir -p "$out"
out=$(CDPATH='' cd "$out" && pwd)
if [ -n "$(ls -A "$out")" ]; then
    echo 'Use a new, empty output directory; publish it only after signing succeeds.' >&2
    exit 2
fi
install -m 0644 "$package" "$out/padbind_${version}_all.deb"
cd "$out"
dpkg-scanpackages . /dev/null > Packages
gzip -n -c Packages > Packages.gz
python3 - <<'PY' > Release
from email.utils import formatdate
from hashlib import sha256, sha512
from pathlib import Path

print("Origin: PadBind")
print("Label: PadBind")
print(f"Date: {formatdate(usegmt=True)}")
for algorithm in (sha256, sha512):
    print(algorithm().name.upper() + ":")
    for file in map(Path, ("Packages", "Packages.gz")):
        data = file.read_bytes()
        print(f" {algorithm(data).hexdigest()} {len(data)} {file}")
PY
gpg --batch --local-user "$key" --output InRelease --clearsign Release
gpg --batch --export "$key" > padbind-archive-keyring.gpg
test -s padbind-archive-keyring.gpg
gpgv --keyring "$out/padbind-archive-keyring.gpg" InRelease
