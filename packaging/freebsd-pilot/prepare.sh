#!/usr/bin/env bash
set -euo pipefail

if (( $# > 1 )); then
    printf 'Usage: %s [output-directory]\n' "$0" >&2
    exit 2
fi

version=v2.13.0-609-nightly
source_commit=faddeb15734deb7d970d34a0193866f1b077354d
source_root=netdata-v2.13.0-609-gfaddeb1573
source_file="netdata-${version}.tar.gz"
source_sha=cf87280660b7bf2929c5f1b079d4570d726130727690bf3cdfee931513a8dd7e
source_url="https://github.com/netdata/netdata-nightlies/releases/download/${version}/${source_file}"
sqlite_file=sqlite-src-3530400.zip
dashboard_file=agent_20260115.tar.gz
vendor_file=netdata-go-vendor-2.13.0.609.tar.gz
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
output=${1:-pilot}

if [[ -e "$output" || -L "$output" ]]; then
    printf 'Output path already exists: %s\n' "$output" >&2
    exit 1
fi

export GOENV=off GOWORK=off GOTOOLCHAIN=local GOFLAGS=
export GOPROXY=https://proxy.golang.org GOSUMDB=sum.golang.org
export GOPRIVATE= GONOPROXY=none GONOSUMDB=none GOINSECURE=
go_version=$(go env GOVERSION)
if [[ $(uname -sm) != 'Linux x86_64' || "$go_version" != go1.27.* ]]; then
    printf 'Preparation requires Linux x86_64 and Go 1.27.x. Found %s and %s.\n' "$(uname -sm)" "$go_version" >&2
    exit 1
fi

staging=$(mktemp -d -- "${output%/}.tmp.XXXXXX")
staging=$(cd -- "$staging" && pwd -P)
trap 'rm -rf -- "$staging"' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
result="$staging/result"
distfiles="$result/distfiles/netdata"
port="$result/overlay/net-mgmt/netdata"

touch -- "$staging/CaseProbe"
if [[ -e "$staging/caseprobe" ]]; then
    printf 'Vendoring requires a case-sensitive filesystem.\n' >&2
    exit 1
fi

mkdir -p -- "$distfiles" "$port" "$staging/source"
cp -R -- "$script_dir/overlay/net-mgmt/netdata/." "$port/"

fetch() {
    local url=$1 file=$2 sha=$3
    printf 'Downloading %s\n' "$file" >&2
    (
        cd -- "$distfiles"
        curl -q --proto '=https' --proto-redir '=https' --fail --silent --show-error \
            --location --retry 3 --connect-timeout 30 --max-time 240 --output "$file" "$url"
        printf '%s  %s\n' "$sha" "$file" | sha256sum --check --strict
    )
}

fetch "$source_url" "$source_file" "$source_sha"
fetch "https://www.sqlite.org/2026/${sqlite_file}" "$sqlite_file" \
    d18fa15aec74d8c17e1463f861095adc01b5ad190256acb4f91d22f0368d232b
fetch "https://dl.nkeor.me/freebsd/netdata/${dashboard_file}" "$dashboard_file" \
    1465fc8a0d28ab841a90d838c8720c162eb912fccbea2f2daab93af5a2538c58

tar -xzf "$distfiles/$source_file" --no-same-owner --no-same-permissions -C "$staging/source"
source_dir="$staging/source/$source_root"
printf 'version=%s\nchannel=nightly\nsource=%s\n' "$version" "$source_commit" > "$staging/release-info"
if ! cmp -s -- "$staging/release-info" "$source_dir/packaging/release-info" ||
    [[ $(<"$source_dir/packaging/version") != "$version" ]]; then
    printf 'The source archive root or embedded release identity did not match %s (%s).\n' "$version" "$source_commit" >&2
    exit 1
fi

for patch_file in "$port"/files/patch-*; do
    patch --directory="$source_dir" --strip=0 --fuzz=0 --batch --forward --dry-run < "$patch_file"
done

modules=(src/go src/web/mcp/bridges/stdio-golang)
vendor_paths=()
for module in "${modules[@]}"; do
    printf 'Preparing Go vendor directory for %s with %s\n' "$module" "$go_version" >&2
    (
        cd -- "$source_dir/$module"
        cp -- go.mod go.sum "$staging/"
        go mod vendor
        go mod verify
        cmp -- go.mod "$staging/go.mod"
        cmp -- go.sum "$staging/go.sum"
        test -s vendor/modules.txt
    )
    vendor_paths+=("$source_root/$module/vendor")
done

# Pack only vendor trees, rooted alongside the original source in WRKDIR.
LC_ALL=C tar --sort=name --format=gnu --mtime='@0' --owner=0 --group=0 --numeric-owner \
    -C "$staging/source" -cf - "${vendor_paths[@]}" | gzip -n > "$distfiles/$vendor_file"

(
    cd -- "$result/distfiles"
    printf 'TIMESTAMP = %s\n' "$(date +%s)"
    for file in "$source_file" "$sqlite_file" "$dashboard_file" "$vendor_file"; do
        relative="netdata/$file"
        digest=$(sha256sum -- "$relative")
        printf 'SHA256 (%s) = %s\n' "$relative" "${digest%% *}"
        printf 'SIZE (%s) = %s\n' "$relative" "$(stat -c %s -- "$relative")"
    done
) > "$port/distinfo"

{
    cat -- "$source_dir/packaging/release-info"
    printf 'archive=%s\narchive_root=%s\narchive_sha256=%s\ngo_toolchain=%s\n' \
        "$source_file" "$source_root" "$source_sha" "$go_version"
} > "$result/source.txt"

mv --no-target-directory -- "$result" "$output"
cat -- "$output/source.txt"
