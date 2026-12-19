"""Linux activation checks using synthetic file contents and one local test authority."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import tarfile
import readback
from pathlib import Path
import subprocess
import tempfile
import unittest

import deploy


class Deployment(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.live = self.root / "www" / deploy.FEEDS["stable"]
        self.key = self.root / "private"
        self.pub = self.root / "approval.pub"
        subprocess.run(["openssl", "genrsa", "-out", self.key, "2048"], check=True, stderr=subprocess.PIPE)
        subprocess.run(["openssl", "rsa", "-in", self.key, "-pubout", "-out", self.pub], check=True,
                       stderr=subprocess.PIPE)
        pin = self.root / "freebsd.pub"
        pin.write_text("test key")
        ordered = []
        for v in ("2.13.1_6", "2.13.1_7"):
            d = self.root / v
            (d / "All").mkdir(parents=True)
            pkg = f"netdata-{v}.pkg"
            names = [*deploy.METADATA, "All/" + pkg]
            for name in names:
                (d / name).write_text(v)
            files = {f: deploy.checksum(d / f) for f in names}
            ordered.append(dict(id=v, digest=files["All/" + pkg], packages=[pkg], files=files))
        feed = dict(ordered=ordered, sha256=deploy.checksum(pin))
        self.plan = self.root / "plan.json"
        self.plan.write_text(json.dumps(dict(schema="netdata-publisher-lab-v1", abi=deploy.ABI, feeds={"stable": feed})))
        subprocess.run(["openssl", "dgst", "-sha256", "-sign", self.key, "-out", self.root / "plan.sig",
                        self.plan], check=True)

    def push(self, version, expected="empty", action="promote"):
        return deploy.operate(self.root, "stable", action, version, expected, self.root / version)

    def test_guest_output_allowlist(self):
        for name in ("approval.pem", "stable/../../key", "appliance.pub"):
            disk = self.root / "disk"
            with tarfile.open(disk, "w") as archive:
                item = tarfile.TarInfo(name)
                if name == "appliance.pub":
                    item.type = tarfile.SYMTYPE
                else:
                    item.size = 3
                archive.addfile(item, io.BytesIO(b"bad"))
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ValueError):
                    readback.read(disk, Path(tmp) / "export")

    def test_partial_and_changed_upload(self):
        first = self.push("2.13.1_6")
        new = self.root / "2.13.1_7"
        (new / "data.pkg").rename(new / "partial")
        with self.assertRaises(ValueError):
            self.push(new.name, first["generation"])
        (new / "data.pkg").write_text("different")
        with self.assertRaises(ValueError):
            self.push(new.name, first["generation"])
        self.assertEqual((self.live / "data.pkg").read_text(), "2.13.1_6")
        self.assertFalse((self.live / "All/netdata-2.13.1_7.pkg").exists())

    def test_concurrent_rollbacks_and_cache(self):
        old = self.push("2.13.1_6")
        new = self.push("2.13.1_7", old["generation"])
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(self.push, "2.13.1_6", new["generation"], "rollback") for _ in range(2)]
        failures = [future.exception() for future in jobs if future.exception()]
        self.assertEqual([str(e) for e in failures], ["stale generation"])
        rollback = deploy.operate(self.root, "stable", "status")
        self.assertGreater(rollback["stamp"], new["stamp"])
        self.assertEqual((self.live / "data.pkg").read_text(), "2.13.1_6")
        self.assertEqual((self.live / "All/netdata-2.13.1_7.pkg").read_text(), "2.13.1_7")
        self.push("2.13.1_6", rollback["generation"], "withdraw")
        self.assertEqual(list(self.live.iterdir()), [])

    def test_wrong_direction_and_unpublished_rollback(self):
        new = self.push("2.13.1_7")
        for action in ("promote", "rollback"):
            with self.assertRaises(ValueError):
                self.push("2.13.1_6", new["generation"], action)

    def test_reject_plan_change(self):
        self.plan.write_text(self.plan.read_text() + " ")
        with self.assertRaises(subprocess.CalledProcessError):
            self.push("2.13.1_6")
        self.assertFalse(self.live.exists())


if __name__ == "__main__":
    unittest.main()
