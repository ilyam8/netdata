#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Assemble and sign an OPNsense pair on FreeBSD, then deploy the export on Linux."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import pilot_package as build
from candidate import ABI, encode
import publish
from publish import ENV, native, regular, require
from release import checksum

CHANNEL = "opnsense-" + build.SERIES
PREFIX = Path("opnsense") / ABI / build.SERIES / "latest"
AGENT, PLUGIN = build.NAME, build.PLUGIN
ORIGINS = {AGENT: "net-mgmt/" + AGENT, PLUGIN: "opnsense/" + PLUGIN}
PLUGIN_SRC = build.HERE / "vendor/netdata-repo/src"


def read_record(path):
    require(regular(path).stat().st_size <= 16384, "oversized record")
    data = path.read_bytes()
    obj = json.loads(data)
    require(isinstance(obj, dict) and encode(obj) == data, "expected a canonical release record")
    return obj


def inventory(pair):
    require(set(pair) == {"schema", "series", "abi", "agent", "plugin"} and pair["schema"] == 1
            and pair["series"] == build.SERIES and pair["abi"] == ABI, "invalid target")
    agent, plugin = pair["agent"], pair["plugin"]
    require(build.AGENT_VERSION.fullmatch(agent["version"]) and build.PLUGIN_VERSION.fullmatch(plugin["version"]),
            "unsupported release family")
    require(agent["channel"] == ("nightly" if agent["version"].count(".") == 3 else "stable"),
            "unexpected source channel")
    require(plugin["framework"] == build.FRAMEWORK, "unexpected framework")
    for field in ("recipe", "source"):
        require(re.fullmatch("[a-f0-9]{40}", agent[field]), "invalid source or recipe")
    for item, keys in ((agent, ("sha256", "input", "candidate", "builder", "qa")),
                       (plugin, ("sha256", "source", "key"))):
        require(all(build.HEX.fullmatch(item[k]) for k in keys), "invalid digest")
    return {name: (component["version"], ORIGINS[name], component["sha256"])
            for name, component in ((AGENT, agent), (PLUGIN, plugin))}


def member(path, entry):
    return subprocess.run(["tar", "-xOf", path, entry], env=ENV, capture_output=True,
                          timeout=60, check=True).stdout


def verify_files(directory, pair, public_key):
    packages = inventory(pair)
    require(pair["plugin"]["key"] == checksum(regular(public_key)), "wrong catalog fingerprint")
    files = {f"{name}-{v}.pkg" for name, (v, _, _) in packages.items()}
    require({p.name for p in (directory / "All").iterdir()} == files, "unexpected pair inventory")
    for name, (version, _, digest) in packages.items():
        path = regular(directory / "All" / f"{name}-{version}.pkg")
        require(checksum(path) == digest, f"wrong {name} digest")
    return packages


def inspect_packages(directory, pair, public_key):
    packages = verify_files(directory, pair, public_key)
    for name, (version, origin, _) in packages.items():
        path = directory / "All" / f"{name}-{version}.pkg"
        for entry in ("+COMPACT_MANIFEST", "+MANIFEST"):
            meta = json.loads(member(path, entry))
            require((meta["name"], meta["origin"], meta["version"], meta["abi"], meta["prefix"])
                    == (name, origin, version, ABI, "/usr/local"), f"unexpected {name} identity")
            if name == AGENT:
                require(meta["vital"] is True, "missing Agent protection")
            else:
                require(meta.get("licenses") == ["GPLv3+"] and meta.get("licenselogic") == "single",
                        "unexpected plugin license")
        if name == AGENT:
            require(member(path, build.MARKER) == build.PROVIDER, "missing provider marker")
            require(b'pkg_name == "netdata-agent"' in member(path, build.TRIGGER), "unexpected upgrade guard")
            require('[ "${PKG_NAME:-}" = netdata-agent ]' in meta["scripts"]["pre-deinstall"],
                    "unexpected removal guard")
        else:
            for sample, template, token, value in (
                ("etc/pkg/repos/NetdataLab.conf.sample", "etc/pkg/repos/NetdataLab.conf.shadow.in",
                 "%%PLUGIN_ABI%%", build.SERIES),
                ("etc/pkg/fingerprints/NetdataLab/trusted/lab", "etc/pkg/fingerprints/NetdataLab/trusted/lab.in",
                 "%%LAB_FINGERPRINT%%", checksum(public_key)),
            ):
                expected = (PLUGIN_SRC / template).read_text().replace(token, value)
                require(member(path, "/usr/local/" + sample) == expected.encode(), "unexpected plugin trust or URL")
            product = json.loads(member(path, "/usr/local/opnsense/version/netdata-repo"))
            require(product["product_version"] == version and product["product_abi"] == build.SERIES
                    and product["product_hash"] == pair["plugin"]["source"], "incorrect plugin stamp")
    return packages


def assemble(args):
    pair = {"schema": 1, "series": build.SERIES, "abi": ABI,
            "agent": read_record(args.agent / "agent.json"), "plugin": read_record(args.plugin / "plugin.json")}
    require(not args.output.exists(), "use a new release directory")
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temp:
        result = Path(temp) / "pair"
        (result / "All").mkdir(parents=True)
        for name, (version, _, _) in inventory(pair).items():
            directory = args.agent if name == AGENT else args.plugin
            file = f"{name}-{version}.pkg"
            shutil.copyfile(regular(directory / file), result / "All" / file)
        inspect_packages(result, pair, args.public_key)
        (result / "pair.json").write_bytes(encode(pair))
        result.rename(args.output)
    return checksum(args.output / "pair.json")


def sign_digest():
    # pkg repo's signing_command protocol signs the hex digest without its line terminator.
    digest = sys.stdin.buffer.readline(66)
    require(re.fullmatch(rb"[0-9a-f]{64}\n", digest), "invalid pkg digest")
    signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", os.environ["CATALOG_KEY"]],
                               input=digest[:-1], env=ENV, capture_output=True, check=True, timeout=30)
    pub = Path(os.environ["CATALOG_PUBLIC"]).read_bytes()
    sys.stdout.buffer.write(b"SIGNATURE\n" + signature.stdout + b"\nCERT\n" + pub.rstrip(b"\n") + b"\nEND\n")


def approved(approver, directory, pair_id, public_key):
    manifest = regular(directory / "pair.json")
    require(checksum(manifest) == pair_id, "unexpected release digest")
    publish.verify_decision(approver, public_key, manifest, directory / "approval.sig")
    return read_record(manifest)


def verify_signed(root, directory, pair_id, public_key):
    pair = approved(root / "approval.pub", directory, pair_id, public_key)
    publish.verify_receipt(directory, CHANNEL, public_key, directory / "pair.json")
    verify_files(directory, pair, public_key)
    return pair


def sign(args, public_key):
    key = publish.signing_key(args)
    with tempfile.TemporaryDirectory(dir=args.output.resolve().parent) as temp:
        work = Path(temp)
        directory = work / "bundle"
        directory.mkdir()
        shutil.copyfile(regular(args.input / "pair.json"), directory / "pair.json")
        shutil.copyfile(regular(args.approval), directory / "approval.sig")
        pair = approved(args.approval_key, directory, args.pair_id, public_key)
        publish.copy_files(args.input / "All", directory / "All", package_limits(pair))
        packages = inspect_packages(directory, pair, public_key)
        # pkg joins signing_command arguments into a shell command. Only pass known executable paths.
        program = str(Path(__file__).resolve())
        require(all(re.fullmatch(r"/[A-Za-z0-9_./@-]+", arg) for arg in (program, sys.executable)),
                "use a simple absolute path for the signer")
        native("repo", "-q", str(directory), "signing_command:", sys.executable, "-B", program, "sign-digest",
               env={**ENV, "CATALOG_KEY": str(key), "CATALOG_PUBLIC": str(public_key)})
        pins = work / "pins"
        (pins / "trusted").mkdir(parents=True)
        (pins / "revoked").mkdir()
        (pins / "trusted/catalog").write_text(f'function: "sha256"\nfingerprint: "{checksum(public_key)}"\n')
        publish.verify_inventory(directory, packages,
                                 {"signature_type": "fingerprints", "fingerprints": str(pins)}, work)
        publish.seal(directory, CHANNEL, public_key, directory / "pair.json", key)
        directory.rename(args.output)
    return "signed"


def check_plugin_identity(objects, version):
    # In the supported family only the zero patch can also be spelled without a patch.
    series, _, patch = version.rpartition(".")
    if version.count(".") == 1:
        alias = version + ".0"
    elif patch == "0":
        alias = series
    else:
        return
    require(not (objects / f"{PLUGIN}-{alias}.pkg").exists(), "equivalent plugin version already staged")


def package_limits(pair):
    return {f"{name}-{v}.pkg": 480 << 20 for name, (v, _, _) in inventory(pair).items()}


def stage(root, args, public_key):
    target = root / "signed" / CHANNEL / args.pair_id
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    objects = root / "objects"
    objects.mkdir(exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=root) as temp:
        directory = Path(temp) / "bundle"
        # Derive only bounded filenames here. Verify the copied pair and all bytes before use.
        pair = read_record(args.input / "pair.json")
        publish.import_bundle(args.input, directory, {"pair.json": 16384, "approval.sig": 16384,
                                                      "All": package_limits(pair)})
        pair = verify_signed(root, directory, args.pair_id, public_key)
        check_plugin_identity(objects, pair["plugin"]["version"])
        if target.exists():
            verify_signed(root, target, args.pair_id, public_key)
            require((directory / "receipt.json").read_bytes() == (target / "receipt.json").read_bytes(),
                    "immutable release conflict")
            return "already staged"
        # Reserve a component version only after checking both objects for conflicts.
        pool = directory / "All"
        for path in pool.iterdir():
            stored = objects / path.name
            if stored.exists():
                require(checksum(regular(stored)) == checksum(path), "immutable package conflict")
                path.unlink()
                os.link(stored, path)
        for path in pool.iterdir():
            if not (objects / path.name).exists():
                os.link(path, objects / path.name)
        directory.rename(target)
    return "staged"


def check_direction(previous, target, rollback):
    # The manager accepts unchanged strings or a strictly newer native version.
    changed = False
    for component in ("plugin", "agent"):
        old, new = previous[component]["version"], target[component]["version"]
        if old != new:
            before, after = publish.version_key(old), publish.version_key(new)
            require(after < before if rollback else after > before,
                    "pair must advance together or roll back together")
            changed = True
    require(changed, "expected a changed component version")


def operate(args):
    if args.action != "status":
        require(build.HEX.fullmatch(args.pair_id), "expected an approved pair digest")
        public_key = regular(args.public_key).resolve()
        if args.action == "sign":
            return sign(args, public_key)
    root = args.root.resolve()
    link = root / "www" / PREFIX
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        previous = publish.read_generation(link, Path(os.path.relpath(root / "releases" / CHANNEL, link.parent)))
        old = previous["version"]
        require(old is None or build.HEX.fullmatch(old), "invalid previous pair")
        if args.action == "status":
            return json.dumps(previous, sort_keys=True)
        if previous["generation"] != "empty":
            require(checksum(public_key) == previous["public_key"], "key change requires a trust migration")
        if args.action == "stage":
            return stage(root, args, public_key)
        require(args.expect == previous["generation"], "stale generation")
        signed = root / "signed" / CHANNEL
        directory = signed / args.pair_id
        if args.action in ("withdraw", "restore"):
            require(old == args.pair_id, "expected the current pair")
        if args.action == "restore":
            require(0 < args.after < 2**40, "expected last served timestamp")
        packages = []
        if args.action != "withdraw":
            pair = verify_signed(root, directory, args.pair_id, public_key)
            packages = list((directory / "All").iterdir())
            if args.action == "rollback":
                require(old and (directory / "was-active").is_file(), "pair was never active")
            if old and old != args.pair_id:
                prior = approved(root / "approval.pub", signed / old, old, public_key)
                check_direction(prior, pair, args.action == "rollback")
            elif old and args.action != "restore":
                require(args.action == "promote", "expected an older pair")
                for path in packages:
                    require(regular(link / "All" / path.name).samefile(path), "wrong live package")
                for name in publish.METADATA:
                    require(checksum(regular(link / name)) == checksum(directory / name), "wrong live metadata")
                return "already active"
        return publish.switch_generation(root, link, CHANNEL, previous, args.action, args.pair_id,
                                         args.pair_id, public_key, packages, args.after)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    pair = commands.add_parser("assemble")
    for name in ("agent", "plugin", "output", "public-key"):
        pair.add_argument("--" + name, type=Path, required=True)
    for action in ("sign", "stage", "promote", "rollback", "withdraw", "restore", "status"):
        command = commands.add_parser(action)
        if action != "sign":
            command.add_argument("--root", type=Path, required=True)
        if action == "status":
            continue
        command.add_argument("--public-key", type=Path, required=True)
        command.add_argument("--pair-id", required=True, help="independently reviewed SHA-256 of pair.json")
        if action == "stage":
            command.add_argument("--input", type=Path, required=True)
        elif action == "sign":
            for name in ("input", "approval", "approval-key", "signing-key", "output"):
                command.add_argument("--" + name, type=Path, required=True)
        else:
            command.add_argument("--expect", required=True)
            if action == "restore":
                command.add_argument("--after", type=int, required=True)
            else:
                command.set_defaults(after=0)
    args = parser.parse_args()
    print(assemble(args) if args.action == "assemble" else operate(args))


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["sign-digest"]:
            sign_digest()
        else:
            main()
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"Pair operation failed: {error}")
