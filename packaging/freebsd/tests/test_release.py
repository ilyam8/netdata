"""Host-side checks. Run with python3 -m unittest discover -s packaging/freebsd/tests."""

import hashlib
import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import release
from export import export

COMMIT = "abcd1234" * 5


class SourceTest(unittest.TestCase):
    def test_select_attempt_and_artifact(self):
        run = dict(id=555, run_attempt=3, event="workflow_dispatch", conclusion="success",
                   path=".github/workflows/build.yml", head_repository={"full_name": "netdata/netdata"})
        dist = dict(name="Build Distribution Tarball", conclusion="success", started_at="2026-12-17T00:44:25Z",
                    completed_at="2026-12-17T00:45:50Z", run_attempt=3)
        jobs = [dist, dict(name="Publish Nightly Release Artifacts", conclusion="success", run_attempt=3),
                dict(name="Publish Stable Release Artifacts", conclusion="skipped", run_attempt=3)]
        archive = dict(id=123, name="dist-tarball", expired=False, created_at="2026-12-17T00:45:48Z")
        for enabled in ("", "false", "0"):
            self.assertFalse(release.eligible(run, "netdata/netdata", enabled))
        for override in (dict(event="pull_request"), dict(head_repository={"full_name": "fork/source"}),
                         dict(conclusion="failure"), dict(path=".github/workflows/other.yml")):
            self.assertFalse(release.eligible(run | override, "netdata/netdata", "true"))
        self.assertFalse(release.eligible(run, "fork/source", "true"))
        self.assertTrue(release.eligible(run, "netdata/netdata", "true"))
        self.assertEqual(release.selection(run, jobs, [archive]), {"channel": "nightly", "artifact": 123})
        skipped = [dist, jobs[1] | dict(conclusion="skipped"), jobs[2]]
        self.assertEqual(release.selection(run, skipped, []), {})
        for bad in ([], [archive, archive], [archive | dict(created_at="2026-12-16T00:00:00Z")],
                    [archive | dict(expired=True)]):
            with self.assertRaises(ValueError):
                release.selection(run, jobs, bad)
        for bad in (jobs + [dist], jobs[1:], [dist | dict(run_attempt=2), *jobs[1:]]):
            with self.assertRaises(ValueError):
                release.selection(run, bad, [archive])

    def test_reject_superseded_build_before_download(self):
        with patch.object(release, "api", return_value=[dict(run_attempt=4)]) as call:
            with self.assertRaisesRegex(ValueError, "superseded"):
                release.select_build(dict(id=555, run_attempt=3))
        call.assert_called_once_with("555")

    def test_identity(self):
        for version, channel, package, root in (
            ("v2.13.1", "stable", "2.13.1", "netdata-v2.13.1"),
            ("v2.13.0-654-nightly", "nightly", "2.13.0.654", "netdata-v2.13.0-654-gabcd1234ab"),
        ):
            with self.subTest(version=version):
                self.assertEqual(release.identity(version, COMMIT), {
                    "version": version, "channel": channel, "source": COMMIT,
                    "source_root": root, "package_version": package, "revision": "0",
                })
                self.assertEqual(release.identity(version, COMMIT, "1")["package_version"], package + "_1")

    def test_invalid_revision(self):
        for value in ("", "00", "-1", "4_0", "1\nfoo=bar", "1000000"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                release.identity("v2.13.1", COMMIT, value)

    def test_invalid_identity(self):
        for version, source in (
            ("latest", COMMIT), ("v1.2.3-rc1", COMMIT), ("v2.13.1-0-nightly", COMMIT),
            ("../nightly", COMMIT), ("v1.2.3\nfoo=bar", COMMIT), ("v1.2.3", COMMIT[:10]),
        ):
            with self.subTest(version=version), self.assertRaises(ValueError):
                release.identity(version, source)

    def test_publisher(self):
        stable = "Publish Stable Release Artifacts"
        nightly = "Publish Nightly Release Artifacts"
        self.assertEqual(release.published_channel({stable: "success", nightly: "skipped"}), "stable")
        self.assertEqual(release.published_channel({nightly: "success", stable: "skipped"}), "nightly")
        self.assertIsNone(release.published_channel({stable: "skipped", nightly: "skipped"}))
        for jobs in ({stable: "success", nightly: "success"}, {}, {stable: "skipped"},
                     {nightly: "failure", stable: "skipped"}):
            with self.assertRaises(ValueError):
                release.published_channel(jobs)

    def test_build_uses_frozen_source_and_binds_archive(self):
        version = "v2.13.0-654-nightly"
        stamp = f"version={version}\nchannel=nightly\nsource={COMMIT}\n".encode()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "netdata-v2.13.0-654-gabcd1234ab.tar.gz"
            with tarfile.open(path, "w:gz") as archive:
                add_entry(archive, "netdata-v2.13.0-654-gabcd1234ab/packaging/release-info", stamp)
            info = release.dist_identity(path.parent, "nightly")
            self.assertEqual(info["source"], COMMIT)
            self.assertEqual(info["build_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
            with self.assertRaises(ValueError):
                release.dist_identity(path.parent, "stable")
            with tarfile.open(path, "w:gz") as archive:
                for root in ("first", "second"):
                    add_entry(archive, f"{root}/packaging/release-info", stamp)
            with self.assertRaises(ValueError):
                release.dist_identity(path.parent, "nightly")

    def test_published_archive_must_match_trigger(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "Manifest").write_text(f"netdata-v2.13.1.tar.gz 42 {'a' * 64}\n")
            with patch.object(release, "fetch") as fetch, patch.object(release, "verify_manifest") as verify:
                with self.assertRaisesRegex(ValueError, "differs from the triggering Build"):
                    release.prepare("v2.13.1", COMMIT, path, path, "b" * 64, "0")
            verify.assert_called_once_with(path)
            self.assertEqual([call.args[1].name for call in fetch.call_args_list], ["Manifest", "Manifest.sig"])

    def test_manifest(self):
        name = "netdata-v2.13.1.tar.gz"
        digest = "f" * 64
        line = f"{name} 42 {digest}\n"
        alias = f"netdata-latest.tar.gz 123 {digest}\n"
        self.assertEqual(release.manifest_entry(alias + line, name), (42, digest))
        for bad in (alias, line * 2, line + name, line[:-2], line.replace("42", "-1"), line.strip() + " extra"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                release.manifest_entry(bad, name)

    def test_archive_identity(self):
        version = "v2.13.0-654-nightly"
        info = release.identity(version, COMMIT)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / info["source_root"]
            metadata = root / "packaging"
            metadata.mkdir(parents=True)
            stamp = metadata / "release-info"
            version_file = metadata / "version"
            version_file.write_text(version + "\n")
            for key, value in (("channel", "stable"), ("source", "f" * 40), ("version", "v2.13.0")):
                fields = dict(info, **{key: value})
                stamp.write_text("version={version}\nchannel={channel}\nsource={source}\n".format(**fields))
                with self.assertRaises(ValueError):
                    release.check_source(root.parent, info)
            stamp.write_text("version={version}\nchannel={channel}\nsource={source}\n".format(**info))
            self.assertEqual(release.check_source(root.parent, info), root)
            version_file.write_text("v2.13.0\n")
            with self.assertRaises(ValueError):
                release.check_source(root.parent, info)


def add_entry(archive, name, data):
    entry = tarfile.TarInfo(name)
    entry.size = len(data)
    archive.addfile(entry, io.BytesIO(data))


class ExportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.disk = Path(tmp.name) / "output.tar"
        self.target = self.disk.parent / "result"
        self.qa = (b"release=v2.13.1\npackage_version=2.13.1_5\nlive_version=v2.13.1\n"
                   b"helper_permissions=pass\npython_d=absent\nservice_upgrade=pass\n"
                   b"service_removal=pass\nintegrity=pass\ndependency_lock=pass\nqa=pass\n")

    def run_export(self, *, abi="FreeBSD:15:amd64", digest=None, extra=None):
        data = io.BytesIO()
        metadata = {"name": "netdata", "version": "2.13.1_5", "abi": abi, "prefix": "/usr/local",
                    "origin": "net-mgmt/netdata", "deps": {"curl": {}}}
        with tarfile.open(fileobj=data, mode="w") as package:
            add_entry(package, "+COMPACT_MANIFEST", json.dumps(metadata).encode())
        payload = data.getvalue()
        expected = digest or hashlib.sha256(payload).hexdigest()
        with tarfile.open(self.disk, "w") as disk:
            add_entry(disk, "netdata.pkg", payload)
            add_entry(disk, "SHA256", (expected + "\n").encode())
            add_entry(disk, "packages.txt", b"curl.pkg " + b"1" * 64 + b"\n")
            add_entry(disk, "qa.txt", self.qa)
            if extra:
                add_entry(disk, extra, b"unexpected")
        export(self.disk, self.target, "2.13.1_5", "v2.13.1")
        return payload

    def test_tested_bytes(self):
        expected = self.run_export()
        self.assertEqual((self.target / "netdata-2.13.1_5.pkg").read_bytes(), expected)
        self.assertEqual((self.target / "SHA256").read_text(),
                         f"{hashlib.sha256(expected).hexdigest()}  netdata-2.13.1_5.pkg\n")

    def test_wrong_abi(self):
        with self.assertRaises(ValueError):
            self.run_export(abi="FreeBSD:14:amd64")

    def test_corrupt_package(self):
        with self.assertRaises(ValueError):
            self.run_export(digest="0" * 64)

    def test_mismatched_runtime(self):
        self.qa = self.qa.replace(b"live_version=v2.13.1", b"live_version=v2.13.0")
        with self.assertRaises(ValueError):
            self.run_export()

    def test_missing_service_upgrade(self):
        self.qa = self.qa.replace(b"service_upgrade=pass\n", b"")
        with self.assertRaisesRegex(ValueError, "guest QA"):
            self.run_export()

    def test_unexpected_member(self):
        with self.assertRaises(ValueError):
            self.run_export(extra="../escape")
        self.assertFalse((self.disk.parent / "escape").exists())

    def test_duplicate_member(self):
        with self.assertRaises(ValueError):
            self.run_export(extra="SHA256")
