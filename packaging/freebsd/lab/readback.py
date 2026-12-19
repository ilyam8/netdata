"""Read the fixed signing trial outputs. Do not extract arbitrary guest paths."""
from pathlib import Path
import re
import shutil
import sys
import tarfile

import deploy
from deploy import require


def read(disk, destination):
    destination.mkdir()
    with tarfile.open(disk, "r:") as archive:
        for i, member in enumerate(archive):
            name = member.name
            require(i < 48 and member.isfile() and 0 < member.size <= 100 << 20, "invalid guest member")
            require(re.fullmatch(
                r"(?:(?:approval|freebsd|appliance)\.pub|plan\.(?:json|sig)|"
                r"(?:opnsense|stable|nightly)/[0-9a-f][0-9a-f._]*/"
                r"(?:meta(?:\.conf)?|(?:data|packagesite)\.pkg|"
                r"All/(?:netdata|netdata-agent|os-netdata-repo)-[0-9._]+\.pkg))", name), "unexpected output")
            path = destination / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as src, path.open("xb") as dst:
                shutil.copyfileobj(src, dst)
    feeds = deploy.plan(destination)
    expected = {"approval.pub", "appliance.pub", "freebsd.pub", "plan.sig", "plan.json"}
    for channel, count in (("stable", 2), ("nightly", 1), ("opnsense", 2)):
        releases = feeds[channel]["ordered"]
        deploy.require(len(releases) == count, "incomplete guest response")
        for item in releases:
            require(re.fullmatch(r"[a-f0-9][0-9a-f._]*", item["id"]), "bad release ID")
            path = destination / channel / item["id"]
            deploy.verify_files(path, item)
            expected.update(f"{channel}/{item['id']}/{file}" for file in item["files"])
    deploy.require({str(p.relative_to(destination)) for p in destination.rglob("*") if p.is_file()} == expected,
                   "unexpected extra output")


if __name__ == "__main__":
    read(sys.argv[1], Path("public-export"))
