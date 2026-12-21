"""Prepare an unsigned pair or sign an externally approved BSD repository on Actions."""

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import host
import signing_input as inputs
from candidate import encode
from publish import public_identity, require, verify_decision
from release import checksum

sys.path.insert(0, str(host.PAIR.parent))
import pair

WORKFLOW = ".github/workflows/bsd-sign.yml"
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


def decode(value, purpose):
    require(0 < len(value) <= 24576, f"missing or oversized {purpose}")
    try:
        return base64.b64decode(value, validate=True)
    except ValueError:
        raise ValueError(f"invalid base64 for {purpose}") from None


def check_dispatch(env):
    require(env["GITHUB_REPOSITORY"] == inputs.UPSTREAM and env["GITHUB_EVENT_NAME"] == "workflow_dispatch"
            and env["GITHUB_WORKFLOW_REF"] == inputs.UPSTREAM + "/" + WORKFLOW + "@refs/heads/master"
            and env["GITHUB_REF"] == "refs/heads/master" and env["GITHUB_REF_PROTECTED"] == "true"
            and env["GITHUB_RUN_ATTEMPT"] == "1", "expected a new upstream master dispatch")
    require(env["PRODUCT"] in ("freebsd", "opnsense", "assemble"), "invalid target")
    require(env["BSD_SIGNING_ENABLED"] == "true", "BSD signing disabled")


def current_checkout():
    sha = subprocess.check_output(["gh", "api", "repos/netdata/netdata/commits/master", "--jq", ".sha"],
                                  text=True, timeout=60).strip()
    require(sha == os.environ["GITHUB_SHA"], "master changed, dispatch the reviewed revision again")


def pair_producer(run, name):
    require(name == f"bsd-pair-{inputs.number(run['run_attempt'])}" and run["run_attempt"] == 1,
            "wrong or superseded pair artifact")


def unpack_pair(archive, directory, subject, public):
    with zipfile.ZipFile(archive) as source:
        entry = source.getinfo("pair.json")
        require(0 < entry.file_size <= 16384, "oversized pair record")
        record = json.loads(source.read(entry))
    files = {"pair.json": 16384, **{"All/" + name: size for name, size in pair.package_limits(record).items()}}
    inputs.unpack(archive, directory, files)
    manifest = directory / "pair.json"
    require(checksum(manifest) == inputs.digest(subject), "wrong pair digest")
    record = pair.read_record(manifest)
    pair.verify_files(directory, record, public)
    return record


def match_source(record, candidate, subject):
    agent = record["agent"]
    require(agent["candidate"] == subject and agent["input"] == candidate["package"]
            and all(agent[k] == candidate[k] for k in ("channel", "version", "recipe", "source"))
            and agent["qa"] == candidate["evidence"]["qa.txt"], "wrong FreeBSD input for this pair")


def authorize(request, product, subject, approval, approver):
    require(product in ("freebsd", "opnsense"), "no approval during assembly")
    manifest = request / "source" / ("candidate.json" if product == "freebsd" else "pair.json")
    require(checksum(manifest) == inputs.digest(subject), "wrong approval subject")
    (request / "approval.pub").write_bytes(decode(approver, "approval pin"))
    (request / "approval.sig").write_bytes(decode(approval, "approval signature"))
    verify_decision(request / "approval.pub", request / "catalog.pub", manifest, request / "approval.sig")


def seal(work, request, output, product, subject, encoded_key):
    require(product in ("freebsd", "opnsense"), "invalid signing target")
    private = decode(encoded_key, "catalog key")
    host.process(work, request, output, product, subject, private)
    print("Verified Linux stage. Receipt SHA-256", checksum(output / "receipt.json"))


def retain_plugin(record, directory, request):
    # Rebuilding an unchanged component can change bytes under the same name.
    plugin = request / "retained"
    plugin.mkdir()
    (plugin / "plugin.json").write_bytes(encode(record["plugin"]))
    filename = f"{pair.PLUGIN}-{record['plugin']['version']}.pkg"
    shutil.copyfile(directory / "All" / filename, plugin / filename)


def selection(env):
    product = env["PRODUCT"]
    candidate_id = inputs.digest(env["CANDIDATE_SHA256"])
    artifact = (env["ARTIFACT_ID"], env["ARTIFACT_SHA256"])
    pair_pins = (env["PAIR_ARTIFACT_ID"], env["PAIR_ARTIFACT_SHA256"], env["PAIR_SHA256"])
    require(not any(pair_pins) or all(pair_pins), "supply all three pair identifiers")
    require((product != "opnsense" or all(pair_pins)) and (product != "freebsd" or not any(pair_pins)),
            "wrong pair selection for target")
    return artifact, candidate_id, pair_pins


def candidate_directory(base, product):
    # Appliance signing uses request/source for the pair, keeping the original Agent separately.
    return base / ("original" if product == "opnsense" else "request/source")


def refresh(base, env):
    artifact, candidate_id, pair_pins = selection(env)
    manifest = candidate_directory(base, env["PRODUCT"]) / "candidate.json"
    require(checksum(manifest) == candidate_id, "unexpected candidate digest")
    inputs.refresh(json.loads(manifest.read_bytes()), *artifact)
    if all(pair_pins):
        run, metadata = inputs.producer_info(inputs.UPSTREAM, *pair_pins[:2], WORKFLOW, ("workflow_dispatch",))
        pair_producer(run, metadata["name"])
    current_checkout()


def prepare(base, env):
    current_checkout()
    product = env["PRODUCT"]
    artifact, candidate_id, pair_pins = selection(env)
    base.mkdir(mode=0o700)
    request = base / "request"
    request.mkdir()
    public = request / "catalog.pub"
    public.write_bytes(decode(env["CATALOG_PUBLIC_B64"], "catalog pin"))
    public_identity(public)
    source = request / "source"
    candidate = inputs.fetch_candidate(candidate_directory(base, product), *artifact, candidate_id)
    subject = candidate_id
    if all(pair_pins):
        archive = base / "pair.zip"
        run, name = inputs.download(inputs.UPSTREAM, *pair_pins[:2], WORKFLOW, ("workflow_dispatch",), archive)
        pair_producer(run, name)
        directory = source if product == "opnsense" else base / "previous"
        record = unpack_pair(archive, directory, pair_pins[2], public)
        if product == "opnsense":
            match_source(record, candidate, candidate_id)
            subject = pair_pins[2]
        else:
            retain_plugin(record, directory, request)
    if product != "assemble":
        authorize(request, product, subject, env["APPROVAL_B64"], env["APPROVAL_PUBLIC_B64"])
    else:
        require(not env["APPROVAL_B64"], "approve the pair after assembly")
    print("Selected", product, candidate["version"], subject, "catalog pin", checksum(public), flush=True)
    token = env.pop("GH_TOKEN")
    work = base / "vm"
    host.prepare(work)
    if product == "assemble":
        if not any(pair_pins):
            framework(request)
        output = base / "export"
        host.process(work, request, output, product, subject)
        check_pair(output, public, candidate, candidate_id)
        print("Review pair.json SHA-256", checksum(output / "pair.json"))
    env["GH_TOKEN"] = token
    refresh(base, env)


def check_pair(output, public, candidate, subject):
    record = pair.read_record(output / "pair.json")
    match_source(record, candidate, subject)
    pair.verify_files(output, record, public)


def main():
    check_dispatch(os.environ)
    base = Path(os.environ["RUNNER_TEMP"]) / "bsd-sign"
    if sys.argv[1:] == ["prepare"]:
        prepare(base, os.environ)
    elif sys.argv[1:] == ["sign"]:
        key = os.environ.pop("CATALOG_PRIVATE_B64")
        product = os.environ["PRODUCT"]
        subject = os.environ["PAIR_SHA256" if product == "opnsense" else "CANDIDATE_SHA256"]
        seal(base / "vm", base / "request", base / "export", product, subject, key)
    elif sys.argv[1:] == ["verify"]:
        refresh(base, os.environ)
    else:
        raise ValueError("expected prepare, sign or verify")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        sys.exit(f"BSD release failed. {error}")
