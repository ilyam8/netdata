"""Publisher state transitions. Native signature and client checks run on FreeBSD."""

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import candidate
import publish


class PublisherTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "state"
        self.key = self.base / "test.key"
        self.public = self.base / "test.pub"
        subprocess.run(["openssl", "genrsa", "-out", self.key, "2048"], check=True, capture_output=True)
        subprocess.run(["openssl", "pkey", "-in", self.key, "-pubout", "-out", self.public],
                       check=True, capture_output=True)
        self.after = 2000000000
        self.root.mkdir()
        self.key.chmod(0o600)
        self.approver = self.base / "review.pem"
        subprocess.run(["openssl", "genrsa", "-out", self.approver, "2048"], check=True, capture_output=True)
        subprocess.run(["openssl", "pkey", "-in", self.approver, "-pubout", "-out", self.root / "approval.pub"],
                       check=True, capture_output=True)
        self.calls = []
        native = patch.object(publish, "native", side_effect=self.pkg)
        self.addCleanup(native.stop)
        native.start()

    def pkg(self, *args):
        self.calls.append(args)
        if args[0] == "version":
            return ">" if args[2].endswith("_1") else "<"
        if args[0] == "repo":
            for name in publish.METADATA:
                (Path(args[-1]) / name).write_bytes(name.encode())
            return ""
        config = Path(args[1]) / "check.conf"
        self.assertEqual(json.loads(config.read_text())["NetdataCheck"]["signature_type"], "pubkey")
        repo = config.parent.parent / "repo"
        self.assertEqual(len(list(repo.glob("*.pkg"))), 1)
        package, = (repo / "All").glob("*.pkg")
        if "rquery" in args:
            return f"netdata {package.stem[8:]} {publish.ABI} net-mgmt/netdata"
        if "fetch" in args:
            fetched = Path(args[-2]) / "All"
            fetched.mkdir(parents=True)
            (fetched / package.name).write_bytes(package.read_bytes())
        return ""

    def candidate(self, version="2.13.1", channel="stable", abi=publish.ABI):
        directory = self.base / channel / version
        directory.mkdir(parents=True, exist_ok=True)
        package = directory / f"netdata-{version}.pkg"
        content = json.dumps({"name": "netdata", "origin": "net-mgmt/netdata", "abi": abi,
                              "prefix": "/usr/local", "version": version, "deps": {}}).encode()
        with tarfile.open(package, "w") as archive:
            entry = tarfile.TarInfo("+COMPACT_MANIFEST")
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
        release, _, revision = version.partition("_")
        if channel == "nightly":
            base, count = release.rsplit(".", 1)
            release = f"{base}-{count}-nightly"
        meta = f"netdata-v{release}.tar.gz 36 {'a' * 64}\n"
        (directory / "Manifest").write_text(meta)
        (directory / "source.txt").write_text(
            f"version=v{release}\nsource={'a'*40}\nrecipe={'b'*40}\nchannel={channel}\n"
            f"package_version={version}\nrevision={revision or '0'}\narchive_sha256={'a'*64}\n"
            f"manifest_sha256={publish.checksum(directory / 'Manifest')}\n")
        (directory / "qa.txt").write_text(
            f"release=v{release}\nlive_version=v{release}\npackage_version={version}\n"
            "qa=pass\nhelper_permissions=pass\npython_d=absent\nservice_upgrade=pass\n"
            "service_removal=pass\nintegrity=pass\ndependency_lock=pass\n")
        for name in ("packages.txt", "Manifest.sig", "distinfo"):
            (directory / name).write_text("fixture")
        data = candidate.record(directory, dict(repository="fixture/project", id="123", attempt="1"), None)
        record = directory / "candidate.json"
        record.write_bytes(candidate.encode(data))
        approval = directory / "release.sig"
        subprocess.run(["openssl", "dgst", "-sha256", "-sign", self.approver, "-out", approval, record], check=True)
        return SimpleNamespace(action="stage", root=self.root, channel=channel, version=version,
                               sha256=hashlib.sha256(package.read_bytes()).hexdigest(), package=package,
                               public_key=self.public, signing_key=self.key, expect="empty",
                               approval=approval, after=self.after)

    def head(self, channel="stable"):
        return self.live(channel).readlink().parent.name

    def live(self, channel="stable"):
        return self.root / "www" / channel / publish.ABI

    def activate(self, candidate, expected="empty", action="promote"):
        return publish.publish(SimpleNamespace(**{**vars(candidate), "action": action, "expect": expected}))

    def test_isolation_retries_and_rollback(self):
        first = self.candidate()
        next_release = self.candidate("2.13.1_1")
        nightly = self.candidate("2.13.0.654_1", "nightly")
        for entry in (first, next_release, nightly):
            self.assertEqual(publish.publish(entry), "staged")
        self.assertFalse((self.root / "www").exists())
        self.assertEqual(publish.publish(first), "already staged")
        self.assertEqual(sum(call[0] == "repo" for call in self.calls), 3)
        self.activate(first)
        self.activate(nightly)
        nightly_link = self.live("nightly").readlink()
        self.assertEqual(self.activate(first, self.head()), "already active")
        self.assertFalse((self.live() / "All" / next_release.package.name).exists())
        self.activate(next_release, self.head())
        previous = (self.live() / "data.pkg").stat().st_mtime
        with self.assertRaisesRegex(ValueError, "direction"):
            self.activate(first, self.head())
        self.activate(first, self.head(), "rollback")
        self.assertEqual(publish.current(self.live(), "stable")["version"], first.version)
        self.assertGreater((self.live() / "data.pkg").stat().st_mtime, previous)
        self.assertEqual(self.live("nightly").readlink(), nightly_link)
        self.assertFalse((self.live("nightly") / "All" / first.package.name).exists())
        for entry in (first, next_release):
            self.assertEqual(publish.checksum(self.live() / "All" / entry.package.name), entry.sha256)

    def test_rejects_bad_inputs_before_signing(self):
        candidate = self.candidate()
        candidate.sha256 = "0" * 64
        with self.assertRaisesRegex(ValueError, "digest"):
            publish.publish(candidate)
        for version in ("2.13.0.654", "2.13.1_0", "../2.13.1", "latest"):
            candidate.version = version
            with self.assertRaisesRegex(ValueError, "version"):
                publish.publish(candidate)
        with self.assertRaisesRegex(ValueError, "abi"):
            publish.publish(self.candidate(abi="FreeBSD:14:amd64"))
        self.key.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "owner"):
            publish.publish(self.candidate())
        self.assertFalse(self.calls)

    def test_failures_preserve_live_head(self):
        first = self.candidate()
        second = self.candidate("2.13.1_1")
        publish.publish(first)
        publish.publish(second)
        self.activate(first)
        with self.assertRaisesRegex(ValueError, "expected"):
            self.activate(second, "2.10.0")
        with patch.object(publish, "verify_catalog", side_effect=ValueError("verification failed")):
            with self.assertRaisesRegex(ValueError, "verification failed"):
                self.activate(second, self.head())
        (self.root / "signed/stable" / second.version / "packagesite.pkg").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "conflict"):
            self.activate(second, self.head())
        self.assertEqual(publish.current(self.live(), "stable")["version"], first.version)
        self.assertFalse((self.live() / "All" / second.package.name).exists())

    def test_never_replace_a_signed_identity(self):
        candidate = self.candidate()
        publish.publish(candidate)
        candidate.package.write_bytes(b"different package")
        candidate.sha256 = publish.checksum(candidate.package)
        with self.assertRaisesRegex(ValueError, "conflict"):
            publish.publish(candidate)
        self.assertEqual(sum(call[0] == "repo" for call in self.calls), 1)

    def test_cannot_rollback_to_a_staged_only_package(self):
        prior = self.candidate()
        current = self.candidate("2.13.1_1")
        publish.publish(prior)
        publish.publish(current)
        with patch.object(Path, "replace", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.activate(prior)
        self.assertFalse(self.live().exists())
        self.activate(current)
        with self.assertRaisesRegex(ValueError, "previously released"):
            self.activate(prior, self.head(), "rollback")
        self.assertEqual(publish.current(self.live(), "stable")["version"], current.version)

    def test_interrupted_switch_never_exposes_uncommitted_payload(self):
        first, second = self.candidate(), self.candidate("2.13.1_1")
        for item in (first, second):
            publish.publish(item)
        self.activate(first)
        initial = self.head()
        with patch.object(Path, "replace", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.activate(second, initial)
        self.assertEqual(self.head(), initial)
        self.assertFalse((self.live() / "All" / second.package.name).exists())
        self.activate(second, initial)
        self.activate(first, self.head(), "rollback")
        self.assertNotEqual(initial, self.head())
        with self.assertRaisesRegex(ValueError, "expected"):
            self.activate(second, initial)

    def test_withdrawal_and_restoration(self):
        first, second = self.candidate(), self.candidate("2.13.1_1")
        for item in (first, second):
            publish.publish(item)
        self.activate(first)
        initial = self.head()
        self.activate(first, initial, "withdraw")
        self.assertEqual(list(self.live().iterdir()), [])
        with self.assertRaisesRegex(ValueError, "expected"):
            self.activate(first)
        with self.assertRaisesRegex(ValueError, "expected"):
            self.activate(second, initial)
        self.activate(second, self.head())
        self.assertFalse((self.live() / "All" / first.package.name).exists())
        before = self.head()
        self.activate(second, before, "restore")
        self.assertNotEqual(before, self.head())
        self.assertGreater((self.live() / "data.pkg").stat().st_mtime, self.after)

    def test_unsigned_or_changed_evidence(self):
        item = self.candidate()
        original = item.approval.read_bytes()
        item.approval.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "approval"):
            publish.publish(item)
        item.approval.write_bytes(original)
        qa = item.package.parent / "qa.txt"
        qa.write_bytes(qa.read_bytes() + b"extra=1\n")
        with self.assertRaisesRegex(ValueError, "evidence"):
            publish.publish(item)
        self.assertFalse(self.calls)

    def test_build_attempt_cannot_be_substituted(self):
        item = self.candidate()
        record = item.package.parent / "candidate.json"
        data = json.loads(record.read_text())
        data["package_run"]["attempt"] = "2"
        record.write_bytes(candidate.encode(data))
        with self.assertRaisesRegex(ValueError, "approval"):
            publish.publish(item)
        self.assertFalse(self.calls)

    def test_reverify_on_activation(self):
        item = self.candidate()
        publish.publish(item)
        path = self.root / "signed/stable" / item.version / "evidence" / "approval.sig"
        path.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "approval"):
            self.activate(item)
        self.assertFalse(self.live().exists())

    def test_candidate_cli_binds_the_package_and_source_attempts(self):
        item = self.candidate()
        directory = item.package.parent
        env = dict(os.environ, GITHUB_REPOSITORY="fixture/project", GITHUB_RUN_ID="777",
                   GITHUB_RUN_ATTEMPT="2", GITHUB_EVENT_NAME="workflow_run",
                   BUILD_RUN="554", BUILD_ATTEMPT="3", DIST_ARTIFACT="234")
        for event in ("workflow_run", "workflow_dispatch"):
            subprocess.run([sys.executable, "-B", candidate.__file__, directory],
                           env=env | {"GITHUB_EVENT_NAME": event}, check=True)
            data = json.loads((directory / "candidate.json").read_text())
            self.assertEqual(data["package_run"], {"repository": "fixture/project", "id": "777", "attempt": "2"})
            upstream = {"id": "554", "attempt": "3", "artifact": "234"} if event == "workflow_run" else None
            self.assertEqual(data["build"], upstream)
            self.assertEqual(data["package"], item.sha256)
            self.assertEqual(data["recipe"], "b" * 40)
            self.assertEqual(data["evidence"]["qa.txt"], publish.checksum(directory / "qa.txt"))

    def test_approval_and_catalog_keys_must_differ(self):
        item = self.candidate()
        item.public_key.write_bytes((self.root / "approval.pub").read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "separate release approval key"):
            publish.publish(item)
        self.assertFalse(self.calls)

    def test_bad_evidence_cannot_be_authorized_by_a_matching_digest(self):
        item = self.candidate()
        folder = item.package.parent
        qa = folder / "qa.txt"
        qa.write_bytes(qa.read_bytes().replace(b"integrity=pass", b"integrity=fail"))
        with self.assertRaisesRegex(ValueError, "guest QA"):
            publish.publish(item)
        self.assertFalse(self.calls)

    def test_signing_key_must_match_before_invoking_pkg(self):
        item = self.candidate()
        item.signing_key = self.approver
        self.approver.chmod(0o600)
        with self.assertRaisesRegex(ValueError, "signing key does not match"):
            publish.publish(item)
        self.assertFalse(self.calls)
