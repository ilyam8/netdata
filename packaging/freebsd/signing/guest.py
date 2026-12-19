"""Run one native operation on an offline clone of the prepared signer."""

import json
from pathlib import Path
import subprocess
import sys
import tarfile

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from publish import require
from release import checksum

PAIR = HERE.parent / "opnsense/pair.py"
COMPONENT = PAIR.with_name("pilot_package.py")
KEY = Path("/var/run/bsd-signing/catalog.key")


def execute(request, output, key=KEY):
    info = json.loads((request / "request.json").read_bytes())
    public = request / "catalog.pub"
    source = request / "source"
    options = ["--public-key", public, "--output", output]
    if info["operation"] == "assemble":
        require(not key.exists(), "pair assembly must run without a signing key")
        plugin = request / "plugin"
        agent = request / "agent"
        with (source / "candidate.json").open("rb") as record:
            subprocess.run([sys.executable, "-B", COMPONENT, "agent", "--input", source,
                            "--candidate-sha256", info["subject"], "--output", agent], stdin=record, check=True)
        if (request / "retained").is_dir():
            plugin = request / "retained"
        else:
            subprocess.run([sys.executable, "-B", COMPONENT, "plugin", "--framework", request / "framework",
                            "--public-key", public, "--output", plugin], check=True)
        subprocess.run([sys.executable, "-B", PAIR, "assemble", "--agent", agent, "--plugin", plugin,
                        *options], check=True)
        return checksum(output / "pair.json")

    options += ["--approval", request / "approval.sig", "--approval-key", request / "approval.pub",
                "--signing-key", key]
    if info["operation"] == "freebsd":
        require(checksum(source / "candidate.json") == info["subject"], "wrong release")
        data = json.loads((source / "candidate.json").read_bytes())
        version = data["version"]
        cmd = [HERE / "publish.py", "sign", "--channel", data["channel"], "--version", version,
               "--sha256", data["package"], "--package", source / f"netdata-{version}.pkg"]
    else:
        require(info["operation"] == "opnsense", "invalid operation")
        cmd = [PAIR, "sign", "--input", source, "--pair-id", info["subject"]]
    subprocess.run([sys.executable, "-B", *cmd, *options], check=True)
    return checksum(output / "receipt.json")


if __name__ == "__main__":
    result = Path("result")
    identity = execute(Path("request").resolve(), result.resolve())
    with tarfile.open("/dev/vtbd2", "w|") as archive:
        for path in sorted(result.rglob("*")):
            if path.is_file() and not path.is_symlink():
                archive.add(path, arcname=str(path.relative_to(result)), recursive=False)
    print("NETDATA_FREEBSD_RESULT", identity, flush=True)
