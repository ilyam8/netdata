#!/usr/bin/env bash
# Run in the disposable Ubuntu runner's workspace after prepare.sh.
set -euo pipefail

tmp=$(mktemp -d "$RUNNER_TEMP/freebsd.XXXXXX")
image=FreeBSD-15.1-RELEASE-amd64-BASIC-CLOUDINIT-zfs.qcow2
release=https://download.freebsd.org/releases/VM-IMAGES/15.1-RELEASE/amd64/Latest
ports=55f1a4e580a762f9c68eaa6fd6ad8dccf708e9a5
cache=pilot/quarterly.tar
trap 'printf "Failed in %s at line %s (status %s)\n" "$PWD" "$LINENO" "$?" >&2' ERR

fetch() {
    local url=$1 file=$2 digest=$3
    printf 'Fetching %s\n' "$url"
    curl -q --proto '=https' --proto-redir '=https' --fail --location --silent --show-error \
        --retry 3 --connect-timeout 30 --max-time 360 -o "$file" "$url"
    printf '%s  %s\n' "$digest" "$file" | sha256sum --check --strict
}

fetch "https://codeload.github.com/freebsd/freebsd-ports/tar.gz/$ports" pilot/ports.tar.gz \
    34682425014d5c8176d802241f091ab9bb2c725ea581a690b5d22213dd9c69f1
fetch "$release/$image.xz" "$tmp/$image.xz" \
    4159e137d4a78f46b62d3523edd9a4dc79fd0cdcf17e34e531342f52333f4131
xz -d "$tmp/$image.xz"
qemu-img resize "$tmp/$image" 24G

mkdir "$tmp/seed"
cp packaging/freebsd-pilot/user-data "$tmp/seed/"
printf 'instance-id: pilot\nlocal-hostname: pilot\n' > "$tmp/seed/meta-data"
genisoimage -quiet -rock -joliet -V cidata -o "$tmp/seed.iso" "$tmp/seed"

inputs=(pilot/overlay pilot/distfiles pilot/source.txt pilot/ports.tar.gz
    packaging/freebsd-pilot/guest.sh packaging/freebsd-pilot/user-data)
if [[ -f $cache ]]; then
    echo 'Warm dependency cache'
    touch pilot/restore
    inputs+=(pilot/restore)
else
    echo 'Cold dependency cache'
    truncate -s 2304M "$cache"
fi
tar -cf "$tmp/input.tar" "${inputs[@]}"
df -h .
vm=(qemu-system-x86_64 -accel kvm -cpu host -smp 4 -m 10240
    -display none -serial stdio -monitor none
    -drive "if=virtio,file=$tmp/$image,format=qcow2,discard=unmap"
    -drive "if=virtio,file=$tmp/input.tar,format=raw,readonly=on"
    -drive "if=virtio,file=$cache,format=raw"
    -cdrom "$tmp/seed.iso" -nic user,model=virtio-net-pci -device virtio-rng-pci)
printf '%q ' "${vm[@]}"
printf '\n'
start=$SECONDS
timeout -k 30s 65m "${vm[@]}" > "$tmp/console.log" 2>&1 &
vm_pid=$!
while kill -0 "$vm_pid" 2>/dev/null; do
    df -Pk . | awk 'NR == 2 { print $4 }' >> "$tmp/available"
    printf 'guest_elapsed=%ss available_kib=%s\n' "$((SECONDS - start))" "$(tail -1 "$tmp/available")"
    if grep -q NETDATA_PILOT_START "$tmp/console.log"; then
        grep -aE "^\\+ |^NETDATA_PILOT_" "$tmp/console.log" | tail -1 | cut -c1-150 || :
    elif (( SECONDS - start > 360 )) && [[ $(ps -p "$vm_pid" -o comm=) == timeout ]]; then
        echo 'No first-boot signal in six minutes.' >&2
        kill -TERM "$vm_pid"
        break
    fi
    sleep 15
done
status=0
wait "$vm_pid" || status=$?
awk 'NR == 1 || $1 < min { min = $1 } END { print "runner_min_available_kib=" min }' "$tmp/available"
# Restrict public output to the trial and omit first-boot key generation.
tr -d '\r' < "$tmp/console.log" > "$tmp/serial"
if grep -q NETDATA_PILOT_START "$tmp/serial"; then
    sed -n '/NETDATA_PILOT_START/,/NETDATA_PILOT_EXIT=/p' "$tmp/serial" | tail -n 260 | cut -c1-260
else
    grep -Ei 'qemu-system|failed|error|panic|nuageinit|mountroot|timeout' "$tmp/serial" | tail -n 20 || :
fi
if (( status != 0 )); then
    printf 'QEMU in %s exited with status %s\n' "$PWD" "$status" >&2
    exit "$status"
fi
grep -qx 'NETDATA_PILOT_EXIT=0' "$tmp/serial"
