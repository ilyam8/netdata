#!/bin/sh
# Runs only in a disposable FreeBSD guest. Secrets are created in a guest tmpfs.
set -eu
export PATH=/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:/usr/local/bin
export LC_ALL=C
trap 'rc=$?; if [ "$rc" -ne 0 ]; then printf "NETDATA_FREEBSD_ERROR guest in %s status=%s\n" "$PWD" "$rc" >&2; fi' EXIT
printf '%s\n' '+ configure signed quarterly ports and install guest tools' >&2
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
printf 'NETDATA_FREEBSD_TOOLS %s pkg=%s\n' "$(freebsd-version -u)" "$(pkg-static -v)"
printf '%s\n' '+ mount -t tmpfs -o size=2m tmpfs /var/run/trial-keys' >&2
mkdir -m 700 /var/run/trial-keys
mount -t tmpfs -o size=2m tmpfs /var/run/trial-keys
chmod 700 /var/run/trial-keys
printf '%s\n' '+ python3.12 -B packaging/freebsd/lab/sign.py' >&2
python3.12 -B packaging/freebsd/lab/sign.py
printf '%s\n' '+ umount /var/run/trial-keys' >&2
umount /var/run/trial-keys
