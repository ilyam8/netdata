"""The signing entry point must reject ineligible runs and mismatched approval subjects."""

import base64
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "signing"))
import signing_job as job
from candidate import encode
from release import checksum


def b64(data):
    return base64.b64encode(data).decode()


def dispatch():
    return dict(GITHUB_REPOSITORY="netdata/netdata", GITHUB_EVENT_NAME="workflow_dispatch",
                GITHUB_WORKFLOW_REF="netdata/netdata/.github/workflows/bsd-sign.yml@refs/heads/master",
                GITHUB_REF="refs/heads/master", GITHUB_REF_PROTECTED="true",
                GITHUB_RUN_ATTEMPT="1", PRODUCT="freebsd", BSD_SIGNING_ENABLED="true")


class SigningJobTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_only_new_protected_master_dispatch(self):
        job.check_dispatch(dispatch())
        for field, value in (("GITHUB_REPOSITORY", "fork/project"), ("GITHUB_EVENT_NAME", "push"),
                             ("GITHUB_REF", "refs/heads/feature"), ("GITHUB_REF_PROTECTED", "false"),
                             ("GITHUB_WORKFLOW_REF", "caller"), ("GITHUB_RUN_ATTEMPT", "2"), ("PRODUCT", "other"), ("BSD_SIGNING_ENABLED", "")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                job.check_dispatch({**dispatch(), field: value})
        with patch.dict(os.environ, GITHUB_SHA="a"*40), patch.object(job.subprocess, "check_output",
                                                                      return_value="b"*40):
            with self.assertRaisesRegex(ValueError, "master changed"):
                job.current_checkout()

    def key(self, name):
        key = self.root / name
        subprocess.run(["openssl", "genrsa", "-out", key, "2048"], check=True, capture_output=True)
        return key, subprocess.check_output(["openssl", "pkey", "-in", key, "-pubout"])

    def test_external_signature_and_secret_scope(self):
        key, public = self.key("catalog")
        review, approver = self.key("approval")
        request = self.root / "request"
        (request / "source").mkdir(parents=True)
        (request / "catalog.pub").write_bytes(public)
        manifest = request / "source/candidate.json"
        manifest.write_bytes(encode({"fixture": 1}))
        signature = subprocess.check_output(["openssl", "dgst", "-sha256", "-sign", review, manifest])
        subject = checksum(manifest)
        job.authorize(request, "freebsd", subject, b64(signature), b64(approver))
        with self.assertRaisesRegex(ValueError, "separate"):
            job.authorize(request, "freebsd", subject, b64(signature), b64(public))
        with self.assertRaisesRegex(ValueError, "approval failed"):
            job.authorize(request, "freebsd", subject, b64(b"changed"), b64(approver))
        with self.assertRaisesRegex(ValueError, "wrong approval subject"):
            job.authorize(request, "freebsd", "0"*64, b64(signature), b64(approver))
        with self.assertRaisesRegex(ValueError, "catalog key"):
            job.seal(self.root, request, self.root / "result", "freebsd", subject, "")
        with patch.dict(os.environ, {**dispatch(), "RUNNER_TEMP": str(self.root),
                                     "CANDIDATE_SHA256": subject, "CATALOG_PRIVATE_B64": b64(key.read_bytes())}), \
                patch.object(sys, "argv", ["signing_job.py", "sign"]), patch.object(job, "seal") as seal:
            job.main()
            self.assertNotIn("CATALOG_PRIVATE_B64", os.environ)
            self.assertEqual(seal.call_args.args[3:5], ("freebsd", subject))

    def test_prepare_verifies_approval_and_rechecks_after_provisioning(self):
        _, public = self.key("catalog")
        review, approver = self.key("approval")
        message = encode({"version": "2.13.1_7"})
        manifest = self.root / "candidate.json"
        manifest.write_bytes(message)
        signature = subprocess.check_output(["openssl", "dgst", "-sha256", "-sign", review, manifest])
        env = dict(**dispatch(), CANDIDATE_SHA256=checksum(manifest), ARTIFACT_ID="55", ARTIFACT_SHA256="f"*64,
                   CATALOG_PUBLIC_B64=b64(public), APPROVAL_PUBLIC_B64=b64(approver),
                   PAIR_ARTIFACT_ID="", PAIR_ARTIFACT_SHA256="", PAIR_SHA256="", APPROVAL_B64=b64(b"bad"),
                   GH_TOKEN="synthetic")

        def fetch(directory, *args):
            directory.mkdir()
            (directory / "candidate.json").write_bytes(message)
            return {"version": "2.13.1_7"}

        def provision(work):
            self.assertNotIn("GH_TOKEN", env)
            self.assertNotIn("CATALOG_PRIVATE_B64", env)
            work.mkdir()

        with patch.object(job, "current_checkout"), patch.object(job.inputs, "fetch_candidate", side_effect=fetch), \
                patch.object(job.host, "prepare", side_effect=provision) as create, \
                patch.object(job.inputs, "refresh", side_effect=ValueError("superseded")) as refresh:
            with self.assertRaisesRegex(ValueError, "approval failed"):
                job.prepare(self.root / "invalid", env)
            create.assert_not_called()
            env["APPROVAL_B64"] = b64(signature)
            with self.assertRaisesRegex(ValueError, "superseded"):
                job.prepare(self.root / "valid", env)
            create.assert_called_once()
            refresh.assert_called_once()
            self.assertFalse((self.root / "valid/export").exists())

    def test_pair_zip_matches_original_source_and_public_key(self):
        pub = self.root / "catalog.pub"
        pub.write_bytes(b"fixture")
        source = {"version": "2.13.1_7", "channel": "stable", "package": "b"*64,
                  "source": "a"*40, "recipe": "c"*40, "evidence": {"qa.txt": "e"*64}}
        files = {"All/netdata-agent-2.13.1_7.pkg": b"agent", "All/os-netdata-repo-0.7.12.pkg": b"plugin"}
        for path, data in files.items():
            (self.root / Path(path).name).write_bytes(data)
        agent = dict(version=source["version"], channel="stable", source=source["source"], recipe=source["recipe"],
                     sha256=checksum(self.root / "netdata-agent-2.13.1_7.pkg"), qa="e"*64, builder="d"*64,
                     candidate="f"*64, input=source["package"])
        plugin = dict(version="0.7.12", framework=job.pair.build.FRAMEWORK, source="a"*64, key=checksum(pub),
                      sha256=checksum(self.root / "os-netdata-repo-0.7.12.pkg"))
        record = encode(dict(schema=1, series="26.7", abi="FreeBSD:15:amd64", agent=agent, plugin=plugin))
        manifest = self.root / "pair.json"
        manifest.write_bytes(record)
        archive = self.root / "artifact.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("pair.json", record)
            for path, data in files.items():
                z.writestr(path, data)
        pair = job.unpack_pair(archive, self.root / "pair", checksum(manifest), pub)
        job.match_source(pair, source, agent["candidate"])
        job.retain_plugin(pair, self.root / "pair", self.root)
        self.assertEqual((self.root / "retained/plugin.json").read_bytes(), encode(plugin))
        self.assertEqual((self.root / "retained/os-netdata-repo-0.7.12.pkg").read_bytes(), b"plugin")
        for field in ("version", "recipe", "source", "channel", "package"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "wrong FreeBSD"):
                job.match_source(pair, {**source, field: "other"}, agent["candidate"])
        with self.assertRaisesRegex(ValueError, "wrong pair"):
            job.unpack_pair(archive, self.root / "other", "0"*64, pub)
        pub.write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            job.unpack_pair(archive, self.root / "third", checksum(manifest), pub)

    def test_pair_rejects_retried_or_unrelated_artifacts(self):
        job.pair_producer({"run_attempt": 1}, "bsd-pair-1")
        for attempt, name in [(1, "bsd-pair-2"), (2, "bsd-pair-2"), (1, "bsd-signed-opnsense-44-1")]:
            with self.assertRaisesRegex(ValueError, "wrong or superseded"):
                job.pair_producer({"run_attempt": attempt}, name)
