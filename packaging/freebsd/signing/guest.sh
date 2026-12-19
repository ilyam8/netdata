#!/bin/sh
# Invoked by the builder's user-data. Install tools before the offline boot.
set -eu
export PATH=/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:/usr/local/bin
export LC_ALL=C
trap 'rc=$?; if [ "$rc" -ne 0 ]; then printf "NETDATA_FREEBSD_ERROR guest in %s status=%s\n" "$PWD" "$rc" >&2; fi' EXIT

if [ ! -f .prepared ]; then
    printf '%s\n' '+ bootstrap pkg and install python312 and zstd from signed quarterly packages' >&2
    mkdir repos
    cat >repos/quarterly.conf <<'EOF'
FreeBSDQuarterly: {
  url: "pkg+https://pkg.FreeBSD.org/${ABI}/quarterly",
  mirror_type: "srv",
  signature_type: "fingerprints",
  fingerprints: "/usr/share/keys/pkg"
}
EOF
    env ASSUME_ALWAYS_YES=yes REPOS_DIR="$PWD/repos" /usr/sbin/pkg bootstrap -y
    pkg-static -R "$PWD/repos" install -y -r FreeBSDQuarterly python312 zstd
    test "$(pkg-static -v)" = 2.9.2
    test ! -s /etc/rc.local
    printf '/bin/sh %s/packaging/freebsd/user-data resume\n' "$PWD" > /etc/rc.local
    touch .prepared
    printf 'NETDATA_FREEBSD_TOOLS %s pkg=%s\n' "$(freebsd-version -u)" "$(pkg-static -v)"
    exit 0
fi

printf '%s\n' '+ unpack the verified request and run the offline guest' >&2
mkdir request
tar -xf /dev/vtbd1 -C request
if [ -c /dev/vtbd3 ]; then
    printf '%s\n' '+ mount private tmpfs for the catalog key' >&2
    mkdir -m 700 /var/run/bsd-signing
    mount -t tmpfs -o size=2m tmpfs /var/run/bsd-signing
    chmod 700 /var/run/bsd-signing
    tar -xf /dev/vtbd3 -C /var/run/bsd-signing catalog.key
fi
python3.12 -B packaging/freebsd/signing/guest.py
if [ -c /dev/vtbd3 ]; then
    printf '%s\n' '+ unmount signing tmpfs' >&2
    umount /var/run/bsd-signing
fi
