"""Rehearse release signing with public builds and temporary keys. Never deploy from this job."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import host
import signing_input
from publish import require
from release import checksum

FRAMEWORK = "fcf2bd2b1b4b40bcee33c24f4109c658866897ec"


def framework(work):
    url = f"https://codeload.github.com/opnsense/plugins/tar.gz/{FRAMEWORK}"
    archive = work / "framework.tar.gz"
    subprocess.run(["curl", "-fsSL", "--retry", "3", "--max-time", "120", url, "-o", archive], check=True)
    target = work / "framework"
    target.mkdir()
    # pilot_package.py additionally checks the tree digest before invoking make.
    subprocess.run(["tar", "-xz", "-f", archive, "-C", target, "--strip-components=1",
                    "--wildcards", "*/Mk/*", "*/Templates/*", "*/Keywords/*"], check=True)


def enroll(key, public):
    subprocess.run(["openssl", "genrsa", "-out", key, "3072"], check=True)
    key.chmod(0o600)
    subprocess.run(["openssl", "pkey", "-in", key, "-pubout", "-out", public], check=True)
    print("Disposable public key SHA-256", public.name, checksum(public), flush=True)


def sign(work, keys, request, product, manifest):
    signature = request / "approval.sig"
    shutil.copyfile(work / "approval.pub", request / "approval.pub")
    subprocess.run(["openssl", "dgst", "-sha256", "-sign", keys / "approval", "-out",
                    signature, manifest], check=True)
    # Exercise refusal before the key-bearing VM can start.
    key = (keys / product).read_bytes()
    signature.rename(request / "original.sig")
    signature.write_bytes(b"invalid")
    output = work / ("checked-" + product)
    try:
        host.process(work, request, output, product, checksum(manifest), key)
    except ValueError as error:
        require(str(error) == "release approval failed" and not output.exists(), "unexpected failure mode")
        print("Rejected incorrect approval for", product, flush=True)
    else:
        raise ValueError("invalid approval accepted")
    (request / "original.sig").replace(signature)
    host.process(work, request, output, product, checksum(manifest), key)


def main():
    repository = os.environ["GITHUB_REPOSITORY"]
    product = os.environ["TARGET"]
    require(product in ("opnsense", "freebsd"), "unexpected target")
    options = {}
    if repository != signing_input.UPSTREAM:
        require(os.environ["IS_FORK"] == "true", "expected a fork")
        workflow = os.environ["FIXTURE_WORKFLOW"]
        require(workflow in (".github/workflows/freebsd-check.yml", ".github/workflows/freebsd-split-build.yml"),
                "unknown fixture workflow")
        options = dict(repository=repository, workflow=workflow, events=("push",))
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"]) as tmp:
        base = Path(tmp)
        work = base / "vm"
        request = base / "request"
        request.mkdir()
        subject = os.environ["CANDIDATE_SHA256"]
        artifact = (os.environ["ARTIFACT_ID"], os.environ["ARTIFACT_SHA256"])
        result = signing_input.fetch_candidate(request / "source", *artifact, subject, **options)
        print("Checked", result["channel"], result["version"], result["package"], flush=True)
        token = os.environ.pop("GH_TOKEN")
        host.prepare(work)
        if product == "opnsense":
            framework(request)
        with tempfile.TemporaryDirectory(dir="/dev/shm") as memory:
            keys = Path(memory)
            enroll(keys / "approval", work / "approval.pub")
            enroll(keys / product, request / "catalog.pub")
            if product == "opnsense":
                host.process(work, request, base / "assembled", "assemble", subject)
                request = base / "pair"
                request.mkdir()
                (base / "assembled").rename(request / "source")
                shutil.copyfile(base / "request/catalog.pub", request / "catalog.pub")
                manifest = request / "source/pair.json"
            else:
                manifest = request / "source/candidate.json"
            # Keep Actions access out of guest processes, including provisioning.
            os.environ["GH_TOKEN"] = token
            try:
                signing_input.refresh(result, *artifact, **options)
            finally:
                del os.environ["GH_TOKEN"]
            sign(work, keys, request, product, manifest)
        print("Verified disposable export with the Linux publisher. No deployment.", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        sys.exit(f"Rehearsal failed. {error}")
