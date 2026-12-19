#!/usr/bin/env bash
# Execute the lab against the same pinned cloud image and first-boot logic as the builder.
set -Eeuo pipefail
trap 'rc=$?; printf "Publication guest failed in %s at line %s (status %s)\n" "$PWD" "$LINENO" "$rc" >&2; exit "$rc"' ERR
builder=packaging/freebsd
tmp=$(mktemp -d "$RUNNER_TEMP/nd-signer.XXXXXX")
image=FreeBSD-15.1-RELEASE-amd64-BASIC-CLOUDINIT-zfs.qcow2
url="https://download.freebsd.org/releases/VM-IMAGES/15.1-RELEASE/amd64/Latest/$image.xz"
printf '+ fetch %q and check image digest\n' "$url" >&2
curl -fsSL --retry 3 --max-time 420 "$url" -o "$tmp/$image.xz"
printf '%s  %s\n' 4159e137d4a78f46b62d3523edd9a4dc79fd0cdcf17e34e531342f52333f4131 "$tmp/$image.xz" | sha256sum --check
xz -d "$tmp/$image.xz"
qemu-img resize "$tmp/$image" 16G
printf '%s\n' '+ prepare cloud-init and read-only input disk' >&2
mkdir "$tmp/seed" "$tmp/tree"
cp "$builder/user-data" "$tmp/seed/"
printf 'instance-id: freebsd-lab\nlocal-hostname: freebsd-lab\n' > "$tmp/seed/meta-data"
genisoimage -quiet -rock -joliet -V cidata -o "$tmp/seed.iso" "$tmp/seed"
git archive HEAD packaging/release_info.py packaging/freebsd packaging/opnsense | tar -xf - -C "$tmp/tree"
cp "$builder/lab/guest.sh" "$tmp/tree/$builder/guest.sh"
tar -cf "$tmp/input.tar" input framework -C "$tmp/tree" packaging
truncate -s 650M "$tmp/output.tar"
vm=(qemu-system-x86_64 -accel kvm -cpu host -smp 4 -m 8192
    -display none -serial stdio -monitor none
    -drive "if=virtio,file=$tmp/$image,format=qcow2,discard=unmap"
    -drive "if=virtio,file=$tmp/input.tar,format=raw,readonly=on"
    -drive "if=virtio,file=$tmp/output.tar,format=raw"
    -cdrom "$tmp/seed.iso" -nic 'user,model=virtio-net-pci' -device virtio-rng-pci)
printf '%q ' "${vm[@]}" >&2
printf '\n' >&2
status=0
timeout -k 30s 18m "${vm[@]}" > "$tmp/serial" 2>&1 || status=$?
tr -d '\r' < "$tmp/serial" | grep -aE '^NETDATA_FREEBSD_|^pkg(-static)?:|^qemu-system|^make:|^Error:|^Stop in|^  File "/root/netdata|^ValueError|^Traceback|^subprocess.Called|^ModuleNotFound|^Publication failed|^Pair operation|^FileNotFound|^RuntimeError' | cut -c1-240 >&2 || :
if ((status != 0)); then exit "$status"; fi
if ! grep -aq 'NETDATA_FREEBSD_EXIT=0' "$tmp/serial"; then
    printf 'Guest did not confirm success in %s\n' "$PWD" >&2
    exit 1
fi
printf '%s\n' '+ verify exported object allowlist and signed deployment plan' >&2
python3 -B "$builder/lab/readback.py" "$tmp/output.tar"
