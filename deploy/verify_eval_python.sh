#!/bin/sh
# Run unprivileged on the enrolled Noble evaluation VM before invoking its Python.
set -eu
export LC_ALL=C
umask 077
test "$(readlink -f /usr/bin/python3)" = /usr/bin/python3.12
package=python3.12-minimal
version=$(dpkg-query -W -f='${Version}' "$package")
arch=$(dpkg --print-architecture)
test "$arch" = amd64
lists=/var/lib/apt/lists/security.ubuntu.com_ubuntu_dists_noble-security
release=${lists}_InRelease
packages=${lists}_main_binary-amd64_Packages
gpgv --keyring /usr/share/keyrings/ubuntu-archive-keyring.gpg "$release" >/dev/null
grep -qx 'Origin: Ubuntu' "$release"
grep -qx 'Suite: noble-security' "$release"
grep -qx 'Codename: noble' "$release"
# Accept only a recent snapshot of the configured security suite.
issued=$(date -d "$(sed -n 's/^Date: //p' "$release")" +%s)
age=$(( $(date +%s) - issued ))
test "$age" -ge 0 && test "$age" -le 604800 || exit 1
index_sha=$(awk '/^SHA256:/{inside=1;next} /^[A-Za-z]/{inside=0} inside && $3=="main/binary-amd64/Packages"{print $1}' "$release")
test "$(sha256sum "$packages" | cut -d' ' -f1)" = "$index_sha"
digest=$(awk -v version="$version" 'BEGIN{RS="";FS="\n"}{
    pkg=ver=arch=sha="";
    for (i=1;i<=NF;i++) {
        if ($i ~ /^Package: /) pkg=substr($i,10);
        if ($i ~ /^Version: /) ver=substr($i,10);
        if ($i ~ /^Architecture: /) arch=substr($i,15);
        if ($i ~ /^SHA256: /) sha=substr($i,9)
    }
    if (pkg=="python3.12-minimal" && ver==version && arch=="amd64") print sha
}' "$packages")
test "${#digest}" = 64
test "$(findmnt -n -o FSTYPE --target /dev/shm)" = tmpfs
dir=$(mktemp -d /dev/shm/omc-eval-python.XXXXXXXX)
trap 'rm -rf -- "$dir"' EXIT
cd "$dir"
apt-get -o Acquire::Retries=1 -o Acquire::http::Timeout=12 -o APT::Get::AllowUnauthenticated=false download "$package=$version" >&2
set -- ./*.deb
test "$#" = 1 && test -f "$1"
test "$(sha256sum "$1" | cut -d' ' -f1)" = "$digest"
# Separate commands so a truncated archive cannot be mistaken for success.
dpkg-deb --fsys-tarfile "$1" > data.tar
tar -xOf data.tar ./usr/bin/python3.12 > archive-python
binary=$(sha256sum archive-python | cut -d' ' -f1)
test "$(sha256sum /usr/bin/python3 | cut -d' ' -f1)" = "$binary"
printf '%s %s %s\n' "$version" "$digest" "$binary"
