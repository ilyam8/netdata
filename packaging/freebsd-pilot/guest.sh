#!/bin/sh
# Run as root inside a fresh FreeBSD 15.1 amd64 ZFS guest, from the checkout.
set -eu
export LC_ALL=C
export PATH=/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:/usr/local/bin
umask 022

release=15.1-RELEASE
agent_version=v2.13.0-609-nightly
package_version=2.13.0.609
ports_sha256=34682425014d5c8176d802241f091ab9bb2c725ea581a690b5d22213dd9c69f1
input="$(pwd -P)/pilot"
results="$input/results"
package_cache="$input/cache/quarterly"
work=/var/tmp/netdata-freebsd-pilot
log_dir="$work/logs"
conf="$work/etc"
hooks="$conf/poudriere.d/hooks"
repo="$work/poudriere/data/packages/pilot151-quarterly"
build_log="$work/poudriere/data/logs/bulk/pilot151-quarterly/build/logs/netdata-$package_version.log"
smoke=netdata-pilot-smoke
smoke_root="$work/smoke"

die() {
    printf '%s\n' "$*" >&2
    exit 1
}

show_command() {
    printf '+'
    for argument do
        # Single-quote each shell argument and encode any embedded quote.
        printf " '%s'" "$(printf '%s' "$argument" | sed "s/'/'\\\\''/g")"
    done
    printf '\n'
}

run() {
    step=$1
    shift
    show_command "$@" >&2
    started=$(date +%s)
    status=0
    "$@" > "$log_dir/$step.log" 2>&1 || status=$?
    finished=$(date +%s)
    printf '%s seconds=%s status=%s\n' "$step" "$((finished - started))" "$status" >> "$results/stages.log"
    tail -n 100 "$log_dir/$step.log" > "$results/$step.log"
    tail -n 25 "$log_dir/$step.log" >&2
    if [ "$status" -ne 0 ]; then
        printf '%s failed in %s with exit status %s\n' "$step" "$PWD" "$status" >&2
        exit "$status"
    fi
}

sample_capacity() {
    while [ ! -e "$work/stop-sampler" ]; do
        zpool list -Hp -o allocated,free "$pool" | awk -v epoch="$(date +%s)" '{ printf "%s %s %s ", epoch, $1, $2 }'
        sysctl -n vm.stats.vm.v_free_count
        sleep 5
    done
}

finish() {
    final_status=$?
    trap - EXIT
    set +e
    if [ -f "$build_log" ]; then
        tail -n 150 "$build_log" > "$results/port-build-tail.log"
        if [ "$final_status" -ne 0 ]; then
            tail -n 40 "$build_log" >&2
        fi
    fi
    if [ -n "${smoke_started:-}" ]; then
        jexec "$smoke" service netdata onestop >/dev/null 2>&1
        jail -r "$smoke"
    fi
    if [ -n "${repo_mounted:-}" ]; then
        umount "$smoke_root/pilot-repo"
    fi
    touch "$work/stop-sampler"
    wait "$sampler_pid"
    awk '
        NR == 2 { min_disk = $3; min_pages = $4 }
        NR > 1 {
            if ($2 > peak_used) { peak_used = $2 }
            if ($3 < min_disk) { min_disk = $3 }
            if ($4 < min_pages) { min_pages = $4 }
        }
        END {
            if (NR > 1)
                printf "sampled_peak_pool_used_bytes=%.0f sampled_min_pool_free_bytes=%.0f sampled_min_free_pages=%d\n",
                    peak_used, min_disk, min_pages
        }
    ' "$results/capacity.log" >> "$results/stages.log"
    printf 'total seconds=%s status=%s\n' "$(( $(date +%s) - guest_start ))" "$final_status" >> "$results/stages.log"
    cat "$results/stages.log" >&2
    exit "$final_status"
}

[ "$(id -u)" -eq 0 ] || die "Run this script as root inside the pilot guest."
os=$(freebsd-version -k)
case "$os:$(uname -m)" in
    "$release:amd64"|"$release"-p*:amd64) ;;
    *) die "Expected FreeBSD $release amd64. Found $os $(uname -m)." ;;
esac
pool=$(zpool list -H -o name)
case "$pool" in
    ''|*[!a-zA-Z0-9_.-]*) die "Expected one ZFS pool inside the pilot guest." ;;
esac
guest_start=$(date +%s)
mkdir "$work"
mkdir -p "$log_dir" "$hooks" "$work/distfiles/netdata" "$work/ports" "$results"
printf 'epoch pool_used_bytes pool_free_bytes free_vm_pages\n' > "$results/capacity.log"
: > "$results/stages.log"
sample_capacity >> "$results/capacity.log" &
sampler_pid=$!
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
{
    freebsd-version -kru
    uname -m
    sysctl hw.ncpu hw.physmem hw.pagesize
    df -h "$work" "$input"
    zpool list -o name,size,alloc,free,cap "$pool"
} > "$results/guest.log"
cat "$results/guest.log" >&2

cd "$work"
overlay="$input/overlay/net-mgmt/netdata"
[ -f "$overlay/Makefile" ] && [ -f "$overlay/distinfo" ] || die "The complete Netdata overlay is required."
[ "$(sha256 -q "$input/ports.tar.gz")" = "$ports_sha256" ] || die "The Ports archive checksum does not match."
run unpack-ports tar -xf "$input/ports.tar.gz" --strip-components 1 -C "$work/ports"
# Move the stock port out of the tree so its old patches cannot be selected.
run move-stock-port mv "$work/ports/net-mgmt/netdata" "$work/stock-netdata-port"
run install-overlay cp -R "$overlay" "$work/ports/net-mgmt/netdata"

awk '/^SHA256 \(/ {
    name = $2
    sub(/^\(/, "", name)
    sub(/\)$/, "", name)
    print $4, name
}' "$overlay/distinfo" > "$work/distfile-manifest"
[ -s "$work/distfile-manifest" ] || die "No SHA256 entries in port distinfo."
while read -r digest file; do
    case "$file" in
        netdata/*) file=${file#netdata/} ;;
        *) die "Expected a netdata/ distfile entry in distinfo." ;;
    esac
    case "$file" in
        ''|*[!a-zA-Z0-9_.-]*|.|..) die "Unexpected distfile name in distinfo." ;;
    esac
    source="$input/distfiles/netdata/$file"
    [ "$(sha256 -q "$source")" = "$digest" ] || die "Distfile checksum mismatch for $file."
    if ! ln "$source" "$work/distfiles/netdata/$file" 2>/dev/null; then
        cp "$source" "$work/distfiles/netdata/$file"
    fi
done < "$work/distfile-manifest"
cp "$work/distfile-manifest" "$results/distfiles.log"

mkdir "$work/pkg-repos"
cat > "$work/pkg-repos/quarterly.conf" <<'REPO'
PilotQuarterly: {
    url: "pkg+https://pkg.FreeBSD.org/${ABI}/quarterly",
    mirror_type: "srv",
    signature_type: "fingerprints",
    fingerprints: "/usr/share/keys/pkg"
}
REPO
run pkg-bootstrap env ASSUME_ALWAYS_YES=yes "REPOS_DIR=$work/pkg-repos" /usr/sbin/pkg bootstrap -y
run install-guest-tools pkg-static -R "$work/pkg-repos" install -y -r PilotQuarterly poudriere curl jq
run guest-tools pkg-static query '%n-%v %o' pkg poudriere curl jq

cat > "$conf/poudriere.conf" <<CONFIG
ZPOOL=$pool
ZROOTFS=/netdata-freebsd-pilot
BASEFS=$work/poudriere
FREEBSD_HOST=https://download.freebsd.org
DISTFILES_CACHE=$work/distfiles
RESOLV_CONF=/etc/resolv.conf
USE_TMPFS=no
RESTRICT_NETWORKING=yes
BUILD_AS_NON_ROOT=yes
ALLOW_MAKE_JOBS_PACKAGES="netdata"
PACKAGE_FETCH_URL='pkg+https://pkg.FreeBSD.org/\${ABI}'
PACKAGE_FETCH_BLACKLIST="netdata"
COMMIT_PACKAGES_ON_FAILURE=no
CONFIG

# Poudriere supplies the repository URL. Add the FreeBSD trust policy in the
# later pkg repository directory so its -b fetch verifies signed metadata.
cat > "$hooks/jail.sh" <<'HOOK'
set -eu
[ "$1" = start ] || exit 0
mkdir -p "$MASTERMNT/usr/local/etc/pkg/repos"
cat > "$MASTERMNT/usr/local/etc/pkg/repos/pilot-signatures.conf" <<'REPO'
Poudriere: {
    signature_type: "fingerprints",
    fingerprints: "/usr/share/keys/pkg"
}
REPO
HOOK

# Recheck the resolved queue immediately before Poudriere can compile any port.
cat > "$hooks/build_queue.sh" <<'HOOK'
set -eu
[ "$1" = start ] || exit 0
queue=$(cat "$LOG/.poudriere.ports.tobuild")
printf 'Source build queue\n%s\n' "$queue" >&2
if [ "$queue" != net-mgmt/netdata ]; then
    printf 'Quarterly binaries do not cover the pinned build dependencies.\n' >&2
    exit 1
fi
HOOK

run create-build-jail poudriere -N -e "$conf" jail -c -j pilot151 -v "$release" -a amd64 -m http
run build-jail-version poudriere -N -e "$conf" jail -l
run register-ports poudriere -N -e "$conf" ports -c -p quarterly -m null -M "$work/ports"

# Seed pkg first. Without a local pkg bootstrap, Poudriere can discard otherwise
# compatible quarterly binaries during its dependency checks.
mkdir "$work/bootstrap"
run fetch-bootstrap pkg-static -R "$work/pkg-repos" -o "PKG_CACHEDIR=$work/bootstrap" fetch -y -r PilotQuarterly pkg
bootstrap=$(pkg-static -R "$work/pkg-repos" rquery -U -r PilotQuarterly '%n-%v' pkg)
[ -f "$work/bootstrap/$bootstrap.pkg" ] || die "Quarterly pkg archive is missing."
mkdir -p "$repo/.initial/All" "$repo/.initial/Latest" "$repo/.pkg-cache"
cp "$work/bootstrap/$bootstrap.pkg" "$repo/.initial/All/"
ln -s "../All/$bootstrap.pkg" "$repo/.initial/Latest/pkg.pkg"
ln -s .initial "$repo/.latest"

# Verify restored archives against the receipt of the previous pilot. pkg can
# skip reading a full-sized cache entry when the whole fetch is already cached.
if [ -f "$package_cache/SHA256" ]; then
    for cached in "$package_cache"/*.pkg; do
        [ -f "$cached" ] || continue
        filename=${cached##*/}
        case "$filename" in netdata-*) die "Unexpected Netdata archive in the input cache." ;; esac
        if [ -L "$cached" ]; then
            target=$(readlink "$cached")
            case "$target" in
                *[!a-zA-Z0-9_.+,~\$-]*) die "Unexpected package cache link." ;;
                *.pkg) ;;
                *) die "Unexpected package cache link." ;;
            esac
            [ ! -L "$package_cache/$target" ] || die "Unexpected package cache link chain."
        fi
        expected=$(awk -v file="$filename" '$2 == file { print $1; exit }' "$package_cache/SHA256")
        if [ -z "$expected" ] || [ "$(sha256 -q "$cached")" != "$expected" ]; then
            printf 'Discarding invalid cached archive %s\n' "$filename" >&2
            continue
        fi
        cp -PR "$cached" "$repo/.pkg-cache/"
    done
fi
du -sk "$repo/.pkg-cache" | awk '{ print "dependency_cache_kib_before=" $1 }' >> "$results/stages.log"
# Poudriere hardlinks selected archives from .pkg-cache into All, even on a
# cold download. Count only links to files present before the fetch phase.
find "$repo/.pkg-cache" -type f -name '*.pkg' -exec stat -f '%d:%i:%z:%m' {} + > "$work/restored"

run build poudriere -N -e "$conf" bulk -B build -j pilot151 -p quarterly -b quarterly -J 1:4 -t -C -v net-mgmt/netdata
package="$repo/All/netdata-$package_version.pkg"
[ -f "$package" ] && [ -s "$build_log" ] || die "Poudriere did not produce the expected Netdata package and build log."
stat -f '%d:%i:%z:%m' "$repo"/All/*.pkg > "$work/selected"
reused=$(awk 'FILENAME == ARGV[1] { seen[$0]=1; next } $0 in seen { n++ } END { print n+0 }' \
    "$work/restored" "$work/selected")
printf 'dependency_archives_reused=%s\n' "$reused" >> "$results/stages.log"
if [ -e "$input/restore" ] && [ "$reused" -eq 0 ]; then
    die "The warm trial did not reuse any dependency archives."
fi
sha256 -q "$package" > "$results/package-sha256.log"
run package-metadata pkg-static query -F "$package" '%n-%v %o %q'

# Clone the untouched base of the build jail, with an empty package database.
run create-smoke-root zfs clone -o "mountpoint=$smoke_root" "$pool/netdata-freebsd-pilot/jails/pilot151@clean" \
    "$pool/netdata-freebsd-pilot/smoke"
[ ! -e "$smoke_root/var/db/pkg/local.sqlite" ] || die "The runtime jail is not clean."
mkdir -p "$smoke_root/pilot-repo" "$smoke_root/etc/pilot-repos"
cat > "$smoke_root/etc/pilot-repos/pilot.conf" <<'REPO'
PilotBuild: {
    url: "file:///pilot-repo"
}
REPO
run mount-test-repo mount -t nullfs -o ro "$repo" "$smoke_root/pilot-repo"
repo_mounted=yes
run start-smoke-jail jail -c name="$smoke" path="$smoke_root" host.hostname=netdata-pilot \
    ip4.addr=127.0.0.1 ip6=disable mount.devfs persist
smoke_started=yes
run install-runtime pkg-static -j "$smoke" -R /etc/pilot-repos install -y -r PilotBuild netdata
run runtime-ldconfig jexec "$smoke" service ldconfig start
run installed-packages pkg-static -j "$smoke" query -a '%n-%v %o'
if grep -Eq '^(cmake[^ ]*|go[0-9]*|ninja|gmake|poudriere)-[0-9]' "$log_dir/installed-packages.log"; then
    die "Unexpected build tools in the runtime jail."
fi
run runtime-version pkg-static -j "$smoke" query '%v' netdata
[ "$(cat "$log_dir/runtime-version.log")" = "$package_version" ] || die "Unexpected installed package version."
run check-dependencies pkg-static -j "$smoke" check -dn netdata
run check-checksums pkg-static -j "$smoke" check -s netdata
run check-metadata pkg-static -j "$smoke" check -m netdata
run agent-version jexec "$smoke" /usr/local/sbin/netdata -v
run go-version jexec "$smoke" /usr/local/libexec/netdata/plugins.d/go.d.plugin -v
run scripts-version jexec "$smoke" /usr/local/libexec/netdata/plugins.d/scripts.d.plugin -v
for version_check in agent-version go-version scripts-version; do
    grep -F "$agent_version" "$log_dir/$version_check.log" >/dev/null || die "Unexpected version from $version_check."
done
run start-agent jexec "$smoke" service netdata onestart

api=http://127.0.0.1:19999
show_command curl -fsS --noproxy '*' --max-time 3 "$api/api/v1/info" >&2
ready=no
for attempt in $(jot 45); do
    if curl -fsS --noproxy '*' --max-time 3 "$api/api/v1/info" > "$work/info.json" 2> "$log_dir/http.log" &&
        jq -e --arg version "$agent_version" '.version == $version' "$work/info.json" >/dev/null &&
        jexec "$smoke" /usr/local/sbin/netdatacli ping >/dev/null 2>&1; then
        ready=yes
        break
    fi
    sleep 2
done
if [ "$ready" != yes ]; then
    cat "$log_dir/http.log" >&2
    tail -n 40 "$smoke_root/var/log/netdata/error.log" >&2 || :
    die "The installed Agent did not return the expected live version."
fi
run live-version jq -r '.version' "$work/info.json"
run cli-ping jexec "$smoke" /usr/local/sbin/netdatacli ping
grep -qi pong "$log_dir/cli-ping.log" || die "The Agent CLI did not return pong."
run dashboard curl -fsSL --noproxy '*' --max-time 10 -o /dev/null -w '%{http_code}\n' "$api/"
sleep 4
for chart in system.cpu system.ram system.uptime; do
    show_command curl -fsS --noproxy '*' --max-time 10 "$api/api/v1/data?chart=$chart&after=-15&points=10" >&2
    curl -fsS --noproxy '*' --max-time 10 "$api/api/v1/data?chart=$chart&after=-15&points=10" > "$work/chart.json"
    jq -er --arg chart "$chart" '
        [.data[] | select(any(.[1:][]; type == "number"))] | length |
        select(. > 0) | "\($chart) numeric_rows=\(.)"
    ' "$work/chart.json" >> "$results/live-data.log"
done
run stop-agent jexec "$smoke" service netdata onestop

cache_size=$(du -sk "$repo/.pkg-cache" | awk '{ print $1 }')
printf 'dependency_cache_kib_after=%s\n' "$cache_size" >> "$results/stages.log"
if [ "$cache_size" -le 2097152 ]; then
    mkdir -p "$package_cache"
    : > "$work/package-cache-sha256"
    for cached in "$repo/.pkg-cache"/*.pkg; do
        [ -f "$cached" ] || continue
        filename=${cached##*/}
        case "$filename" in
            netdata-*) die "Unexpected Netdata package in binary dependency cache." ;;
        esac
        cp -fPR "$cached" "$package_cache/"
        printf '%s  %s\n' "$(sha256 -q "$cached")" "$filename" >> "$work/package-cache-sha256"
    done
    cp "$work/package-cache-sha256" "$package_cache/SHA256"
fi
