#!/usr/bin/env python3
"""Bind a FreeBSD build to one published, signed Agent source archive."""

import argparse
import hashlib
import re
import subprocess
import sys
import tarfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from release_info import read_release_info

# Reviewed Netdata package keyring, independent of the release artifact store.
KEY_URL = "https://repository.netdata.cloud/netdatabot.gpg.key"
KEY_SHA256 = "a18bd0303840126254b05a972f20df17c851d1573d28866ff67f55e152762e4f"
VERSION = re.compile(r"v((?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))(?:-([1-9]\d*)-nightly)?", re.ASCII)


def identity(version, source):
    match = VERSION.fullmatch(version)
    if not match or len(version) > 64 or not re.fullmatch(r"[a-f0-9]{40}", source):
        raise ValueError("expected vX.Y.Z or vX.Y.Z-N-nightly and a full lowercase commit SHA")
    base, build = match.groups()
    return {
        "version": version,
        "channel": "nightly" if build else "stable",
        "source": source,
        "package_version": f"{base}.{build}" if build else f"{base}_5",
        "source_root": f"netdata-v{base}-{build}-g{source[:10]}" if build else f"netdata-v{base}",
    }


def published_channel(jobs):
    channels = [ch for ch in ("stable", "nightly")
                if f"Publish {ch.title()} Release Artifacts" in jobs]
    if len(channels) != 1:
        raise ValueError("expected exactly one successful release publisher in Build")
    return channels[0]


def resolve_build(run_id, source):
    """The Build workflow also runs for PRs and produces development artifacts."""
    if not re.fullmatch(r"[1-9][0-9]*", run_id) or not re.fullmatch(r"[0-9a-f]{40}", source):
        raise ValueError("invalid Build run or commit")
    repo = "repos/netdata/netdata"
    jobs = subprocess.check_output([
        "gh", "api", "--paginate", f"{repo}/actions/runs/{run_id}/jobs?per_page=100",
        "--jq", '.jobs[] | select(.conclusion == "success") | .name',
    ], text=True).splitlines()
    channel = published_channel(jobs)
    version = subprocess.check_output([
        "gh", "api", "-H", "Accept: application/vnd.github.raw+json",
        f"{repo}/contents/packaging/version?ref={source}",
    ], text=True).strip()
    if identity(version, source)["channel"] != channel:
        raise ValueError("published channel disagrees with packaging/version")
    return version


def manifest_entry(manifest, filename):
    # prepare-artifacts.sh writes name, byte count and SHA-256, in that order.
    entries = [line.split() for line in manifest.splitlines() if line.split()[:1] == [filename]]
    if len(entries) != 1 or len(entries[0]) != 3:
        raise ValueError(f"expected exactly one manifest entry for {filename}")
    _, size, digest = entries[0]
    if not re.fullmatch(r"[1-9][0-9]{0,9}", size) or not re.fullmatch(r"[a-f0-9]{64}", digest):
        raise ValueError("invalid signed archive size or SHA-256")
    return int(size), digest


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fetch(url, path, limit, digest=None):
    print(f"Downloading {url}", file=sys.stderr, flush=True)
    subprocess.run(["curl", "-q", "--proto", "=https", "--proto-redir", "=https",
                    "--fail", "--silent", "--show-error", "--location", "--retry", "3",
                    "--connect-timeout", "30", "--max-time", "360", "--max-filesize", str(limit),
                    "--output", str(path), url], check=True)
    if path.stat().st_size > limit or (digest and checksum(path) != digest):
        raise ValueError(f"unexpected size or checksum for {path.name}")


def verify_manifest(work):
    fetch(KEY_URL, work / "public.asc", 1024 * 1024, KEY_SHA256)
    keyring = work / "trusted.gpg"
    subprocess.run(["gpg", "--batch", "--dearmor", "--output", str(keyring),
                    str(work / "public.asc")], check=True)
    subprocess.run(["gpgv", "--keyring", str(keyring), str(work / "Manifest.sig"),
                    str(work / "Manifest")], check=True)


def check_source(parent, info):
    roots = list(parent.iterdir())
    if len(roots) != 1 or not roots[0].is_dir() or roots[0].is_symlink():
        raise ValueError("expected a single source tree")
    root = roots[0]
    # git describe uses the shortest unambiguous commit abbreviation.
    if info["channel"] == "nightly":
        prefix = info["source_root"].rsplit("-g", 1)[0] + "-g"
        suffix = root.name.removeprefix(prefix)
        if not root.name.startswith(prefix) or len(suffix) < 7 or not info["source"].startswith(suffix):
            raise ValueError("unexpected nightly source root")
    elif root.name != info["source_root"]:
        raise ValueError("unexpected stable source root")
    release = read_release_info(root / "packaging/release-info")
    if release != {key: info[key] for key in ("version", "channel", "source")}:
        raise ValueError("archive release identity differs from requested release")
    if (root / "packaging/version").read_text().strip() != info["version"]:
        raise ValueError("archive packaging/version differs from requested release")
    return root


def prepare(version, source, work, inputs):
    info = identity(version, source)
    url = f"https://artifacts.netdata.cloud/{info['channel']}/{version}"
    filename = f"netdata-{version}.tar.gz"
    for name in ("Manifest", "Manifest.sig"):
        fetch(f"{url}/{name}", work / name, 1024 * 1024)
    verify_manifest(work)
    size, digest = manifest_entry((work / "Manifest").read_text(), filename)
    archive = inputs / "distfiles/netdata" / filename
    fetch(f"{url}/{filename}", archive, size, digest)
    if archive.stat().st_size != size:
        raise ValueError("archive byte count differs from the signed manifest")
    parent = work / "source"
    parent.mkdir()
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(parent, filter="data")
    root = check_source(parent, info)
    info.update(source_root=root.name, archive_sha256=digest, manifest_sha256=checksum(work / "Manifest"))
    (inputs / "source.txt").write_text("".join(f"{key}={value}\n" for key, value in info.items()))
    return info


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default="")
    parser.add_argument("--build-run", default="")
    parser.add_argument("--source", required=True)
    parser.add_argument("--work", type=Path)
    args = parser.parse_args()
    try:
        if args.work:
            prepare(args.version, args.source, args.work.resolve(), Path("input"))
        else:
            tag = resolve_build(args.build_run, args.source) if args.build_run else args.version
            for key, value in identity(tag, args.source).items():
                print(f"{key}={value}")
    except subprocess.CalledProcessError as error:
        print(f"Release validation failed in {Path.cwd()}: {error}", file=sys.stderr)
        sys.exit(error.returncode)
