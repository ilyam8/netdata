#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a FreeBSD-derived Agent and a native repository plugin for the CE 26.7 lab."""

import argparse
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "freebsd"))
from candidate import ABI, encode, record
from export import verify_package
from publish import regular, require
from release import checksum

# Mk, Templates and Keywords at opnsense/plugins fcf2bd2b1b4b40bcee33c24f4109c658866897ec.
FRAMEWORK = "4cb62c8f21d47baa5330c7cb3a6baaa333751b044e9b562417aeffadc8ae729a"
TRIGGER = "/usr/local/share/pkg/triggers/post_install/netdata.ucl"
NAME = "netdata-agent"
PLUGIN = "os-netdata-repo"
MARKER = "/usr/local/share/netdata-agent.provider"
PROVIDER = b"pilot\n"
SERIES = "26.7"
AGENT_VERSION = re.compile(r"2\.13\.(?:0|[1-9][0-9]{0,5})(?:\.[1-9][0-9]{0,5})?(?:_[1-9][0-9]{0,5})?")
PLUGIN_VERSION = re.compile(r"0\.[78](?:\.(?:0|[1-9][0-9]{0,5}))?")
HEX = re.compile("[0-9a-f]{64}")
GUARD = '[ "${PKG_NAME:-}" = netdata ]'


def tree_digest(source):
    files = {}
    for entry in source.rglob("*"):
        require(not entry.is_symlink(), "unexpected source link")
        if not entry.is_dir():
            files[entry.relative_to(source).as_posix()] = [bool(entry.stat().st_mode & 0o111), checksum(regular(entry))]
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def pkg_sum(data):
    # libpkg's blake2_base32 emits low-order five-bit groups first.
    alphabet = "ybndrfg8ejkmcpqxot1uwisza345h769"
    digest = int.from_bytes(hashlib.blake2b(data).digest(), "little")
    return "2$" + "".join(alphabet[(digest >> shift) & 31] for shift in range(0, 512, 5))


def replacements(source, version):
    members = source.getmembers()
    require(len({m.name for m in members}) == len(members), "duplicate archive member")
    require(all(m.isfile() or m.isdir() for m in members), "unexpected archive layout")
    require(MARKER not in source.getnames(), "existing provider marker")
    old = source.extractfile(TRIGGER).read()
    match = b'pkg_name == "netdata"'
    require(old.count(match) == 1, "unexpected upgrade trigger")
    new = old.replace(match, b'pkg_name == "netdata-agent"')
    changes = {TRIGGER: new}
    for path in ("+COMPACT_MANIFEST", "+MANIFEST"):
        manifest = json.load(source.extractfile(path))
        require((manifest["name"], manifest["origin"], manifest["version"], manifest["abi"], manifest["prefix"])
                == ("netdata", "net-mgmt/netdata", version, ABI, "/usr/local"), "unexpected input identity")
        manifest.update(name=NAME, origin=f"net-mgmt/{NAME}", vital=True)
        manifest["flatsize"] += len(new) - len(old) + len(PROVIDER)
        if path == "+MANIFEST":
            script = manifest["scripts"]["pre-deinstall"]
            require(script.count(GUARD) == 1 and "pkg-upgrade\" remove" in script, "unexpected removal hook")
            manifest["scripts"]["pre-deinstall"] = script.replace(GUARD, GUARD.replace("= netdata ", "= netdata-agent "))
            require(MARKER not in manifest["files"], "existing marker metadata")
            manifest["files"][MARKER] = {
                "sum": pkg_sum(PROVIDER), "uname": "root", "gname": "wheel", "perm": "0644",
            }
            trigger = manifest["files"][TRIGGER]
            require(trigger["sum"] == pkg_sum(old), "unexpected trigger checksum")
            trigger["sum"] = pkg_sum(new)
        changes[path] = json.dumps(manifest, separators=(",", ":"), ensure_ascii=False).encode()
    return changes


def transform(archive, target, version):
    # FreeBSD's base zstd also works with Python 3.12, before tarfile's Zstandard support.
    with tempfile.TemporaryFile(dir=target.parent) as raw, tempfile.TemporaryFile(dir=target.parent) as out:
        subprocess.run(["zstd", "-qd", "-c", "--", archive], stdout=raw, check=True)
        raw.seek(0)
        with tarfile.open(fileobj=raw, mode="r:") as source, tarfile.open(fileobj=out, mode="w:") as output:
            changes = replacements(source, version)
            for member in source:
                if member.name in changes:
                    data = changes.pop(member.name)
                    updated = copy.copy(member)
                    updated.size = len(data)
                    output.addfile(updated, io.BytesIO(data))
                else:
                    output.addfile(member, source.extractfile(member) if member.isfile() else None)
            marker = tarfile.TarInfo(MARKER)
            marker.uname, marker.gname, marker.size = "root", "wheel", len(PROVIDER)
            output.addfile(marker, io.BytesIO(PROVIDER))
            require(not changes, "incomplete package")
        out.seek(0)
        with target.open("xb") as stream:
            subprocess.run(["zstd", "-q", "-c"], stdin=out, stdout=stream, check=True)


def agent(inputs, receipt, expected, output):
    require(len(receipt) <= 16384 and hashlib.sha256(receipt).hexdigest() == expected,
            "candidate differs from the independently reviewed digest")
    ref = json.loads(receipt)
    rebuilt = record(inputs, ref["package_run"], ref["build"])
    require(encode(rebuilt) == receipt, "candidate differs from the package or evidence")
    version = rebuilt["version"]
    require(AGENT_VERSION.fullmatch(version), "outside the supported 2.13 family")
    archive = inputs / f"netdata-{version}.pkg"
    verify_package(archive, version)
    target = output / f"{NAME}-{version}.pkg"
    transform(archive, target, version)
    require(checksum(archive) == rebuilt["package"], "source package changed")
    return {"version": version, "sha256": checksum(target), "candidate": expected,
            "input": rebuilt["package"], "source": rebuilt["source"], "recipe": rebuilt["recipe"],
            "channel": rebuilt["channel"], "qa": rebuilt["evidence"]["qa.txt"],
            "builder": checksum(Path(__file__))}


def plugin(framework, public_key, output):
    source = HERE / "vendor/netdata-repo"
    with tempfile.TemporaryDirectory(dir=output) as temp:
        sandbox = Path(temp)
        for directory in ("Mk", "Templates", "Keywords"):
            shutil.copytree(framework / directory, sandbox / directory, symlinks=True)
        require(tree_digest(sandbox) == FRAMEWORK, "unreviewed plugin framework")
        port = sandbox / "vendor/netdata-repo"
        shutil.copytree(source, port, symlinks=True)
        digest = tree_digest(port)
        require(not (port / "work").exists(), "use a clean plugin source tree")
        # The framework preserves src modes, including group write from git archive.
        payload = port / "src"
        for entry in (payload, *payload.rglob("*")):
            entry.chmod(0o755 if entry.is_dir() or entry.stat().st_mode & 0o111 else 0o644)
        shutil.copyfile(regular(public_key), port / "lab.pub")
        subprocess.run(["make", "-C", port, "PLUGIN_DEVEL=", "PLUGIN_ABI=" + SERIES,
                        "PLUGIN_PHP=85", "PLUGIN_PYTHON=313", "PLUGIN_HASH=" + digest, "PLUGIN_TREE=lab",
                        "package"], check=True, stdout=sys.stderr, umask=0o022,
                       env={"PATH": "/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:/usr/local/bin", "LC_ALL": "C"})
        archive, = (port / "work/pkg").glob("*.pkg")
        version = archive.name.removeprefix(PLUGIN + "-").removesuffix(".pkg")
        require(PLUGIN_VERSION.fullmatch(version) and archive.name == f"{PLUGIN}-{version}.pkg",
                "unexpected plugin name or version")
        target = output / archive.name
        shutil.copyfile(regular(archive), target)
    return {"version": version, "sha256": checksum(target), "source": digest,
            "framework": FRAMEWORK, "key": checksum(public_key)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="component", required=True)
    agent_cli = commands.add_parser("agent")
    agent_cli.add_argument("--input", type=Path, required=True, help="directory with the verified CI output")
    agent_cli.add_argument("--candidate-sha256", required=True, help="independently reviewed candidate.json digest")
    plugin_cli = commands.add_parser("plugin")
    plugin_cli.add_argument("--framework", type=Path, required=True)
    plugin_cli.add_argument("--public-key", type=Path, required=True)
    for command in (agent_cli, plugin_cli):
        command.add_argument("--output", type=Path, required=True, help="new component directory")
    args = parser.parse_args()
    require(not args.output.exists(), "use a new component directory")
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temp:
        output = Path(temp) / "result"
        output.mkdir()
        if args.component == "agent":
            data = agent(args.input, sys.stdin.buffer.read(16385), args.candidate_sha256, output)
        else:
            data = plugin(args.framework, args.public_key, output)
        (output / (args.component + ".json")).write_bytes(encode(data))
        output.rename(args.output)
    print(json.dumps(data, sort_keys=True))


if __name__ == "__main__":
    main()
