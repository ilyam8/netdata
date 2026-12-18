#!/usr/bin/env python3
"""Read only the expected files from the guest disk, then verify the candidate."""

import json
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

from release import checksum


def read_disk(disk, destination):
    limits = {"netdata.pkg": 480 << 20, "SHA256": 65, "packages.txt": 1 << 20, "qa.txt": 1 << 20}
    with tarfile.open(disk, "r:") as archive:
        for member in archive:
            limit = limits.pop(member.name, 0)
            if not member.isfile() or not 0 < member.size <= limit:
                raise ValueError(f"unexpected, oversized or duplicate guest file: {member.name!r}")
            with archive.extractfile(member) as src, (destination / member.name).open("xb") as dst:
                shutil.copyfileobj(src, dst)
    if limits:
        raise ValueError(f"missing guest outputs: {sorted(limits)}")


def verify_package(package, package_version):
    metadata = json.loads(subprocess.check_output(["tar", "-xOf", str(package), "+COMPACT_MANIFEST"]))
    expected = {"name": "netdata", "origin": "net-mgmt/netdata", "abi": "FreeBSD:15:amd64",
                "prefix": "/usr/local", "version": package_version}
    for key, value in expected.items():
        if metadata.get(key) != value:
            raise ValueError(f"unexpected package {key}, expected {value}")
    if any(dep.startswith(("python", "py3")) for dep in metadata["deps"]):
        raise ValueError("unexpected Python runtime dependency")


def export(disk, destination, package_version, version):
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2,3}(?:_[0-9]+)?", package_version):
        raise ValueError("invalid package version")
    destination.mkdir()
    read_disk(disk, destination)
    package = destination / "netdata.pkg"
    digest = checksum(package)
    receipt = destination / "SHA256"
    if receipt.read_bytes() != f"{digest}\n".encode():
        raise ValueError("the exported package differs from the guest checksum")
    qa = (destination / "qa.txt").read_text().splitlines()
    required = ("qa=pass", f"release={version}", f"live_version={version}",
                f"package_version={package_version}", "helper_permissions=pass", "python_d=absent",
                "service_upgrade=pass")
    if any(qa.count(line) != 1 for line in required):
        raise ValueError("guest QA is missing or does not match the requested release")
    verify_package(package, package_version)
    target = destination / f"netdata-{package_version}.pkg"
    package.rename(target)
    receipt.write_text(f"{digest}  {target.name}\n")


if __name__ == "__main__":
    export(Path(sys.argv[1]), Path("artifacts"), sys.argv[2], sys.argv[3])
