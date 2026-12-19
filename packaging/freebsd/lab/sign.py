#!/usr/bin/env python3
"""Fork rehearsal only. Create disposable authorities and export verified public files."""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tarfile

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import candidate
from publish import ABI, METADATA, checksum, require

OUT = Path("export")
KEYS = Path("/var/run/trial-keys")
PY = [sys.executable, "-B"]
PUBLISH = PY + ["packaging/freebsd/publish.py"]
BUILD = PY + ["packaging/opnsense/pilot_package.py"]
PAIR = PY + ["packaging/opnsense/pair.py"]


def run(cmd, stdin=None):
    print("NETDATA_FREEBSD_COMMAND", shlex.join(map(str, cmd)), flush=True)
    return subprocess.run(cmd, check=True, stdout=subprocess.PIPE, text=True, stdin=stdin).stdout.strip()


def sign(source, signature):
    run(["openssl", "dgst", "-sha256", "-sign", KEYS / "approval", "-out", signature, source])


def emit(plan, feed, version, directory, digest):
    key = OUT / ("appliance.pub" if feed == "opnsense" else "freebsd.pub")
    ordered = plan["feeds"].setdefault(feed, {"sha256": checksum(key), "ordered": []})["ordered"]
    dst = OUT / feed / version
    (dst / "All").mkdir(parents=True)
    names = sorted(p.name for p in (directory / "All").iterdir())
    files = {}
    for name in [*METADATA, *("All/" + p for p in names)]:
        shutil.copyfile(directory / name, dst / name)
        files[name] = checksum(dst / name)
    ordered.append(dict(id=version, packages=names, files=files, digest=digest))
    print("NETDATA_FREEBSD_VERIFIED", feed, version, *names, flush=True)


def enroll(key):
    private = KEYS / key
    run(["openssl", "genrsa", "-out", private, "3072"])
    private.chmod(0o600)
    run(["openssl", "pkey", "-in", private, "-pubout", "-out", OUT / (key + ".pub")])


def main():
    require(os.path.ismount(KEYS), "use a dedicated guest tmpfs")
    OUT.mkdir()
    for name in ("approval", "freebsd", "appliance"):
        enroll(name)
    plan = {"schema": "netdata-publisher-lab-v1", "abi": ABI, "feeds": {}}
    for path in (Path("state"), Path("paired")):
        path.mkdir()
        shutil.copyfile(OUT / "approval.pub", path / "approval.pub")
    original = {
        "nightly": ("2.13.0.654_6", "3184f4d6842a0270a1db7cc5ed571f1a384c3856c6ec661108fd6153068e2cbe"),
        "stable": ("2.13.1_6", "dfd2e930ba2a180a0013d5abf06e5bb5d5f5527239c29bf76c96e364aaf82124"),
        "upgrade": ("2.13.1_7", None),
    }
    for label, (expected, pin) in original.items():
        src = Path("input") / label
        doc = src / "candidate.json"
        if pin:
            require(checksum(doc) == pin, "unexpected candidate digest")
        job = {"repository": Path("input/repository").read_text().strip(),
               "id": "50361042359" if pin else "50486321817", "attempt": "1"}
        data = candidate.record(src, job, None)
        require(data["version"] == expected and candidate.encode(data) == doc.read_bytes(),
                "unexpected candidate or evidence")
        channel, version, digest = data["channel"], data["version"], data["package"]
        pkg = src / f"netdata-{version}.pkg"
        require(checksum(pkg) == digest, "archive mismatch")
        sign(doc, src / "approval.sig")
        flags = ["--root", "state", "--channel", channel, "--public-key", OUT / "freebsd.pub",
                 "--version", version, "--sha256", digest]
        run(PUBLISH + ["stage", *flags, "--package", pkg, "--signing-key", KEYS / "freebsd",
                       "--approval", src / "approval.sig"])
        current = json.loads(run(PUBLISH + ["status", "--root", "state", "--channel", channel]))
        run(PUBLISH + ["promote", *flags, "--expect", current["generation"]])
        emit(plan, channel, version, Path("state/signed") / channel / version, digest)

    pub = OUT / "appliance.pub"
    # Each lab package embeds its own trust anchor. Give both trial builds fresh identities.
    makefile = Path("packaging/opnsense/vendor/netdata-repo/Makefile")
    template = makefile.read_text()
    require(template.count("0.7.12") == 1, "review the new bootstrap version")
    for label, number in (("nightly", 20), ("stable", 21)):
        makefile.write_text(template.replace("0.7.12", f"0.7.{number}"))
        run(BUILD + ["plugin", "--framework", "framework", "--public-key", pub, "--output", "plugin-" + label])
        src = Path("input") / label
        doc = src / "candidate.json"
        with doc.open("rb") as stream:
            run(BUILD + ["agent", "--input", src, "--candidate-sha256", checksum(doc),
                         "--output", "agent-" + label], stream)
        directory = Path("pair-" + label)
        identity = run(PAIR + ["assemble", "--agent", "agent-" + label, "--plugin", "plugin-" + label,
                               "--public-key", pub, "--output", directory])
        require(identity == checksum(directory / "pair.json"), "pair mismatch")
        sign(directory / "pair.json", directory / "approval.sig")
        flags = ["--root", "paired", "--pair-id", identity, "--public-key", pub]
        run(PAIR + ["stage", *flags, "--input", directory, "--signing-key", KEYS / "appliance",
                    "--approval", directory / "approval.sig"])
        current = json.loads(run(PAIR + ["status", "--root", "paired"]))
        run(PAIR + ["promote", *flags, "--expect", current["generation"]])
        emit(plan, "opnsense", identity, Path("paired/signed/opnsense-26.7") / identity, identity)
    manifest = OUT / "plan.json"
    manifest.write_bytes(candidate.encode(plan))
    sign(manifest, OUT / "plan.sig")
    for name in ("approval.pub", "appliance.pub", "freebsd.pub", "plan.json"):
        print("NETDATA_FREEBSD_PIN", name, checksum(OUT / name), flush=True)
    with tarfile.open("/dev/vtbd2", "w|") as archive:
        for path in sorted(OUT.rglob("*")):
            if path.is_file():
                archive.add(path, arcname=str(path.relative_to(OUT)), recursive=False)


if __name__ == "__main__":
    main()
