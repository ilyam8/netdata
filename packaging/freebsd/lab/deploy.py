#!/usr/bin/env python3
"""Activate a signed, ordered lab plan on Linux without FreeBSD tools."""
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

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import publish
from publish import ABI, METADATA, checksum, regular, require

FEEDS = {"stable": Path("stable") / ABI, "nightly": Path("nightly") / ABI,
         "opnsense": Path("opnsense") / ABI / "26.7/latest"}


def plan(root):
    # The operator pins the *exact* lab plan and its authority outside the upload area.
    src = regular(root / "plan.json")
    require(src.stat().st_size <= 65536, "oversized plan")
    subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(regular(root / "approval.pub")),
                    "-signature", str(regular(root / "plan.sig")), str(src)],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=15)
    data = json.loads(src.read_bytes())
    require(data["schema"] == "netdata-publisher-lab-v1" and data["abi"] == ABI, "wrong plan")
    return data["feeds"]


def verify_files(directory, release):
    files = release["files"]
    require(set(files) == set(METADATA) | {"All/" + name for name in release["packages"]}, "wrong file set")
    require(not directory.is_symlink() and not (directory / "All").is_symlink(), "linked release")
    for name in release["packages"]:
        require(re.fullmatch(r"(?:netdata|netdata-agent|os-netdata-repo)-[0-9._]+[.]pkg", name),
                "bad package name")
    for name, digest in files.items():
        require(checksum(regular(directory / name)) == digest, f"wrong digest for {name}")


def import_release(root, channel, release, upload):
    # Only verified private copies can become hard links in a public generation.
    target = root / "signed" / channel / release["id"]
    objects = root / "objects" / channel
    objects.mkdir(parents=True, exist_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        verify_files(target, release)
        return target
    require(upload is not None and not upload.is_symlink() and not (upload / "All").is_symlink(),
            "missing or linked upload")
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        step = Path(tmp) / "in"
        (step / "All").mkdir(parents=True)
        for name in METADATA:
            shutil.copyfile(regular(upload / name), step / name)
        for name in release["packages"]:
            require(re.fullmatch(r"(?:netdata|netdata-agent|os-netdata-repo)-[0-9._]+[.]pkg", name),
                    "bad package name")
            file = step / "All" / name
            shutil.copyfile(regular(upload / "All" / name), file)
            require(checksum(file) == release["files"]["All/" + name], "upload digest conflict")
            obj = objects / name
            if obj.exists():
                require(checksum(regular(obj)) == checksum(file), "immutable package conflict")
                file.unlink()
            else:
                file.rename(obj)
            os.link(obj, file)
        verify_files(step, release)
        step.rename(target)
    return target


def operate(root, channel, action, target=None, expected=None, upload=None):
    link = root / "www" / FEEDS[channel]
    with (root / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prev = publish.read_generation(link, Path(os.path.relpath(root / "releases" / channel, link.parent)))
        if action == "status":
            return prev
        require(prev["generation"] == expected, "stale generation")
        old = prev["version"]
        key = regular(root / ("appliance.pub" if channel == "opnsense" else "freebsd.pub"))
        if expected != "empty":
            require(prev["public_key"] == checksum(key), "trust changed")
        if action == "withdraw":
            require(old and old == target, "wrong withdrawal target")
            publish.switch_generation(root, link, channel, prev, action, old, prev["package"], key, [], 0)
        else:
            feed = plan(root)[channel]
            require(checksum(key) == feed["sha256"], "wrong catalog key")
            # The guest used pkg version -t to approve this exact sequence.
            ordered = {item["id"]: item for item in feed["ordered"]}
            require(target in ordered, "unknown target")
            if channel == "opnsense":
                require(re.fullmatch(r"[0-9a-f]{64}", target), "wrong pair ID")
            else:
                publish.validate_version(channel, target)
            require(len(ordered) == len(feed["ordered"]), "duplicate release")
            ids = list(ordered)
            if action == "rollback":
                require(old in ids and ids.index(target) < ids.index(old), "wrong rollback direction")
                require((root / "signed" / channel / target / "was-active").is_file(), "never active")
            else:
                require(action == "promote" and (old is None or ids.index(target) > ids.index(old)),
                        "wrong promotion direction")
            item = ordered[target]
            directory = import_release(root, channel, item, upload)
            packages = [directory / "All" / name for name in item["packages"]]
            publish.switch_generation(root, link, channel, prev, action, target, item["digest"],
                                      key, packages, 0)
        return publish.read_generation(link, Path(os.path.relpath(root / "releases" / channel, link.parent)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("channel", choices=FEEDS)
    parser.add_argument("action", choices=["status", "promote", "withdraw", "rollback"])
    parser.add_argument("--target")
    parser.add_argument("--expect")
    parser.add_argument("--upload", type=Path)
    args = parser.parse_args()
    state = operate(args.root.resolve(), args.channel, args.action, args.target, args.expect, args.upload)
    print(json.dumps(state, sort_keys=True))


if __name__ == "__main__":
    main()
