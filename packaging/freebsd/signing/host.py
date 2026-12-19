"""Boot a clean FreeBSD signer, read a bounded export and exercise the Linux importer."""

import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import candidate
from publish import METADATA, require, verify_decision
from release import checksum
from signing_input import digest

IMAGE = "FreeBSD-15.1-RELEASE-amd64-BASIC-CLOUDINIT-zfs.qcow2"
IMAGE_SHA = "4159e137d4a78f46b62d3523edd9a4dc79fd0cdcf17e34e531342f52333f4131"
BASE = "https://download.freebsd.org/releases/VM-IMAGES/15.1-RELEASE/amd64/Latest/"
PAIR = HERE.parent / "opnsense/pair.py"


def boot(work, disk, source, output=None, key=None):
    """Only provisioning gets a NIC. Never forward the serial console to the Actions log."""
    drives = [f"file={disk},format=qcow2,discard=unmap", f"file={source},format=raw,readonly=on"]
    if output is None:
        require(key is None, "no keys during preparation")
        extra = ["-cdrom", str(work / "seed.iso"), "-nic", "user,model=virtio-net-pci"]
    else:
        with output.open("xb") as dst:
            dst.truncate(1024 << 20)
        drives.append(f"file={output},format=raw")
        extra = ["-nic", "none"]
        if key is not None:
            drives.append(f"file={key},format=raw,readonly=on")
    cmd = ["timeout", "-k", "30s", "18m", "qemu-system-x86_64", "-accel", "kvm", "-cpu", "host",
           "-smp", "4", "-m", "8192", "-display", "none", "-serial", "stdio", "-monitor", "none",
           "-device", "virtio-rng-pci", *extra]
    for drive in drives:
        cmd.extend(["-drive", "if=virtio," + drive])
    print("Booting FreeBSD for", "provisioning" if output is None else "offline processing", flush=True)
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    serial = result.stdout.replace(b"\r", b"")
    require(result.returncode == 0, f"guest process exited with status {result.returncode}")
    require(re.findall(rb"^NETDATA_FREEBSD_EXIT=([0-9]+)$", serial, re.M) == [b"0"],
            "guest did not confirm successful shutdown")
    if output is None:
        require(b"NETDATA_FREEBSD_TOOLS " in serial, "guest tools not installed")
        return None
    ids = re.findall(rb"^NETDATA_FREEBSD_RESULT ([0-9a-f]{64})$", serial, re.M)
    require(len(ids) == 1, "missing or ambiguous guest result")
    return ids[0].decode()


def prepare(work):
    work.mkdir(mode=0o700)
    image = work / IMAGE
    compressed = work / (IMAGE + ".xz")
    subprocess.run(["curl", "-fsSL", "--retry", "3", "--max-time", "420", BASE + compressed.name,
                    "-o", compressed], check=True)
    require(checksum(compressed) == IMAGE_SHA, "wrong FreeBSD image digest")
    subprocess.run(["xz", "-d", compressed], check=True)
    subprocess.run(["qemu-img", "resize", image, "16G"], check=True)
    seed = work / "seed"
    seed.mkdir()
    shutil.copyfile(HERE / "user-data", seed / "user-data")
    (seed / "meta-data").write_text("instance-id: bsd-signer\nlocal-hostname: bsd-signer\n")
    subprocess.run(["genisoimage", "-quiet", "-rock", "-joliet", "-V", "cidata",
                    "-o", work / "seed.iso", seed], check=True)
    source = work / "tools.tar"
    with tarfile.open(source, "w") as archive:
        for path in [HERE.parent / "release_info.py", *HERE.glob("*.py"), HERE / "user-data",
                     HERE / "signing/guest.py", HERE.parent / "opnsense"]:
            archive.add(path, arcname=str(path.relative_to(HERE.parent.parent)))
        archive.add(HERE / "signing/guest.sh", arcname="packaging/freebsd/guest.sh")
    boot(work, image, source)


def read_output(disk, destination, operation):
    # Never extract guest-selected paths. Only pass known files to the publisher.
    require(operation in ("assemble", "freebsd", "opnsense"), "unknown operation")
    limits = {} if operation == "freebsd" else {"pair.json": 16384}
    if operation != "assemble":
        limits.update(dict.fromkeys(METADATA, 16 << 20))
        limits.update({"receipt.json": 16384, "receipt.sig": 16384})
    if operation == "opnsense":
        limits["approval.sig"] = 16384
    if operation == "freebsd":
        limits.update({"evidence/" + n: 1 << 20 for n in candidate.EVIDENCE})
        limits.update({"evidence/approval.sig": 16384, "evidence/candidate.json": 16384})
    packages = {"netdata"} if operation == "freebsd" else {"netdata-agent", "os-netdata-repo"}
    destination.mkdir()
    with tarfile.open(disk, "r:") as archive:
        for member in archive:
            match = re.fullmatch(r"All/(netdata|netdata-agent|os-netdata-repo)-[0-9._]{1,72}\.pkg", member.name)
            if match and match[1] in packages:
                packages.remove(match[1])
                limit = 480 << 20
            else:
                limit = limits.pop(member.name, 0)
            require(member.isfile() and 0 < member.size <= limit, "unexpected guest file")
            path = destination / member.name
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as src, path.open("xb") as dst:
                shutil.copyfileobj(src, dst)
    require(not limits and not packages, "incomplete guest output")


def check_export(request, output, info, identity):
    operation = info["operation"]
    if operation == "assemble":
        require(checksum(output / "pair.json") == identity, "wrong assembly record")
        agent = json.loads((output / "pair.json").read_bytes())["agent"]
        original = request / "source/candidate.json"
        require(checksum(original) == info["subject"] == agent["candidate"]
                and json.loads(original.read_bytes())["package"] == agent["input"],
                "pair differs from selected candidate")
        return
    require(checksum(output / "receipt.json") == identity, "wrong guest receipt")
    with tempfile.TemporaryDirectory() as state:
        shutil.copyfile(request / "approval.pub", Path(state) / "approval.pub")
        args = ["stage", "--root", state, "--input", output, "--public-key", request / "catalog.pub"]
        if operation == "freebsd":
            require(checksum(output / "evidence/candidate.json") == info["subject"], "substituted candidate")
            data = json.loads((request / "source/candidate.json").read_bytes())
            cmd = [HERE / "publish.py", *args, "--version", data["version"],
                   "--channel", data["channel"], "--sha256", data["package"]]
        else:
            cmd = [PAIR, *args, "--pair-id", info["subject"]]
        subprocess.run([sys.executable, "-B", *cmd], check=True)


def process(work, request, output, operation, subject, private=None):
    require(operation in ("freebsd", "opnsense", "assemble"), "unknown operation")
    info = {"operation": operation, "subject": digest(subject)}
    manifest = request / "source" / ("pair.json" if operation == "opnsense" else "candidate.json")
    require(checksum(manifest) == subject, "wrong approval subject")
    require((operation == "assemble") == (private is None), "invalid signing mode")
    if private is not None:
        verify_decision(request / "approval.pub", request / "catalog.pub", manifest, request / "approval.sig")
    require(not output.exists(), "use a new export destination")
    with tempfile.TemporaryDirectory(dir=work) as tmp, tempfile.TemporaryDirectory(dir="/dev/shm") as memory:
        temp = Path(tmp)
        image = temp / "guest.qcow2"
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2", "-b",
                        (work / IMAGE).resolve(), image], check=True)
        disk = temp / "input.tar"
        with tarfile.open(disk, "w") as archive:
            (request / "request.json").write_bytes(candidate.encode(info))
            names = ["request.json", "source", "catalog.pub"]
            if operation == "assemble":
                names.append("retained" if (request / "retained").is_dir() else "framework")
            else:
                names += ["approval.pub", "approval.sig"]
            for name in names:
                archive.add(request / name, arcname=name)
        key = None
        if private is not None:
            key = Path(memory) / "key.tar"
            with tarfile.open(key, "w") as archive:
                entry = tarfile.TarInfo("catalog.key")
                entry.mode = 0o600
                entry.size = len(private)
                archive.addfile(entry, io.BytesIO(private))
        raw = temp / "export.tar"
        identity = boot(work, image, disk, raw, key)
        bundle = temp / "bundle"
        read_output(raw, bundle, operation)
        check_export(request, bundle, info, identity)
        bundle.rename(output)
    print("Checked", operation, identity)
