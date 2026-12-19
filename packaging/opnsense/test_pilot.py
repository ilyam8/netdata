# SPDX-License-Identifier: GPL-3.0-or-later
"""Local checks. The real pkg, firmware and browser checks are in README.md."""

from contextlib import closing
from datetime import datetime, timedelta
import hashlib
import importlib.util
import io
import json
import sqlite3
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, call, patch
from zoneinfo import ZoneInfo

import pilot_package as pilot
import provision

SRC = Path(__file__).parent / "vendor/netdata-repo/src/opnsense"
SPEC = importlib.util.spec_from_file_location("manage", SRC / "scripts/netdataagent/manage.py")
manage = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manage)


class PackageTest(unittest.TestCase):
    def test_plugin_archive_modes(self):
        def build(args, **kwargs):
            port = args[2]
            payload = port / "src"
            for name, mode in (("", 0o755), ("data", 0o644), ("script", 0o755)):
                self.assertEqual((payload / name).stat().st_mode & 0o777, mode)
            packages = port / "work/pkg"
            packages.mkdir(parents=True)
            (packages / "os-netdata-repo-0.7.12.pkg").write_bytes(b"fixture")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("Mk", "Templates", "Keywords"):
                (root / "framework" / name).mkdir(parents=True)
            payload = root / "vendor/netdata-repo/src"
            payload.mkdir(parents=True)
            payload.chmod(0o775)
            for name, mode in (("data", 0o664), ("script", 0o775)):
                (payload / name).write_text(name)
                (payload / name).chmod(mode)
            key = root / "lab.pub"
            key.write_text("test")
            with patch.object(pilot, "HERE", root), patch.object(pilot, "FRAMEWORK", pilot.tree_digest(root / "framework")), \
                    patch.object(pilot.subprocess, "run", side_effect=build):
                pilot.plugin(root / "framework", key, root)
            self.assertEqual((payload / "data").stat().st_mode & 0o777, 0o664)

    def test_pilot_archive(self):
        old = b'pkg_name == "netdata"'
        version = "2.13.1_6"
        manifest = {"name": "netdata", "origin": "net-mgmt/netdata", "flatsize": len(old),
                    "version": version, "abi": pilot.ABI, "prefix": "/usr/local"}
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "source.pkg"
            raw = io.BytesIO()
            with tarfile.open(fileobj=raw, mode="w") as tar:
                for name in ("+COMPACT_MANIFEST", "+MANIFEST", pilot.TRIGGER):
                    if name == "+MANIFEST":
                        manifest["files"] = {pilot.TRIGGER: {"sum": pilot.pkg_sum(old)}}
                        removal = pilot.HERE.parent / "freebsd/overlay/pkg-pre-deinstall"
                        manifest["scripts"] = {"pre-deinstall": removal.read_text()}
                    data = old if name == pilot.TRIGGER else json.dumps(manifest).encode()
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))

            archive.write_bytes(subprocess.check_output(["zstd", "-qc"], input=raw.getvalue()))
            target = Path(tmp) / "converted.pkg"
            pilot.transform(archive, target, version)
            data = subprocess.check_output(["zstd", "-qdc", target])
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                marker = tar.extractfile(pilot.MARKER).read()
                trigger = tar.extractfile(pilot.TRIGGER).read()
                self.assertEqual(marker, b"pilot\n")
                self.assertEqual(trigger, b'pkg_name == "netdata-agent"')
                for name in ("+COMPACT_MANIFEST", "+MANIFEST"):
                    result = json.load(tar.extractfile(name))
                    self.assertTrue(result["vital"])
                    self.assertEqual(result["flatsize"], len(trigger) + len(marker))
                    self.assertEqual(result["name"], "netdata-agent")
                    self.assertEqual(result["origin"], "net-mgmt/netdata-agent")
                self.assertEqual(result["files"][pilot.MARKER]["sum"], pilot.pkg_sum(marker))
                self.assertEqual(result["files"][pilot.TRIGGER]["sum"], pilot.pkg_sum(trigger))
                self.assertIn('"${PKG_NAME:-}" = netdata-agent ]', result["scripts"]["pre-deinstall"])

    def test_unreviewed_candidate(self):
        with self.assertRaisesRegex(ValueError, "independently reviewed"):
            pilot.agent(Path("."), b"{}", "0" * 64, Path("."))


class ProvisionTest(unittest.TestCase):
    service = {"enabled": "1", "port": "19995"}
    schedule = {"automatic": "1", "windowstart": "23:00", "windowend": "01:40", "randomize": "0"}
    profile = {"service": service, "schedule": schedule}
    ready = {"state": "installed", "saved": service, "config": service, "schedule": schedule,
             "healthy": True, "running": True, "version": "2.13.1_1", "vital": True, "feed": True}

    def test_api_only_declares_json_for_post_body(self):
        with patch.object(provision, "credentials", return_value="Basic example"), \
                patch.object(provision.ssl, "create_default_context"), \
                patch.object(provision.socket, "create_connection"), \
                patch.object(provision.http.client, "HTTPConnection") as transport:
            client = transport.return_value
            response = client.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = json.dumps(self.ready)
            api = provision.Appliance(None)
            api()
            method, _, body, headers = client.request.call_args.args
            self.assertEqual(method, "GET")
            self.assertIsNone(body)
            self.assertNotIn("Content-Type", headers)
            api("start")
            method, _, body, headers = client.request.call_args.args
            self.assertEqual(method, "POST")
            self.assertEqual(json.loads(body), {"action": "start"})
            self.assertEqual(headers["Content-Type"], "application/json")
            response.status = 403
            with self.assertRaisesRegex(provision.Refused, "403"):
                api()

    def test_fresh_install_sets_schedule_first(self):
        before = dict(state="available", schedule=dict(self.schedule, automatic="0"))
        api = Mock(side_effect=[before, dict(before, schedule=self.schedule), self.ready, self.ready])
        provision.provision(api, self.profile)
        self.assertEqual(api.call_args_list, [call(), call("schedule", **self.schedule),
                                              call("install", **self.service), call()])

    def test_repeat_and_repair_preserve_a_stopped_agent(self):
        stopped = dict(self.ready, running=False, healthy=False)
        api = Mock(return_value=stopped)
        self.assertFalse(provision.provision(api, self.profile)["running"])
        self.assertEqual(api.call_args_list, [call(), call()])
        api = Mock(side_effect=[dict(stopped, state="repair", config=None), stopped, stopped])
        self.assertFalse(provision.provision(api, self.profile)["running"])
        self.assertEqual(api.call_args_list, [call(), call("repair", **self.service), call()])
        api = Mock(side_effect=[stopped, self.ready, self.ready])
        self.assertTrue(provision.provision(api, self.profile, start=True)["running"])
        self.assertEqual(api.call_args_list, [call(), call("start"), call()])

    def test_drift_and_ambiguous_response(self):
        drift = dict(self.ready, saved=dict(self.service, port="19999"))
        with self.assertRaises(provision.Refused):
            provision.export(Mock(return_value=drift))
        api = Mock(side_effect=[drift, TimeoutError(), self.ready, self.ready])
        with self.assertRaises(TimeoutError):
            provision.provision(api, self.profile)
        provision.provision(api, self.profile)
        self.assertEqual(api.call_args_list, [call(), call("apply", **self.service), call(), call()])

    def test_export_is_scoped_and_invalid_profiles_fail_before_access(self):
        api = Mock(return_value=dict(self.ready, updates={"operation": "current"}))
        self.assertEqual(provision.export(api), self.profile)
        api.reset_mock()
        for bad in (dict(self.profile, updates={}), dict(self.profile, service=dict(self.service, port="22")),
                    dict(self.profile, schedule=dict(self.schedule, randomize=True)),
                    dict(self.profile, schedule=dict(self.schedule, windowend="23:00"))):
            with self.assertRaises(provision.Refused):
                provision.provision(api, bad)
        api.assert_not_called()


class WindowTest(unittest.TestCase):
    policy = dict(automatic="1", windowstart="23:00", windowend="02:00", randomize="0")

    def test_calendar_boundaries(self):
        day = datetime(2026, 12, 31)
        first = day.replace(hour=23)
        last = first + timedelta(minutes=179)

        def check(now):
            return manage.eligible_window(self.policy, now, "host")

        self.assertIsNone(check(first - timedelta(minutes=1)))
        self.assertEqual(check(first), check(last))
        self.assertIsNotNone(check(first))
        self.assertIsNone(check(last + timedelta(minutes=1)))
        self.assertNotEqual(check(first), check(first + timedelta(days=1)))

    def test_disabled_inside_window(self):
        policy = dict(self.policy, automatic="0")
        self.assertIsNone(manage.eligible_window(policy, datetime(2026, 12, 31, 23, 30), "host"))

    def test_bad_config_fails_closed(self):
        for bad in (dict(automatic="true"), dict(randomize="yes"), dict(windowstart="12:60"),
                    dict(windowend="24:00"), dict(windowend="23:00"), dict(windowstart=None)):
            with self.subTest(bad=bad), self.assertRaises(manage.Refused):
                manage.eligible_window({**self.policy, **bad}, datetime.now(), "sample")

    def test_appliance_config_reader(self):
        with patch.object(manage, "query", return_value=json.dumps([self.policy])), \
                patch.object(manage, "read_owned", return_value="sample"), \
                patch.object(manage, "eligible_window") as window:
            manage.current_window()
            self.assertEqual(window.call_args.args[0], self.policy)
        for ambiguous in ([], [self.policy, self.policy]):
            with patch.object(manage, "query", return_value=json.dumps(ambiguous)), self.assertRaises(manage.Refused):
                manage.current_window()

    def test_randomization_across_appliances_and_days(self):
        policy = dict(self.policy, windowstart="12:00", windowend="12:20", randomize="1")
        start = datetime(2026, 5, 1, 12)
        slots = set()
        for host in range(100):
            for day in (start, start + timedelta(days=1)):
                minutes = [manage.eligible_window(policy, day + timedelta(minutes=i), str(host)) for i in range(21)]
                slot = next(i for i, key in enumerate(minutes) if key)
                slots.add(slot)
                self.assertEqual(minutes[slot:20], [minutes[slot]] * (20 - slot))
                self.assertIsNone(minutes[20])
                self.assertEqual(minutes[slot], manage.eligible_window(policy, day + timedelta(minutes=slot), str(host)))
        self.assertGreater(len(slots), 15)

    def test_reservation_and_success_survive_restart(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(manage, "RECORD", Path(tmp) / "record"), \
                patch.object(manage, "read_owned", side_effect=Path.read_text), patch.object(manage.time, "time") as now:
            now.return_value = 15
            self.assertTrue(manage.due("today"))
            manage.record_check("today", 20)
            self.assertFalse(manage.due("today"))
            now.return_value = 20
            self.assertTrue(manage.due("today"))
            manage.record_check("today")
            self.assertFalse(manage.due("today"))
            self.assertTrue(manage.due("tomorrow"))
            self.assertFalse(manage.due(None))

    def test_overnight_window_across_fall_back(self):
        policy = dict(self.policy, windowstart="01:45", windowend="01:15")
        zone = ZoneInfo("America/New_York")
        with tempfile.TemporaryDirectory() as tmp, patch.object(manage, "RECORD", Path(tmp) / "record"), \
                patch.object(manage, "read_owned", side_effect=Path.read_text):
            # The repeated hour revisits both the previous and current day's windows.
            for utc, expected in (("05:00", True), ("05:45", True), ("06:00", False), ("06:45", False)):
                now = datetime.fromisoformat(f"2026-11-01T{utc}+00:00").astimezone(zone)
                key = manage.eligible_window(policy, now, "host")
                self.assertEqual(manage.due(key), expected, utc)
                if expected:
                    manage.record_check(key)

    def test_keep_adjacent_reservation_and_read_first_pilot_record(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(manage, "RECORD", Path(tmp) / "record"), \
                patch.object(manage, "read_owned", side_effect=Path.read_text), patch.object(manage.time, "time") as now:
            manage.RECORD.write_text('{"window":"previous","retry":900}')
            now.return_value = 899
            manage.record_check("today")
            self.assertFalse(manage.due("previous"))
            now.return_value = 900
            self.assertTrue(manage.due("previous"))
            manage.record_check("previous")
            self.assertFalse(manage.due("today"))
            manage.record_check("next")
            self.assertEqual(len(manage.check_records()), 2)


    def test_forecast_does_not_offer_an_elapsed_tick(self):
        policy = dict(self.policy, windowstart="10:00", windowend="10:01")
        now = datetime(2026, 6, 3, 10, 0, 40)
        with patch.object(manage, "schedule", return_value=(policy, "unit")), \
                patch.object(manage.time, "time", return_value=now.timestamp()), \
                patch.object(manage, "check_records", return_value=[]):
            forecast = datetime.fromisoformat(manage.next_check())
            self.assertEqual(forecast.timestamp(), datetime(2026, 6, 4, 10).timestamp())

    def test_next_check_uses_first_eligible_cron_tick_and_saved_results(self):
        day = datetime(2026, 6, 3, 22, 59, 44)
        policy = dict(self.policy, randomize="1")
        with patch.object(manage, "schedule", return_value=(policy, "unit")), \
                patch.object(manage.time, "time", return_value=day.timestamp()), \
                patch.object(manage, "check_records", return_value=[]) as records:
            self.assertIsNone(manage.eligible_window(policy, day, "unit"))
            first = datetime.fromisoformat(manage.next_check())
            self.assertIsNone(manage.eligible_window(policy, first - timedelta(minutes=1), "unit"))
            key = manage.eligible_window(policy, first, "unit")
            self.assertIsNotNone(key)
            records.return_value = [{"window": key, "retry": int(first.timestamp()) + 15}]
            self.assertEqual(datetime.fromisoformat(manage.next_check()), first + timedelta(minutes=1))
            records.return_value[0]["retry"] = 0
            self.assertGreaterEqual(datetime.fromisoformat(manage.next_check()).timestamp(),
                                    day.replace(day=4, hour=23, minute=0, second=0).timestamp())
            policy["automatic"] = "0"
            self.assertIsNone(manage.next_check())


class SchedulerTest(unittest.TestCase):
    installed = {manage.BOOTSTRAP: "0.7", manage.AGENT: "2.13.0.654_1"}
    index = ("os-netdata-repo|0.7.1|opnsense/os-netdata-repo\n"
             "netdata-agent|2.13.1_1|net-mgmt/netdata-agent")
    plan = ("The following 3 package(s) will be affected (of 0 checked):\n\n"
            "New packages to be INSTALLED:\n\tpng: 1.6 [OPNsense]\n\n"
            "Installed packages to be UPGRADED:\n\tos-netdata-repo: 0.7 -> 0.7.1 [NetdataLab]\n"
            "\tnetdata-agent: 2.13.0.654_1 -> 2.13.1_1 [NetdataLab]\n")
    wanted = {manage.BOOTSTRAP: "0.7.1", manage.AGENT: "2.13.1_1"}

    def test_firmware_refresh_always_disables_feed(self):
        with tempfile.TemporaryDirectory() as tmp:
            active = Path(tmp) / "NetdataLab.conf"
            active.write_text("enabled: yes")
            sample = Path(tmp) / "NetdataLab.conf.sample"
            sample.write_text(f'url: "{manage.LAB_URL}"\nenabled: no')
            with patch.object(manage, "ACTIVE", active), patch.object(manage, "SAMPLE", sample), \
                    patch.object(manage, "read_owned", side_effect=Path.read_text):
                manage.refresh()
            self.assertEqual(active.read_text(), sample.read_text())

    def test_signed_catalog_scope_and_version_order(self):
        with patch.object(manage, "query", return_value="<"):
            versions = manage.catalog_versions(self.index)
            self.assertEqual(manage.candidates(versions, self.installed), self.wanted)
            self.assertEqual(manage.candidates(versions, versions), {})
        for bad in (self.index.splitlines()[0], self.index + "\npkg|1|ports-mgmt/pkg",
                    self.index + "\n" + self.index, self.index.replace("0.7.1", "0.7.1/extra"),
                    self.index.replace("net-mgmt/", "other/")):
            with self.subTest(bad=bad), self.assertRaises(manage.Refused):
                manage.catalog_versions(bad)

    def test_signed_bridge_skips_versions_and_rejects_mixed_downgrade(self):
        for version in ("0.7.8", "0.8.0", "0.8.14"):
            rows = self.index.replace("0.7.1", version).replace("2.13.1_1", "2.13.2_3")
            self.assertEqual(manage.catalog_versions(rows)[manage.AGENT], "2.13.2_3")
        for bad in ("0.9.0", "0.8.1_4", "0.8.1/extra"):
            with self.assertRaises(manage.Refused):
                manage.catalog_versions(self.index.replace("0.7.1", bad))
        for bad in ("2.14.0_1", "2.13.1_1,2", "2.13.1/extra", "2.13.01_1"):
            with self.assertRaises(manage.Refused):
                manage.catalog_versions(self.index.replace("2.13.1_1", bad))
        with patch.object(manage, "query", side_effect=["<", ">"]), self.assertRaises(manage.Refused):
            manage.candidates(self.wanted, self.installed)

    def test_agent_version_matches_release_with_and_without_revision(self):
        for version, expected in (("2.13.2", "netdata v2.13.2"), ("2.13.2_3", "netdata v2.13.2"),
                                  ("2.13.0.654_1", "netdata v2.13.0-654-nightly")):
            self.assertTrue(manage.AGENT_VERSION.fullmatch(version))
            with patch.object(manage, "query", return_value=expected):
                self.assertEqual(manage.executable_version(version), expected)
        with patch.object(manage, "query", return_value="netdata v2.13.1"), self.assertRaises(manage.Refused):
            manage.executable_version("2.13.2")

    def test_idle_status_does_not_contend_with_firmware(self):
        with patch.object(manage, "update_lock"), patch.object(manage, "idle_history", return_value={}), \
                patch.object(manage, "inspect", return_value={"state": "available"}), \
                patch.object(manage, "maintenance", side_effect=AssertionError("touched firmware lock")):
            self.assertEqual(manage.update_status()["state"], "available")

    def test_stale_daemon_cannot_verify_a_replacement_or_retry(self):
        previous = dict(config={"port": "19995"}, running=True, process="pid 23")
        after = dict(previous, state="installed", healthy=True)
        for bad in (after, dict(after, healthy=False, process="pid 42"), dict(after, running=False)):
            with self.assertRaises(manage.Refused):
                manage.verify_service(previous, bad)
        manage.verify_service(previous, dict(after, process="pid 42"))
        manage.verify_service(dict(previous, process=None), after)
        stopped = dict(previous, running=False, process=None)
        manage.verify_service(stopped, dict(stopped, healthy=False))
        with self.assertRaises(manage.Refused):
            manage.verify_service(stopped, after)

    def test_diagnostics_with_success_code_block_integrity_check(self):
        for output in (("missing dependency", ""), ("", "checksum mismatch")):
            with patch.object(manage, "command", return_value=subprocess.CompletedProcess([], 0, *output)), \
                    self.assertRaises(manage.Refused):
                manage.check_integrity()

    def test_unsupported_series_status_only(self):
        with patch.object(manage.os, "getuid", return_value=0), \
                patch.object(manage.os, "uname", return_value=Mock(machine="amd64")), \
                patch.object(manage, "query", return_value="27.1"), \
                patch.object(manage, "command", side_effect=AssertionError("unexpected command")), \
                patch.object(manage.sys, "argv", ["manage.py", "status"]), patch("builtins.print") as output:
            manage.main()
            self.assertEqual(json.loads(output.call_args.args[0])["state"], "blocked")
            for action in ("install", "remove", "update", "scheduled", "repair", "refresh"):
                manage.sys.argv[1] = action
                with self.assertRaises(manage.Refused):
                    manage.main()

    def test_single_confirmation_and_effective_service_policy(self):
        flags = ("PKG_TRIGGERS_ENABLE = true;\nRUN_SCRIPTS = true;\nHANDLE_RC_SCRIPTS = false;\n"
                 "ASSUME_ALWAYS_YES = false;\nDEFAULT_ALWAYS_YES = false;\nAUTOREMOVE = false;\n")
        for bad in (flags.replace("true", "false"), flags.replace("false", "true"),
                    flags + 'ALIAS {\n    install = "install -y";\n}', flags + '    "query" = "query -a";'):
            with self.assertRaises(manage.Refused):
                manage.validate_policy(bad)
        manage.validate_policy(flags)

    def test_solver_must_match_expected_changes(self):
        manage.check_plan(self.plan, self.wanted)
        for bad in ("", self.plan.replace("3 package", "4 package"), self.plan.replace("png:", "pkg:"),
                    self.plan.replace("OPNsense", "NetdataLab"), self.plan.replace("0.7.1", "0.7.2"),
                    self.plan.replace("UPGRADED", "REMOVED"), self.plan + "Removed:\n\tnetdata: 1\n"):
            with self.subTest(plan=bad), self.assertRaises(manage.Refused):
                manage.check_plan(bad, self.wanted)

    def test_enrollment_and_inventory_must_match(self):
        target = {manage.AGENT: "2.13.1_1"}
        plan = ("The following 2 package(s) will be affected (of 0 checked):\n\n"
                "New packages to be INSTALLED:\n\tpng: 1.6 [OPNsense]\n\tnetdata-agent: 2.13.1_1 [NetdataLab]\n")
        deps = manage.check_plan(plan, target, enrolling=True)
        self.assertEqual(deps, {"png": "1.6"})
        before = {"opnsense": ("26.7", "OPNsense")}
        after = {**before, manage.AGENT: ("2.13.1_1", manage.REPO), "png": ("1.6", "OPNsense")}
        manage.verify_delta(before, after, target, deps)
        for bad in (dict(after, png=("1.6", manage.REPO)), dict(after, png=("1.7", "OPNsense")),
                    dict(after, opnsense=("26.7.11", "OPNsense")), dict(after, extra=("1", "OPNsense"))):
            with self.assertRaises(manage.Refused):
                manage.verify_delta(before, bad, target, deps)
        for bad in (plan.replace("png", "netdata"), plan.replace("NetdataLab", "OPNsense"),
                    plan.replace("New packages to be INSTALLED", "Installed packages to be UPGRADED")):
            with self.assertRaises(manage.Refused):
                manage.check_plan(bad, target, enrolling=True)

    def test_minimal_enrollment_dependencies_are_vendor_only(self):
        extra = ("abseil", "bash", "jsoncpp", "libuv", "pkgconf", "protobuf")
        plan = ("The following 7 package(s) will be affected (of 0 checked):\n"
                "New packages to be INSTALLED:\n\tnetdata-agent: 2.13.1_6 [NetdataLab]\n"
                + "".join(f"\t{name}: 1.2_3 [OPNsense]\n" for name in extra))
        target = {manage.AGENT: "2.13.1_6"}
        self.assertEqual(set(manage.check_plan(plan, target, enrolling=True)), set(extra))
        for bad in (plan.replace("abseil", "other"), plan.replace("OPNsense", "other")):
            with self.assertRaises(manage.Refused):
                manage.check_plan(bad, target, enrolling=True)
        for name in extra:
            with self.assertRaises(manage.Refused):
                manage.check_plan(self.plan.replace("png:", name + ":"), self.wanted)

    def test_plugin_preview_refusal_does_not_pin_service_state(self):
        live = dict(config={"port": "19995"}, running=True, healthy=True, process="pid 77")
        history = {}
        wanted = {manage.BOOTSTRAP: "0.7.1"}
        self.simulate_windows(["today"] * 8)
        with patch.object(manage, "maintenance"), patch.object(manage, "idle_history", return_value=history), \
                patch.object(manage, "inspect", side_effect=lambda: live.copy()), \
                patch.object(manage, "installed_versions", return_value=self.installed), \
                patch.object(manage, "stage", side_effect=[("local", wanted), ("local", {})]), \
                patch.object(manage, "check_integrity"), patch.object(manage, "private_repos"), \
                patch.object(manage, "check_package_manager", side_effect=manage.Refused("pending pkg")), \
                patch.object(manage.tempfile, "TemporaryDirectory"), patch.object(manage, "command") as cmd:
            with self.assertRaisesRegex(manage.Refused, "pending pkg"):
                manage.scheduled()
            self.assertNotIn("verification", history)
            live.update(running=False, process=None, config={"port": "19997"})
            self.assertEqual(manage.scheduled()["state"], "current")
            cmd.assert_not_called()

    def test_verified_target_retry_rechecks_original_running_process(self):
        live = dict(state="installed", config={"port": "19995"}, running=True, healthy=True, process="pid 77")
        history = {"verification": dict(live, versions=self.wanted)}
        with patch.object(manage, "maintenance"), patch.object(manage, "inspect", return_value=live), \
                patch.object(manage, "installed_versions", return_value=self.wanted), \
                patch.object(manage, "stage", return_value=("private", {})), \
                patch.object(manage, "check_integrity"), patch.object(manage.tempfile, "TemporaryDirectory"):
            with self.assertRaisesRegex(manage.Refused, "restart"):
                manage.transaction("update", history, self.wanted, None)
            self.assertNotIn("last_update", history)
            live["process"] = "pid 91"
            self.assertEqual(manage.transaction("update", history, self.wanted, None)["state"], "current")
            self.assertNotIn("verification", history)
            live["healthy"] = False
            with self.assertRaises(manage.Refused):
                manage.transaction("update", history, self.wanted, None)

    def test_partial_pair_keeps_restart_proof_until_verified(self):
        live = dict(state="installed", config={"port": "19995"}, running=True, healthy=True, process="pid 77")
        partial = {**self.wanted, manage.BOOTSTRAP: self.installed[manage.BOOTSTRAP]}
        history = {"verification": dict(live, versions=self.wanted)}
        with patch.object(manage, "maintenance"), patch.object(manage, "inspect", side_effect=lambda: live.copy()), \
                patch.object(manage, "installed_versions", return_value=partial), \
                patch.object(manage, "idle_history", return_value=history), patch.object(manage, "update_lock"), \
                patch.object(manage, "next_check"), patch.object(manage, "check_integrity"), \
                patch.object(manage, "stage", return_value=("private", {manage.BOOTSTRAP: "0.7.1"})), \
                patch.object(manage.tempfile, "TemporaryDirectory"), patch.object(manage, "apply_packages") as apply:
            self.assertFalse(manage.update_status()["healthy"])
            with self.assertRaisesRegex(manage.Refused, "restart"):
                manage.transaction("update", history, partial, None)
            apply.assert_not_called()
            self.assertEqual(history["verification"]["process"], "pid 77")
            live["process"] = "pid 78"
            self.assertTrue(manage.update_status()["healthy"])

    def test_failed_upgrade_then_previous_catalog_still_checks_integrity(self):
        live = dict(state="installed", config={"port": "19995"}, running=True, healthy=True, process="pid 77")
        history = {"verification": dict(live, versions=self.wanted)}
        with patch.object(manage, "maintenance", side_effect=AssertionError("unexpected lock")), \
                patch.object(manage, "inspect", return_value=live), \
                patch.object(manage, "installed_versions", return_value=self.installed), \
                patch.object(manage, "stage", return_value=("private", {})), \
                patch.object(manage.tempfile, "TemporaryDirectory"), patch.object(manage, "check_integrity") as check:
            check.side_effect = manage.Refused("damaged")
            with self.assertRaisesRegex(manage.Refused, "damaged"):
                manage.transaction("update", history, self.installed, None)
            check.side_effect = None
            self.assertEqual(manage.transaction("update", history, self.installed, None)["state"], "current")
            self.assertNotIn("verification", history)

    def test_archive_must_match_authenticated_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repos" / manage.REPO
            repo.mkdir(parents=True)
            (root / "All").mkdir()
            item = "All/os-netdata-repo-0.7.1.pkg"
            archive = root / item
            archive.write_bytes(b"expected")
            with closing(sqlite3.connect(repo / "db")) as db:
                db.execute("CREATE TABLE packages (name, version, path, pkgsize, cksum)")
                db.execute("INSERT INTO packages VALUES (?, ?, ?, ?, ?)",
                           (manage.BOOTSTRAP, "0.7.1", item, 8, pilot.pkg_sum(b"expected")))
                db.commit()
            # Use native pkg for the checksum on the appliance. Exercise the same contract locally.
            def checksum(binary, verb, quiet, check, expected, target, **kwargs):
                self.assertEqual((binary, verb, quiet, check), (manage.PKG, "checksum", "-q", "-c"))
                return subprocess.CompletedProcess([], int(pilot.pkg_sum(Path(target).read_bytes()) != expected))

            with patch.object(manage, "command", side_effect=checksum):
                manage.verify_archive(root, root, manage.BOOTSTRAP, "0.7.1")
                for bad in (b"tampered", b"short"):
                    archive.write_bytes(bad)
                    with self.assertRaisesRegex(manage.Refused, "differs from signed catalog"):
                        manage.verify_archive(root, root, manage.BOOTSTRAP, "0.7.1")
            with self.assertRaises(manage.Refused):
                manage.verify_archive(root, root, manage.BOOTSTRAP, "0.7.2")

    def test_first_preview_after_local_bootstrap(self):
        progress = "Updating database digests format: . done\n"
        clean = "Checking integrity... done (0 conflicting)\nThe most recent versions of packages are already installed\n"
        reinstall = "Installed packages to be REINSTALLED:\n\tpkg: 2.8.4_2,1"
        for output, error, valid in ((progress + clean, "", True), (progress + reinstall, "", False),
                                     (progress + clean, "unexpected", False), (progress + progress + clean, "", False),
                                     ("Updating database digests format: failed\n" + clean, "", False)):
            with self.subTest(output=output, error=error), \
                    patch.object(manage, "query", side_effect=["2.8.4_2,1", "2.8.4_2,1", "="]), \
                    patch.object(manage, "command", return_value=subprocess.CompletedProcess([], 0, output, error)):
                if valid:
                    manage.check_package_manager(("pkg",))
                else:
                    with self.assertRaises(manage.Refused):
                        manage.check_package_manager(("pkg",))

    def test_package_manager_changes_defer_to_firmware(self):
        with patch.object(manage, "query", side_effect=["2.8.4", "2.8.5"]), self.assertRaises(manage.Refused):
            manage.check_package_manager(("pkg",))

    def test_same_version_package_manager_reinstall_is_not_approved(self):
        for result in ("Installed packages to be REINSTALLED:\n\tpkg: 2.8.4_2,1", ""):
            with patch.object(manage, "query", side_effect=["2.8.4_2,1", "2.8.4_2,1", "="]), \
                    patch.object(manage, "command", return_value=subprocess.CompletedProcess([], 0, result, "")), \
                    self.assertRaises(manage.Refused):
                manage.check_package_manager(("pkg",))

    def test_no_agent_no_network(self):
        with patch.object(manage.os.path, "lexists", return_value=False), \
                patch.object(manage, "stage") as stage:
            self.assertEqual(manage.scheduled(), {"state": "inactive"})
            stage.assert_not_called()

    def test_check_only_reads_signed_index_without_archives(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(manage, "template", return_value=manage.LAB_URL), \
                patch.object(manage, "download") as fetch, patch.object(manage, "command") as command, \
                patch.object(manage, "query", side_effect=[self.index, "<", "<"]), patch.object(manage, "save_history"):
            history = {}
            _, wanted = manage.stage(Path(tmp), self.installed, history, True)
            self.assertEqual(wanted, self.wanted)
            self.assertEqual(history["last_check"]["versions"], self.wanted)
            self.assertEqual([call.args[1] for call in fetch.call_args_list], ["meta.conf", "data.pkg"])
            self.assertEqual([call.args[-4:] for call in command.call_args_list],
                             [("update", "-f", "-r", manage.REPO)])

    def test_manual_check_never_installs_or_consumes_window(self):
        with patch.object(manage.tempfile, "TemporaryDirectory"), \
                patch.object(manage, "stage", return_value=("private", self.wanted)), \
                patch.object(manage, "record_check") as record, patch.object(manage, "command") as command:
            result = manage.transaction("check", {}, self.installed, None)
        self.assertEqual(result["state"], "available")
        record.assert_not_called()
        command.assert_not_called()

    def test_status_and_failure_keep_last_good_versions(self):
        history = {"operation": {"state": "running", "action": "check"}, "last_check": {"versions": self.wanted},
                   "last_update": {"at": "before", "versions": self.installed}}
        agent = dict(state="installed", version=self.installed[manage.AGENT])
        with tempfile.TemporaryDirectory() as tmp, patch.object(manage, "HISTORY", Path(tmp) / "history"), \
                patch.object(manage, "update_lock"), patch.object(manage, "maintenance"), \
                patch.object(manage, "read_owned", side_effect=Path.read_text), patch.object(manage, "inspect", return_value=agent), \
                patch.object(manage, "installed_versions", return_value=self.installed), patch.object(manage, "download") as fetch, \
                patch.object(manage, "next_check", return_value=None), patch.object(manage, "query", return_value="<"):
            manage.finish(history, "failed", "Catalog unavailable")
            info = manage.update_status()["updates"]
            self.assertEqual(info["available"], self.wanted)
            self.assertEqual(info["last_update"]["at"], "before")
            self.assertEqual(info["last_failure"]["message"], "Catalog unavailable")
            self.assertIsNone(info["next_check"])
            fetch.assert_not_called()
            with patch.object(manage, "installed_versions", return_value=self.wanted), \
                    patch.object(manage, "query", return_value="="):
                self.assertEqual(manage.update_status()["updates"]["available"], {})

    def test_poll_during_worker_and_after_interruption(self):
        history = {"operation": {"state": "running", "action": "update", "started": "before"}}
        with patch.object(manage, "update_lock", side_effect=manage.UpdateBusy()), \
                patch.object(manage, "read_history", return_value=history), patch.object(manage, "maintenance") as lock:
            self.assertEqual(manage.update_status()["state"], "updating")
            lock.assert_not_called()
            self.assertEqual(manage.idle_history()["last_failure"]["state"], "interrupted")

    def test_failure_is_sanitized_and_retries_remain_reserved(self):
        self.simulate_windows(["today", "today"])
        with patch.object(manage, "maintenance"), patch.object(manage, "installed_versions", return_value=self.installed), \
                patch.object(manage, "stage", side_effect=OSError("private diagnostic")), \
                patch.object(manage, "record_check") as reserve, patch.object(manage, "save_history") as save:
            with self.assertRaises(OSError):
                manage.scheduled()
            reserve.assert_called_once()
            failure = save.call_args.args[0]["last_failure"]
            self.assertEqual(failure["state"], "failed")
            self.assertNotIn("private diagnostic", failure["message"])

    def simulate_windows(self, windows):
        self.enterContext(patch.object(manage, "idle_history", return_value={}))
        self.enterContext(patch.object(manage, "save_history"))
        self.enterContext(patch.object(manage, "update_lock"))
        for obj, name, value in (
            (manage.os.path, "lexists", True), (manage, "due", True), (manage, "record_check", None),
        ):
            self.enterContext(patch.object(obj, name, return_value=value))
        self.enterContext(patch.object(manage, "current_window", side_effect=windows))

    def test_recheck_before_install(self):
        self.simulate_windows(["today", "today"])
        with patch.object(manage, "maintenance"), patch.object(manage.tempfile, "TemporaryDirectory"), \
                patch.object(manage, "installed_versions", side_effect=[self.installed, {}]), \
                patch.object(manage, "stage", return_value=("", self.wanted)), \
                patch.object(manage, "command") as command:
            with self.assertRaisesRegex(manage.Refused, "changed"):
                manage.scheduled()
            command.assert_not_called()

    def test_defer_when_disabled_or_window_ends(self):
        self.simulate_windows(["today", "today", None])
        with patch.object(manage, "maintenance"), patch.object(manage.tempfile, "TemporaryDirectory"), \
                patch.object(manage, "installed_versions", return_value=self.installed), \
                patch.object(manage, "stage", return_value=("", self.wanted)), \
                patch.object(manage, "command") as command:
            self.assertEqual(manage.scheduled(), {"state": "deferred"})
            command.assert_not_called()

    def test_inventory_read_can_cross_window_boundary(self):
        ticks = ["today"]
        def inventory():
            ticks[0] = None
            return {}
        with patch.object(manage, "current_window", side_effect=lambda: ticks[0]), \
                patch.object(manage, "packages_snapshot", side_effect=inventory), \
                patch.object(manage, "save_history"), patch.object(manage, "check_package_manager"), \
                patch.object(manage, "private_repos", return_value=("pkg",)), \
                patch.object(manage, "command", return_value=subprocess.CompletedProcess([], 1, self.plan, "")) as cmd:
            self.assertFalse(manage.apply_packages(Path("/unused"), "local", self.wanted, {}, "today"))
            self.assertEqual(len(cmd.call_args_list), 2)

    def test_check_again_after_package_preview(self):
        self.simulate_windows(["today", "today", "today", "new-window"])
        with patch.object(manage, "maintenance"), patch.object(manage.tempfile, "TemporaryDirectory"), \
                patch.object(manage, "installed_versions", return_value=self.installed), \
                patch.object(manage, "stage", return_value=("config", self.wanted)), \
                patch.object(manage, "inspect"), patch.object(manage, "check_package_manager"), \
                patch.object(manage, "packages_snapshot", return_value={}), \
                patch.object(manage, "private_repos", return_value=("pkg",)), \
                patch.object(manage, "command", return_value=subprocess.CompletedProcess([], 1, self.plan, "")) as cmd:
            self.assertEqual(manage.scheduled(), {"state": "deferred"})
            self.assertEqual([call.args[:3] for call in cmd.call_args_list],
                             [("pkg", "update", "-f"), ("pkg", "install", "-Un")])


class LifecycleTest(unittest.TestCase):
    def test_values(self):
        for port in ("1024", "19999", "65535"):
            self.assertEqual(manage.settings("0", port)["port"], port)
        for port in ("1023", "65536", "019999", "1234\n", "19999 1", "19999;"):
            with self.assertRaises(manage.Refused):
                manage.settings("1", port)
        with self.assertRaises(manage.Refused):
            manage.settings("yes", "19999")

    def test_stock_package_or_registration_blocks_changes(self):
        base = "os-netdata-repo|0.6|unknown|opnsense/os-netdata-repo|0"
        for extra, names in (("\nnetdata|2|OPNsense|net-mgmt/netdata|0", ""), ("", ",os-netdata")):
            for action in ("install", "apply", "stop", "remove"):
                with patch.object(manage, "query", side_effect=[base + extra, manage.BOOTSTRAP + names]), \
                        patch.object(manage, "command") as command, self.assertRaisesRegex(manage.Refused, "stock"):
                    try:
                        manage.execute(action, ["1", "19999"])
                    finally:
                        command.assert_not_called()

    def test_repair_does_not_restart_or_install(self):
        values = manage.settings("1", "19999")
        before = dict(state="repair", config=values, running=True, healthy=True, vital=False)
        with patch.object(manage, "inspect", side_effect=[before, dict(before, state="installed")]), \
                patch.object(manage, "command") as command, patch.object(manage, "refresh") as refresh, \
                patch.object(manage, "configure"), patch.object(manage, "service") as service, \
                patch.object(manage, "install") as install:
            command.return_value = subprocess.CompletedProcess([], 0, "", "")
            manage.execute("repair", ["1", "19999"])
            command.assert_called_with(manage.PKG, "set", "-yv", "1", manage.AGENT)
            refresh.assert_called_once()
            service.assert_not_called()
            install.assert_not_called()

    def test_restore_missing_startup_file_with_healthy_listener(self):
        before = {"config": None, "running": True}
        values = manage.settings("0", "19995")
        with patch.object(manage, "healthy", return_value=True) as healthy, \
                patch.object(manage, "check_port", side_effect=manage.Refused("in use")), \
                patch.object(manage, "configure") as write, patch.object(manage, "service") as service:
            manage.apply_settings(before, values)
            healthy.assert_called_once_with("19995")
            write.assert_called_once_with(values)
            service.assert_not_called()

    def test_repair_rejects_unrelated_listener(self):
        before = {"config": None, "running": True}
        with patch.object(manage, "healthy", return_value=False), \
                patch.object(manage, "check_port", side_effect=manage.Refused("in use")), \
                patch.object(manage, "configure") as write:
            with self.assertRaisesRegex(manage.Refused, "in use"):
                manage.apply_settings(before, manage.settings("1", "19995"))
            write.assert_not_called()

    def test_ping_timeout_is_unhealthy(self):
        timeout = subprocess.TimeoutExpired(["netdatacli", "ping"], 3)
        with patch.object(manage.subprocess, "run", side_effect=timeout):
            self.assertFalse(manage.healthy("19995"))

    def test_socket_readiness(self):
        ready = subprocess.CompletedProcess
        calls = [
            ready([], 0), ready([], 0), ready([], 255, ""),
            ready([], 0), ready([], 0, "pong\n"),
            ready([], 0, "netdata netdata 42 8 tcp4 127.0.0.1:19999 *:*"),
            ready([], 0),
        ]
        with patch.object(manage.subprocess, "run", side_effect=calls), patch.object(manage.time, "sleep") as pause:
            manage.service("start", "19999")
            pause.assert_called_once()

    def test_stopped_stays_stopped(self):
        before = {"config": manage.settings("0", "19999"), "running": False}
        values = manage.settings("1", "19996")
        with patch.object(manage, "check_port"), patch.object(manage, "configure") as write, \
                patch.object(manage, "service") as service:
            manage.apply_settings(before, values)
            write.assert_called_once_with(values)
            service.assert_not_called()

    def test_competing_service_blocks_enrollment_and_control(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            script = root / "rc.d" / "netdata"
            shadow = root / "netdata"
            shadow.symlink_to("missing")
            with patch.object(manage, "SERVICE", script), patch.object(manage, "current"), \
                    patch.object(manage, "query", return_value=f"{root} {script.parent}"), \
                    patch.object(manage, "command") as cmd:
                for installed in (None, ("2.13.1_6", manage.REPO, "net-mgmt/netdata-agent", "1")):
                    with patch.object(manage, "inventory", return_value=installed):
                        with self.assertRaisesRegex(manage.Refused, "competing"):
                            manage.inspect()
                cmd.assert_not_called()

    def test_service_checksum_checked_before_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "netdata"
            script.write_text("changed")
            script.chmod(0o755)
            installed = ("2.13.1_6", manage.REPO, "net-mgmt/netdata-agent", "1")
            def query(*args):
                if args[0] == "sysrc":
                    return tmp
                if args[1] == "query":
                    return f"{script} 2$expected"
                return "netdata-agent-2.13.1_6"
            with patch.object(manage, "SERVICE", script), patch.object(manage, "current"), \
                    patch.object(manage, "inventory", return_value=installed), \
                    patch.object(manage, "read_owned", return_value="pilot\n"), \
                    patch.object(manage, "query", side_effect=query), \
                    patch.object(manage, "command", side_effect=manage.Refused("checksum")) as cmd:
                with self.assertRaisesRegex(manage.Refused, "checksum"):
                    manage.inspect()
                cmd.assert_called_once_with(manage.PKG, "checksum", "-q", "-c", "2$expected", str(script))

    def test_partial_removal_only_cleans_managed_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("RC", "RECORD", "HISTORY", "ACTIVE", "MARKER", "DAEMON", "SERVICE"):
                self.enterContext(patch.object(manage, name, root / name))
            self.enterContext(patch.object(manage, "inventory", return_value=None))
            self.enterContext(patch.object(manage, "query", return_value=str(root)))
            self.enterContext(patch.object(manage, "read_owned", side_effect=Path.read_text))
            self.enterContext(patch.object(manage, "template", return_value="disabled"))
            self.enterContext(patch.object(manage, "running", return_value=False))
            manage.ACTIVE.write_text("disabled")
            manage.RECORD.write_text("[]")
            manage.RC.write_text("unmanaged")
            with self.assertRaises(manage.Refused):
                manage.execute("remove", [])
            self.assertEqual(manage.RC.read_text(), "unmanaged")
            self.assertTrue(manage.RECORD.exists())
            manage.RC.unlink()
            manage.configure(manage.settings("1", "19995"))
            self.assertEqual(manage.inspect()["state"], "cleanup")
            self.assertEqual(manage.execute("remove", [])["state"], "available")
            self.assertFalse(manage.RC.exists() or manage.RECORD.exists())
            self.assertEqual(manage.ACTIVE.read_text(), "disabled")

    def test_failed_delete_reprotects_agent(self):
        def run(*args, **kwargs):
            if args[1] == "delete":
                raise manage.Refused("delete failed")

        with patch.object(manage, "query", return_value="0"), patch.object(manage, "inventory", return_value=True), \
                patch.object(manage, "command", side_effect=run) as command, \
                patch.object(manage, "refresh") as refresh:
            with self.assertRaisesRegex(manage.Refused, "delete failed"):
                manage.remove({"running": False})
            command.assert_called_with(manage.PKG, "set", "-yv", "1", manage.AGENT)
            refresh.assert_called_once()


if __name__ == "__main__":
    unittest.main()
