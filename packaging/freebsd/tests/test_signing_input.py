"""Release input checks with real candidate records and local GitHub artifact ZIPs."""

from pathlib import Path
import shutil
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import candidate
import release
import signing_input as inputs
import test_release


class InputTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        fixture = test_release.ExportTest()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.candidate_inputs()
        self.directory = fixture.target
        self.run = dict(id=202, head_repository={"full_name": inputs.UPSTREAM}, head_branch="master",
                        path=inputs.PACKAGE_WORKFLOW, head_sha="b" * 40, event="workflow_dispatch",
                        status="completed", conclusion="success", run_attempt=2)
        self.identity = dict(id="202", attempt="2", repository=inputs.UPSTREAM)
        self.name = "netdata-2.13.1_5-freebsd15-amd64-2"
        self.subject = self.directory / "candidate.json"
        self.subject.write_bytes(candidate.encode(candidate.record(self.directory, self.identity, None)))
        self.archive = self.base / "original.zip"
        with zipfile.ZipFile(self.archive, "w") as archive:
            for path in self.directory.iterdir():
                archive.write(path, path.name)
        self.package = dict(id=101, name=self.name, expired=False,
                            size_in_bytes=self.archive.stat().st_size,
                            digest="sha256:" + release.checksum(self.archive),
                            workflow_run=dict(id=202, head_sha=self.run["head_sha"]))

    def api(self, repository, path, output=None):
        self.assertEqual(repository, inputs.UPSTREAM)
        if path == "artifacts/101/zip":
            shutil.copyfile(self.archive, output)
            return
        return {"artifacts/101": self.package, "runs/202": self.run}[path]

    def fetch(self):
        with patch.object(inputs, "api", side_effect=self.api):
            return inputs.fetch_candidate(self.base / "candidate", "101", release.checksum(self.archive),
                                          release.checksum(self.subject))

    def test_exact_upstream_zip(self):
        actual = self.fetch()
        self.assertEqual(actual["package_run"], self.identity)
        self.assertEqual(actual["version"], "2.13.1_5")

    def test_wrong_job_or_ref(self):
        for field, value in (("path", ".github/workflows/build.yml"), ("head_branch", "test"),
                             ("event", "pull_request"), ("head_repository", {"full_name": "fork/project"}),
                             ("status", "in_progress"), ("conclusion", "failure"), ("head_sha", "a" * 40)):
            with self.subTest(field=field), patch.dict(self.run, {field: value}), self.assertRaises(ValueError):
                self.fetch()

    def test_superseded_package(self):
        self.run["run_attempt"] += 1
        with self.assertRaisesRegex(ValueError, "superseded"):
            self.fetch()

    def test_refresh_rechecks_attempt_and_artifact_before_approval(self):
        record = self.fetch()
        with patch.object(inputs, "api", side_effect=self.api):
            pins = (record, "101", release.checksum(self.archive))
            inputs.refresh(*pins)
            with patch.dict(self.run, run_attempt=3), self.assertRaisesRegex(ValueError, "superseded"):
                inputs.refresh(*pins)
            with patch.dict(self.package, expired=True), self.assertRaisesRegex(ValueError, "unavailable"):
                inputs.refresh(*pins)

    def test_mismatched_metadata(self):
        for field, value in (("id", 100), ("digest", "sha256:" + "0" * 64), ("expired", True),
                             ("size_in_bytes", inputs.MAX_ZIP + 1)):
            with self.subTest(field=field), patch.dict(self.package, {field: value}), self.assertRaises(ValueError):
                self.fetch()

    def test_reject_unexpected_members_and_links(self):
        for i, (name, mode) in enumerate((("../unexpected", stat.S_IFREG), ("record", stat.S_IFLNK))):
            with zipfile.ZipFile(self.archive, "w") as archive:
                entry = zipfile.ZipInfo(name)
                entry.external_attr = mode << 16
                archive.writestr(entry, b"outside")
            with self.assertRaises(ValueError):
                inputs.unpack(self.archive, self.base / str(i), {"record": 256})
        self.assertFalse((self.base / "unexpected").exists())

    def test_automatic_build_requires_current_matching_attempt(self):
        self.run["event"] = "workflow_run"
        data = {"build": {"id": "41", "attempt": "3", "artifact": "77"}, "channel": "stable"}
        build = dict(self.run, id=41, event="workflow_dispatch", path=".github/workflows/build.yml", run_attempt=3)
        with patch.object(inputs, "api", return_value=build), patch.object(release, "select_build") as select:
            select.return_value = {"channel": "stable", "artifact": 77}
            inputs.check_build(data, self.run)
            select.return_value = {"channel": "nightly", "artifact": 77}
            with self.assertRaisesRegex(ValueError, "wrong Build"):
                inputs.check_build(data, self.run)
            build["run_attempt"] = 4
            with self.assertRaisesRegex(ValueError, "stale"):
                inputs.check_build(data, self.run)
