"""Publisher state transitions. Native signature and client checks run on FreeBSD."""

import hashlib
import io
import json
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
        return SimpleNamespace(action="sign", root=self.root, output=directory / "export",
                               approval_key=self.root / "approval.pub", channel=channel, version=version,
                               sha256=hashlib.sha256(package.read_bytes()).hexdigest(), package=package,
                               public_key=self.public, signing_key=self.key, expect="empty",
                               approval=approval, after=self.after)

    def stage(self, item):
        if not item.output.exists():
            self.assertEqual(publish.publish(item), "signed")
        return publish.publish(SimpleNamespace(action="stage", channel=item.channel, version=item.version,
                                               sha256=item.sha256, root=self.root, public_key=item.public_key,
                                               input=item.output))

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
            self.assertEqual(self.stage(entry), "staged")
        self.assertFalse((self.root / "www").exists())
        self.assertEqual(self.stage(first), "already staged")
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
        self.stage(first)
        self.stage(second)
        self.activate(first)
        with self.assertRaisesRegex(ValueError, "expected"):
            self.activate(second, "2.10.0")
        (self.root / "signed/stable" / second.version / "packagesite.pkg").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "conflict"):
            self.activate(second, self.head())
        self.assertEqual(publish.current(self.live(), "stable")["version"], first.version)
        self.assertFalse((self.live() / "All" / second.package.name).exists())

    def test_never_replace_a_signed_identity(self):
        candidate = self.candidate()
        self.stage(candidate)
        # Re-sign the same package with different approved run evidence.
        candidate.output = self.base / "other-export"
        record = candidate.package.parent / "candidate.json"
        data = json.loads(record.read_text())
        data["package_run"]["attempt"] = "2"
        record.write_bytes(publish.encode(data))
        subprocess.run(["openssl", "dgst", "-sha256", "-sign", self.approver, "-out",
                        candidate.approval, record], check=True)
        with self.assertRaisesRegex(ValueError, "immutable"):
            self.stage(candidate)

    def test_linux_import_requires_no_signer_or_native_tools(self):
        item = self.candidate()
        publish.publish(item)
        self.key.rename(self.base / "offline")
        with patch.object(publish, "native", side_effect=AssertionError), \
                patch.object(publish, "verify_package", side_effect=AssertionError):
            self.stage(item)
            (item.output / "All" / item.package.name).write_bytes(b"changed")
            self.activate(item)
            self.assertEqual(publish.checksum(self.live() / "All" / item.package.name), item.sha256)
            with self.assertRaisesRegex(ValueError, "evidence"):
                self.stage(item)

    def test_reject_modified_catalog_even_with_rewritten_checksums(self):
        item = self.candidate()
        publish.publish(item)
        (item.output / "meta").write_bytes(b"modified")
        with self.assertRaisesRegex(ValueError, "conflict"):
            self.stage(item)
        receipt = item.output / "receipt.json"
        data = json.loads(receipt.read_bytes())
        data["catalog"]["meta"] = publish.checksum(item.output / "meta")
        receipt.write_bytes(publish.encode(data))
        with self.assertRaisesRegex(ValueError, "receipt signature"):
            self.stage(item)
        self.assertFalse((self.root / "signed/stable" / item.version).exists())

    def test_export_is_complete_and_excludes_deployment_state(self):
        item = self.candidate()
        with patch.object(publish, "verify_catalog", side_effect=ValueError("native readback")):
            with self.assertRaisesRegex(ValueError, "native readback"):
                publish.publish(item)
        self.assertFalse(item.output.exists())
        publish.publish(item)
        (item.output / "was-active").touch()
        with self.assertRaisesRegex(ValueError, "inventory"):
            self.stage(item)
        (item.output / "was-active").rename(self.base / "extra")
        (item.output / "All").rename(self.base / "outside")
        (item.output / "All").symlink_to(self.base / "outside")
        with self.assertRaisesRegex(ValueError, "real input"):
            self.stage(item)

    def test_pin_mismatch_does_not_reserve_version(self):
        first, second = self.candidate(), self.candidate("2.13.1_1")
        self.stage(first)
        self.activate(first)
        generation = self.head()

        # The same RSA key still verifies signatures, but its PEM bytes are pinned.
        second.public_key = self.base / "alternate.pub"
        second.public_key.write_bytes(self.public.read_bytes().replace(b"\n", b"\r\n"))
        self.assertEqual(publish.publish(second), "signed")
        with self.assertRaisesRegex(ValueError, "trust migration"):
            self.stage(second)
        self.assertEqual(self.head(), generation)
        self.assertFalse((self.root / "signed/stable" / second.version).exists())

        second.public_key = self.public
        second.output = self.base / "corrected"
        self.assertEqual(self.stage(second), "staged")
        self.activate(second, generation)
        self.assertEqual(publish.current(self.live(), "stable")["version"], second.version)

    def test_withdrawal_retains_channel_pin(self):
        first, second = self.candidate(), self.candidate("2.13.1_1")
        self.stage(first)
        self.activate(first)
        self.activate(first, self.head(), "withdraw")
        generation = self.head()
        second.public_key = self.base / "alternate.pub"
        second.public_key.write_bytes(self.public.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "trust migration"):
            self.stage(second)
        with self.assertRaisesRegex(ValueError, "trust migration"):
            self.activate(second, generation)
        self.assertEqual(self.head(), generation)
        self.assertFalse((self.root / "signed/stable" / second.version).exists())

    def test_deployment_rechecks_operator_pins(self):
        item = self.candidate()
        publish.publish(item)
        item.sha256 = "0" * 64
        with self.assertRaisesRegex(ValueError, "approval does not cover"):
            self.stage(item)
        item.public_key = self.root / "approval.pub"
        with self.assertRaisesRegex(ValueError, "receipt signature"):
            self.stage(item)

    def test_numeric_version_order(self):
        order = ["2.9.9_10", "2.10.0", "2.10.0_2", "2.10.0_10", "2.10.0.1", "2.10.1"]
        self.assertEqual(sorted(reversed(order), key=publish.version_key), order)
        with self.assertRaisesRegex(ValueError, "numeric version"):
            publish.version_key("2.13.1000000")

    def test_cannot_rollback_to_a_staged_only_package(self):
        prior = self.candidate()
        current = self.candidate("2.13.1_1")
        self.stage(prior)
        self.stage(current)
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
            self.stage(item)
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
            self.stage(item)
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

    def test_withdrawal_after_loss_of_signed_release(self):
        item = self.candidate()
        self.stage(item)
        self.activate(item)
        generation = self.head()
        signed = self.root / "signed/stable" / item.version
        signed.rename(self.base / "offline")
        # Hard links still serve the package even though private records are gone.
        self.assertEqual(publish.checksum(self.live() / "All" / item.package.name), item.sha256)
        self.activate(item, generation, "withdraw")
        self.assertNotEqual(self.head(), generation)
        self.assertEqual(list(self.live().iterdir()), [])
        self.assertFalse(signed.exists())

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
        self.stage(item)
        path = self.root / "signed/stable" / item.version / "evidence" / "approval.sig"
        path.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "approval"):
            self.activate(item)
        self.assertFalse(self.live().exists())

    def test_approval_and_catalog_keys_must_differ(self):
        item = self.candidate()
        item.signing_key = self.approver
        self.approver.chmod(0o600)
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
