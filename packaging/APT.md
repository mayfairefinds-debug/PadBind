# Publishing PadBind for plain apt install

The Git repo holds source. An APT repository is a separate HTTPS directory
that serves package indexes, packages and a signed release. Use a signing key
you control; never publish or commit its private half.

1. Build a .deb with `./packaging/build-deb.sh`.
2. On the release host, install `dpkg-dev` and `gnupg` and run
   `./packaging/build-apt-repo.sh /path/to/new-empty-directory YOUR_FULL_KEY_FINGERPRINT dist/padbind_0.11.1_all.deb`.
3. Publish the signed directory as a unit at a stable HTTPS URL (for example,
   a dedicated GitHub Pages path). Verify downloaded files before announcing it.
   Publish the signing fingerprint through an independently trusted channel.

After validating the fingerprint, users install the exported public keyring
as `/etc/apt/keyrings/padbind-archive-keyring.gpg`, readable by APT, and add this
line to `/etc/apt/sources.list.d/padbind.list` with the actual URL:

    deb [signed-by=/etc/apt/keyrings/padbind-archive-keyring.gpg] https://YOUR-APT-HOST/path/ ./

Then `sudo apt update && sudo apt install padbind`. Never use `trusted=yes`.
For each release, build and publish a newly signed directory with a higher
package version. Keep previous package files at their URLs during an update
so existing clients can still fetch packages from a recently cached index.
