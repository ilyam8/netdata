"""Rehearse release signing with public builds and temporary keys. Never deploy from this job."""

import base64
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

import host
import signing_input
import signing_job
from publish import require
from release import checksum


def enroll(key, public):
    subprocess.run(["openssl", "genrsa", "-out", key, "3072"], check=True)
    key.chmod(0o600)
    subprocess.run(["openssl", "pkey", "-in", key, "-pubout", "-out", public], check=True)
    print("Disposable public key SHA-256", public.name, checksum(public), flush=True)


def sign(work, keys, request, product, manifest):
    signature = request / "external.sig"
    subprocess.run(["openssl", "dgst", "-sha256", "-sign", keys / "approval", "-out",
                    signature, manifest], check=True)
    subject = checksum(manifest)
    pin = base64.b64encode((work / "approval.pub").read_bytes()).decode()
    output = work / ("checked-" + product)
    try:
        signing_job.authorize(request, product, subject, "YmFk", pin)
    except ValueError as error:
        require(str(error) == "release approval failed" and not output.exists(), "unexpected failure mode")
        print("Rejected incorrect approval for", product, flush=True)
    else:
        raise ValueError("invalid approval accepted")
    signing_job.authorize(request, product, subject, base64.b64encode(signature.read_bytes()).decode(), pin)
    signing_job.seal(work, request, output, product, subject,
                     base64.b64encode((keys / product).read_bytes()).decode())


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
            signing_job.framework(request)
        with tempfile.TemporaryDirectory(dir="/dev/shm") as memory:
            keys = Path(memory)
            enroll(keys / "approval", work / "approval.pub")
            enroll(keys / product, request / "catalog.pub")
            if product == "opnsense":
                host.process(work, request, base / "assembled", "assemble", subject)
                signing_job.check_pair(base / "assembled", request / "catalog.pub", result, subject)
                # Transport the unsigned pair as a ZIP and consume it like a separate signing run.
                archive = base / "pair.zip"
                assembled = base / "assembled"
                pair_id = checksum(assembled / "pair.json")
                with zipfile.ZipFile(archive, "w") as out:
                    for path in assembled.rglob("*"):
                        if path.is_file():
                            out.write(path, path.relative_to(assembled))
                pair = base / "pair"
                pair.mkdir()
                shutil.copyfile(request / "catalog.pub", pair / "catalog.pub")
                record = signing_job.unpack_pair(archive, pair / "source", pair_id, pair / "catalog.pub")
                signing_job.match_source(record, result, subject)
                signing_job.retain_plugin(record, pair / "source", request)
                host.process(work, request, base / "reused", "assemble", subject)
                signing_job.check_pair(base / "reused", request / "catalog.pub", result, subject)
                require(checksum(base / "reused/pair.json") == pair_id, "plugin reuse changed the pair")
                print("Verified retained plugin and identical pair", pair_id, flush=True)
                request = pair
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
        os.environ["GH_TOKEN"] = token
        signing_input.refresh(result, *artifact, **options)
        print("Verified disposable export and rechecked the package after signing. No deployment.", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        sys.exit(f"Rehearsal failed. {error}")
