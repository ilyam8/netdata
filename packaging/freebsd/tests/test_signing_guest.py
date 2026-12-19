"""Offline guest isolation and readback boundary."""

import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from signing import host


class GuestTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)

    def test_only_keyless_provisioning_has_a_network_device(self):
        disk = self.work / "disk"
        source = self.work / "input"
        key = self.work / "key"
        with patch.object(host.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "no keys"):
                host.boot(self.work, disk, source, key=key)
            run.assert_not_called()
            run.return_value = subprocess.CompletedProcess([], 0, b"NETDATA_FREEBSD_TOOLS pkg=2.9.2\n"
                                                                  b"NETDATA_FREEBSD_EXIT=0\n")
            host.boot(self.work, disk, source)
            self.assertIn("user,model=virtio-net-pci", run.call_args.args[0])
            serial = b"NETDATA_FREEBSD_RESULT " + b"a"*64 + b"\r\nNETDATA_FREEBSD_EXIT=0\r\n"
            run.return_value = subprocess.CompletedProcess([], 0, serial)
            self.assertEqual(host.boot(self.work, disk, source, self.work / "out", key), "a"*64)
            cmd = run.call_args.args[0]
            self.assertEqual(cmd[cmd.index("-nic") + 1], "none")
            self.assertIn(f"if=virtio,file={key},format=raw,readonly=on", cmd)

    def test_reject_assembly_from_another_candidate(self):
        request = self.work / "request"
        (request / "source").mkdir(parents=True)
        source = request / "source/candidate.json"
        source.write_text(json.dumps({"package": "b" * 64}))
        info = {"operation": "assemble", "subject": host.checksum(source)}
        output = self.work / "result"
        output.mkdir()
        record = output / "pair.json"
        for candidate, package in (("a" * 64, "b" * 64), (info["subject"], "a" * 64)):
            record.write_text(json.dumps({"agent": {"candidate": candidate, "input": package}}))
            with self.assertRaisesRegex(ValueError, "selected candidate"):
                host.check_export(request, output, info, host.checksum(record))

    def test_missing_or_failed_shutdown(self):
        for i, log in enumerate((b"", b"NETDATA_FREEBSD_EXIT=1\n",
                                 b"NETDATA_FREEBSD_EXIT=0\nNETDATA_FREEBSD_EXIT=0\n")):
            with self.subTest(log=log), patch.object(host.subprocess, "run") as run:
                run.return_value = subprocess.CompletedProcess([], 0, log)
                with self.assertRaisesRegex(ValueError, "shutdown"):
                    host.boot(self.work, "disk", "in", self.work / str(i))

    def test_export_excludes_guest_state_and_extra_files(self):
        disk = self.work / "output.tar"
        pair = ["pair.json", "All/netdata-agent-2.13.1_7.pkg", "All/os-netdata-repo-0.7.12.pkg"]
        for i, files in enumerate((pair, pair[:-1], pair + ["../outside"], pair + ["catalog.key"],
                                   pair + ["was-active"], pair + [pair[0]])):
            with self.subTest(files=files):
                with tarfile.open(disk, "w") as archive:
                    for name in files:
                        entry = tarfile.TarInfo(name)
                        entry.size = 1
                        archive.addfile(entry, io.BytesIO(b"x"))
                dest = self.work / str(i)
                if i == 0:
                    host.read_output(disk, dest, "assemble")
                    self.assertEqual((dest / "pair.json").read_bytes(), b"x")
                else:
                    with self.assertRaises(ValueError):
                        host.read_output(disk, dest, "assemble")
                self.assertFalse((self.work / "outside").exists())
