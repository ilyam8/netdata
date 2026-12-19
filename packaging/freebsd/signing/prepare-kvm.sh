#!/usr/bin/env bash
# The QEMU package installation can change /dev/kvm ownership.
set -euo pipefail
trap 'rc=$?; printf "KVM setup failed in %s at line %s (status %s)\n" "$PWD" "$LINENO" "$rc" >&2; exit "$rc"' ERR
test -c /dev/kvm
printf '%s\n' '+ sudo apt-get -qq update' >&2
sudo apt-get -qq update
printf '%s\n' '+ sudo apt-get -qy install --no-install-recommends qemu-system-x86 qemu-utils genisoimage' >&2
sudo apt-get -qy install --no-install-recommends qemu-system-x86 qemu-utils genisoimage
printf '%s\n' '+ sudo udevadm settle' >&2
sudo udevadm settle
group=$(id -gn)
printf '+ sudo chgrp %q /dev/kvm\n' "$group" >&2
sudo chgrp "$group" /dev/kvm
printf '%s\n' '+ sudo chmod g+rw /dev/kvm' >&2
sudo chmod g+rw /dev/kvm
test -r /dev/kvm
test -w /dev/kvm
