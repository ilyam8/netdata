"""Publisher state transitions. Native signature and client checks run on FreeBSD."""

import hashlib
import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import publish


class PublisherTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "state"
        self.key = self.base / "test.key"
        self.key.write_bytes(b"fixture")
        self.key.chmod(0o600)
        self.public = self.base / "test.pub"
        self.public.write_bytes(b"anchor")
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
        package = self.base / f"netdata-{version}.pkg"
        content = json.dumps({"name": "netdata", "origin": "net-mgmt/netdata", "abi": abi,
                              "prefix": "/usr/local", "version": version, "deps": {}}).encode()
        with tarfile.open(package, "w") as archive:
            entry = tarfile.TarInfo("+COMPACT_MANIFEST")
            entry.size = len(content)
            archive.addfile(entry, io.BytesIO(content))
        return SimpleNamespace(action="stage", root=self.root, channel=channel, version=version,
                               sha256=hashlib.sha256(package.read_bytes()).hexdigest(), package=package,
                               public_key=self.public, signing_key=self.key, expect="empty")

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
        self.assertEqual(self.activate(first), "already active")
        self.assertFalse((self.live() / "All" / next_release.package.name).exists())
        self.activate(next_release, first.version)
        previous = (self.live() / "data.pkg").stat().st_mtime
        with self.assertRaisesRegex(ValueError, "direction"):
            self.activate(first, next_release.version)
        self.activate(first, next_release.version, "rollback")
        self.assertEqual(self.live().readlink().name, first.version)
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
                self.activate(second, first.version)
        (self.root / "signed/stable" / second.version / "packagesite.pkg").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "conflict"):
            self.activate(second, first.version)
        self.assertEqual(self.live().readlink().name, first.version)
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
            self.activate(prior, current.version, "rollback")
        self.assertEqual(self.live().readlink().name, current.version)
