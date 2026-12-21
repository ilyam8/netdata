#!/usr/bin/env python3
"""Check the exact GitHub Actions artifact and rebuild the approved FreeBSD candidate."""

import argparse
import json
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import zipfile

import candidate
import release
from publish import require, validate_version

UPSTREAM = "netdata/netdata"
PACKAGE_WORKFLOW = ".github/workflows/freebsd.yml"
MAX_ZIP = 512 << 20


def number(value):
    require(re.fullmatch(r"[1-9][0-9]{0,19}", str(value)), "expected a positive numeric ID")
    return str(value)


def digest(value):
    require(re.fullmatch("[0-9a-f]{64}", value), "expected a SHA-256 digest")
    return value


def api(repository, path, output=None):
    cmd = ["gh", "api", f"repos/{repository}/actions/{path}"]
    if output is None:
        return json.loads(subprocess.check_output(cmd, timeout=60))
    with output.open("xb") as dst:
        subprocess.run(cmd, check=True, stdout=dst, timeout=300)


def current_run(run, repository, workflow, events):
    require(run["head_repository"]["full_name"] == repository and run["path"] == workflow
            and run["event"] in events and run["status"] == "completed" and run["conclusion"] == "success",
            "unexpected producer or unsuccessful run")
    if repository == UPSTREAM:
        require(run["head_branch"] == "master", "expected a master build")


def producer_info(repository, artifact_id, expected, workflow, events):
    artifact = api(repository, "artifacts/" + number(artifact_id))
    require(str(artifact["id"]) == str(artifact_id) and not artifact["expired"]
            and artifact["digest"] == "sha256:" + digest(expected)
            and 0 < artifact["size_in_bytes"] <= MAX_ZIP, "unavailable or mismatched artifact")
    producer = artifact["workflow_run"]
    run = api(repository, "runs/" + number(producer["id"]))
    current_run(run, repository, workflow, events)
    require(run["id"] == producer["id"] and run["head_sha"] == producer["head_sha"],
            "artifact producer mismatch")
    return run, artifact


def refresh(data, artifact_id, expected, *, repository=UPSTREAM,
            workflow=PACKAGE_WORKFLOW, events=("workflow_dispatch", "workflow_run")):
    """A later rerun can supersede an otherwise valid ZIP during provisioning or offline signing."""
    run, artifact = producer_info(repository, artifact_id, expected, workflow, events)
    identity = {"repository": repository, "id": number(run["id"]), "attempt": number(run["run_attempt"])}
    require(identity == data["package_run"] and run["head_sha"] == data["recipe"]
            and artifact["name"] == f"netdata-{data['version']}-freebsd15-amd64-{run['run_attempt']}",
            "superseded release input")
    check_build(data, run)


def download(repository, artifact_id, expected, workflow, events, archive):
    run, artifact = producer_info(repository, artifact_id, expected, workflow, events)
    api(repository, f"artifacts/{artifact_id}/zip", archive)
    require(archive.stat().st_size == artifact["size_in_bytes"] and release.checksum(archive) == expected,
            "downloaded artifact differs from approval")
    return run, artifact["name"]


def unpack(archive, directory, limits):
    """Only copy the expected regular files. Do not follow archive paths or permissions."""
    with zipfile.ZipFile(archive) as source:
        entries = source.infolist()
        require(len(entries) == len(limits) and {e.filename for e in entries} == set(limits),
                "unexpected ZIP inventory")
        directory.mkdir()
        for entry in entries:
            require(stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG)
                    and 0 < entry.file_size <= limits[entry.filename], "invalid ZIP member")
            target = directory / entry.filename
            target.parent.mkdir(parents=True, exist_ok=True)
            with source.open(entry) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            require(target.stat().st_size == entry.file_size, "incomplete ZIP member")


def check_build(data, run):
    build = data["build"]
    if run["event"] != "workflow_run":
        require(build is None, "unexpected Build reference")
        return
    require(build is not None, "missing Build reference")
    upstream = api(UPSTREAM, "runs/" + number(build["id"]))
    require(release.eligible(upstream, UPSTREAM, "true") and str(upstream["run_attempt"]) == build["attempt"],
            "unexpected or stale Build")
    selection = release.select_build(upstream)
    require(selection == {"channel": data["channel"], "artifact": int(build["artifact"])},
            "wrong Build channel or distribution artifact")


def verify_candidate(directory, repository, run, name, subject):
    manifest = directory / "candidate.json"
    require(release.checksum(manifest) == digest(subject), "unexpected candidate digest")
    data = json.loads(manifest.read_bytes())
    version = data["version"]
    validate_version(data["channel"], version)
    attempt = number(run["run_attempt"])
    identity = {"repository": repository, "id": number(run["id"]), "attempt": attempt}
    filename = f"netdata-{version}.pkg"
    require(name == f"netdata-{version}-freebsd15-amd64-{attempt}" and run["head_sha"] == data["recipe"]
            and data["package_run"] == identity, "wrong or superseded package attempt")
    actual = candidate.record(directory, identity, data["build"])
    require(candidate.encode(actual) == manifest.read_bytes(), "candidate evidence differs from record")
    require((directory / "SHA256").read_bytes() == f"{actual['package']}  {filename}\n".encode(),
            "unexpected package checksum file")
    check_build(actual, run)
    return actual


def fetch_candidate(directory, artifact_id, expected, subject, *, repository=UPSTREAM,
                    workflow=PACKAGE_WORKFLOW, events=("workflow_dispatch", "workflow_run")):
    archive = directory.with_suffix(".zip")
    run, name = download(repository, artifact_id, expected, workflow, events, archive)
    match = re.fullmatch(r"netdata-([0-9._]{1,72})-freebsd15-amd64-[1-9][0-9]*", name)
    require(match, "unexpected package artifact name")
    files = {**dict.fromkeys(candidate.EVIDENCE, 1 << 20), "candidate.json": 16384, "SHA256": 256,
             f"netdata-{match[1]}.pkg": 480 << 20}
    unpack(archive, directory, files)
    data = verify_candidate(directory, repository, run, name, subject)
    latest = api(repository, "runs/" + number(run["id"]))
    require(latest["run_attempt"] == run["run_attempt"] and latest["conclusion"] == "success",
            "package run changed during download")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact-id", required=True)
    parser.add_argument("--artifact-sha256", required=True)
    parser.add_argument("--candidate-sha256", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    data = fetch_candidate(args.output, args.artifact_id, args.artifact_sha256, args.candidate_sha256)
    print("Verified", data["channel"], data["version"], data["package"])


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        sys.exit(f"Candidate check failed. {error}")
