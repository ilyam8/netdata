# SPDX-License-Identifier: GPL-3.0-or-later
"""Pair assembly, authorization, immutable identities and generation tests."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import pair
import pilot_package as build
from candidate import encode
from release import checksum


class PairTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "state"
        self.root.mkdir()
        self.key = self.base / "catalog.key"
        self.pub = self.base / "catalog.pub"
        self.approver = self.base / "approve.key"
        for key, public in ((self.key, self.pub), (self.approver, self.root / "approval.pub")):
            subprocess.run(["openssl", "genrsa", "-out", key, "2048"], check=True, capture_output=True)
            key.chmod(0o600)
            subprocess.run(["openssl", "pkey", "-in", key, "-pubout", "-out", public],
                           check=True, capture_output=True)
        self.link = self.root / "www" / pair.PREFIX
        # The VM tests use native archives, signing, both real formats and independent pkg databases.
        for mock in (patch.object(pair, "native", side_effect=self.native),
                     patch.object(pair, "member", side_effect=self.member),
                     patch.object(pair.publish, "verify_inventory")):
            mock.start()
            self.addCleanup(mock.stop)

    def native(self, *args, **kwargs):
        self.assertEqual(args[0], "repo")
        for file in pair.publish.METADATA:
            (Path(args[2]) / file).write_text(file)

    def member(self, path, entry):
        name = build.PLUGIN if path.name.startswith(build.PLUGIN) else build.NAME
        version = path.stem[len(name) + 1:]
        if entry.startswith("+"):
            return encode({"name": name, "origin": pair.ORIGINS[name], "version": version,
                           "abi": pair.ABI, "prefix": "/usr/local", "vital": True,
                           "licenses": ["GPLv3+"], "licenselogic": "single",
                           "scripts": {"pre-deinstall": '[ "${PKG_NAME:-}" = netdata-agent ]'}})
        if entry == build.TRIGGER:
            return b'pkg_name == "netdata-agent"'
        if entry == build.MARKER:
            return build.PROVIDER
        if entry.endswith("version/netdata-repo"):
            return encode({"product_version": version, "product_abi": "26.7", "product_hash": "e" * 64})
        if entry.endswith("trusted/lab"):
            return f'function: "sha256"\nfingerprint: "{checksum(self.pub)}"\n'.encode()
        return (pair.PLUGIN_SRC / "etc/pkg/repos/NetdataLab.conf.shadow.in").read_bytes().replace(
            b"%%PLUGIN_ABI%%", b"26.7")

    def release(self, agent="2.13.1_6", plugin="0.7.10", content="agent"):
        base = Path(tempfile.mkdtemp(dir=self.base))
        package = base / f"{build.NAME}-{agent}.pkg"
        package.write_text(content + agent)
        bootstrap = base / f"{build.PLUGIN}-{plugin}.pkg"
        bootstrap.write_text("plugin" + plugin)
        (base / "agent.json").write_bytes(encode({
            "version": agent, "sha256": checksum(package), "input": "a" * 64, "builder": "1" * 64,
            "channel": "stable", "candidate": "c" * 64, "qa": "d" * 64, "recipe": "1" * 40, "source": "2" * 40}))
        (base / "plugin.json").write_bytes(encode({
            "version": plugin, "sha256": checksum(bootstrap), "framework": build.FRAMEWORK,
            "source": "e" * 64, "key": checksum(self.pub)}))
        directory = base / "release"
        identity = pair.assemble(SimpleNamespace(agent=base, plugin=base, output=directory, public_key=self.pub))
        signature = base / "approval"
        subprocess.run(["openssl", "dgst", "-sha256", "-sign", self.approver,
                        "-out", signature, directory / "pair.json"], check=True)
        return SimpleNamespace(action="sign", root=self.root, public_key=self.pub, signing_key=self.key,
                               approval_key=self.root / "approval.pub", output=base / "export",
                               approval=signature, input=directory, pair_id=identity, after=0)

    def stage(self, args):
        if not args.output.exists():
            self.assertEqual(pair.operate(args), "signed")
        return pair.operate(SimpleNamespace(action="stage", root=self.root, public_key=args.public_key,
                                            input=args.output, pair_id=args.pair_id))

    def head(self):
        return json.loads(pair.operate(SimpleNamespace(root=self.root, action="status")))

    def change(self, args, expected, action="promote"):
        return pair.operate(SimpleNamespace(**{**vars(args), "action": action, "expect": expected}))

    def test_partial_updates_rollback_restore_withdraw(self):
        original = self.release()
        plugin = self.release(plugin="0.8.2")
        both = self.release(agent="2.13.1_7", plugin="0.8.2")
        for args in (original, plugin, both):
            self.assertEqual(self.stage(args), "staged")
        self.assertEqual(self.stage(original), "already staged")
        self.change(original, "empty")
        first = self.head()
        self.change(plugin, first["generation"])
        second = self.head()
        self.change(both, second["generation"])
        self.assertEqual(len(list((self.link / "All").iterdir())), 4)
        self.change(original, self.head()["generation"], "rollback")
        self.assertGreater(self.head()["stamp"], second["stamp"])
        with self.assertRaisesRegex(ValueError, "stale"):
            self.change(plugin, first["generation"])
        original.after = self.head()["stamp"] + 500
        self.change(original, self.head()["generation"], "restore")
        self.assertGreater(self.head()["stamp"], original.after)
        self.change(original, self.head()["generation"], "withdraw")
        self.assertIsNone(self.head()["version"])
        self.assertEqual(list(self.link.iterdir()), [])
        with self.assertRaisesRegex(ValueError, "stale"):
            self.change(original, "empty")

    def test_withdrawal_after_loss_of_signed_pair(self):
        release = self.release()
        self.stage(release)
        self.change(release, "empty")
        generation = self.head()["generation"]

        private = self.root / "signed" / pair.CHANNEL / release.pair_id
        private.rename(self.base / "offline")
        self.assertEqual(len(list((self.link / "All").iterdir())), 2)
        self.assertTrue((self.link / "data.pkg").is_file())
        self.change(release, generation, "withdraw")
        self.assertIsNone(self.head()["version"])
        self.assertEqual(list(self.link.iterdir()), [])
        self.assertFalse(private.exists())
        with self.assertRaisesRegex(ValueError, "stale"):
            self.change(release, generation, "promote")

    def test_both_plugin_manifests_must_declare_the_shipped_license(self):
        for manifest in ("+COMPACT_MANIFEST", "+MANIFEST"):
            def wrong(path, entry):
                data = self.member(path, entry)
                if entry == manifest and path.name.startswith(build.PLUGIN):
                    return data.replace(b"GPLv3+", b"BSD2CLAUSE")
                return data
            with self.subTest(manifest=manifest), patch.object(pair, "member", side_effect=wrong):
                with self.assertRaisesRegex(ValueError, "license"):
                    self.release()

    def test_mixed_direction_and_reused_filename(self):
        old = self.release(plugin="0.8.2")
        newer = self.release(agent="2.13.1_7")
        self.stage(old)
        self.stage(newer)
        self.change(old, "empty")
        head = self.head()
        with self.assertRaisesRegex(ValueError, "together"):
            self.change(newer, head["generation"])
        with self.assertRaisesRegex(ValueError, "immutable"):
            self.stage(self.release(content="different"))
        self.assertEqual(head, self.head())

    def test_version_alias_cannot_hide_in_an_agent_upgrade(self):
        before = {"agent": {"version": "2.13.1_6"}, "plugin": {"version": "0.8"}}
        after = {"agent": {"version": "2.13.1_7"}, "plugin": {"version": "0.8.0"}}
        with self.assertRaises(ValueError):
            pair.check_direction(before, after, False)
        with self.assertRaises(ValueError):
            pair.check_direction(after, before, True)

    def test_reserve_the_native_version_across_pair_ids(self):
        self.stage(self.release(plugin="0.8"))
        with self.assertRaisesRegex(ValueError, "equivalent"):
            self.stage(self.release(plugin="0.8.0"))

    def test_changed_approval_inventory_or_content(self):
        first = self.release()
        alternate = self.release(plugin="0.8.2")
        first.approval = alternate.approval
        with self.assertRaisesRegex(ValueError, "approval failed"):
            self.stage(first)
        files = alternate.input / "All"
        (files / "unexpected.pkg").write_text("extra")
        with self.assertRaisesRegex(ValueError, "inventory"):
            self.stage(alternate)
        changed = self.release()
        next((changed.input / "All").glob("netdata-agent*")).write_text("changed")
        with self.assertRaisesRegex(ValueError, "digest"):
            self.stage(changed)
        self.assertEqual(self.head()["generation"], "empty")

    def test_reverify_before_activation(self):
        first = self.release()
        self.stage(first)
        signed = self.root / "signed" / pair.CHANNEL / first.pair_id
        (signed / "data.pkg").write_text("wrong")
        with self.assertRaisesRegex(ValueError, "conflict"):
            self.change(first, "empty")
        self.assertFalse(self.link.exists())

    def test_private_export_and_linux_only_deployment(self):
        first = self.release(plugin="0.7.9")
        second = self.release(agent="2.13.1_10", plugin="0.7.10")
        for item in (first, second):
            self.assertEqual(pair.operate(item), "signed")
        self.key.rename(self.base / "offline")
        with patch.object(pair, "native", side_effect=AssertionError), \
                patch.object(pair, "member", side_effect=AssertionError), \
                patch.object(pair.publish, "verify_inventory", side_effect=AssertionError):
            for item in (first, second):
                self.stage(item)
            self.change(first, "empty")
            self.change(second, self.head()["generation"])
            self.change(first, self.head()["generation"], "rollback")
        self.assertEqual(self.head()["version"], first.pair_id)

    def test_reject_substitutions_before_staging_or_reusing_objects(self):
        first = self.release()
        second = self.release(plugin="0.8.2")
        pair.operate(first)
        self.stage(second)
        receipt = first.output / "receipt.json"
        receipt.write_bytes((second.output / "receipt.json").read_bytes())
        (first.output / "receipt.sig").write_bytes((second.output / "receipt.sig").read_bytes())
        with self.assertRaisesRegex(ValueError, "conflict"):
            self.stage(first)
        self.assertFalse((self.root / "signed" / pair.CHANNEL / first.pair_id).exists())
        self.assertFalse((self.root / "objects" / "os-netdata-repo-0.7.10.pkg").exists())
        (second.output / "All" / "netdata-agent-2.13.1_6.pkg").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "digest"):
            self.stage(second)
        self.assertEqual(self.head()["generation"], "empty")

    def test_failed_fingerprint_readback_produces_no_export(self):
        item = self.release()
        with patch.object(pair.publish, "verify_inventory", side_effect=ValueError("native readback")):
            with self.assertRaisesRegex(ValueError, "native readback"):
                pair.operate(item)
        self.assertFalse(item.output.exists())

    def test_manager_compatibility(self):
        from test_pilot import manage
        self.assertEqual(build.PLUGIN_VERSION.pattern, manage.PLUGIN_VERSION.pattern)
        self.assertEqual(build.AGENT_VERSION.pattern, manage.AGENT_VERSION.pattern)
        self.assertEqual(manage.LAB_URL.replace("${ABI}", pair.ABI).split("/", 3)[3], str(pair.PREFIX))
        self.assertEqual(manage.BOOTSTRAP, build.PLUGIN)
        self.assertEqual(manage.AGENT, build.NAME)


if __name__ == "__main__":
    unittest.main()
