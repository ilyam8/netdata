# SPDX-License-Identifier: GPL-3.0-or-later
"""Fixed configd operations for the OPNsense 26.7 loopback pilot."""

from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timedelta
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import syslog
import tempfile
import time

PKG = "/usr/local/sbin/pkg"
AGENT = "netdata-agent"
BOOTSTRAP = "os-netdata-repo"
STOCK = {"netdata", "os-netdata", "os-netdata-devel"}
# Both versions are authorized together by the signed 26.7 catalog.
PLUGIN_VERSION = re.compile(r"0\.[78](?:\.(?:0|[1-9][0-9]{0,5}))?")
AGENT_VERSION = re.compile(r"2\.13\.(?:0|[1-9][0-9]{0,5})(?:\.[1-9][0-9]{0,5})?(?:_[1-9][0-9]{0,5})?")
REPO = "NetdataLab"
LAB_URL = "http://127.0.0.1:18796/opnsense/${ABI}/26.7/latest"
REPOS = Path("/usr/local/etc/pkg/repos")
ACTIVE = REPOS / "NetdataLab.conf"
SAMPLE = REPOS / "NetdataLab.conf.sample"
MARKER = Path("/usr/local/share/netdata-agent.provider")
DAEMON = Path("/usr/local/sbin/netdata")
SERVICE = Path("/usr/local/etc/rc.d/netdata")
RC = Path("/etc/rc.conf.d/netdata")
LOCK = "/tmp/pkg_upgrade.progress"
RECORD = Path("/var/db/netdataagent-update.json")
HISTORY = Path("/var/db/netdataagent-history.json")
UPDATE_LOCK = "/var/run/netdataagent-update.lock"
STOCK_FILES = ("/usr/local/opnsense/version/netdata",
               "/usr/local/opnsense/service/templates/OPNsense/Netdata/+TARGETS")
OTHER_FILES = ("/opt/netdata", "/usr/sbin/netdata", "/usr/local/bin/netdata")
RC_PATTERN = r'# Managed by os-netdata-repo\nnetdata_enable="(YES|NO)"\nnetdata_args="-i 127\.0\.0\.1:([0-9]+)"\n'


class Refused(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Refused(message)


def command(*args, allowed=(0,), timeout=15, confirmation=None):
    result = subprocess.run(args, input=confirmation, stdin=subprocess.DEVNULL if confirmation is None else None,
                            capture_output=True, text=True,
                            timeout=timeout, errors="replace")
    if result.returncode not in allowed:
        if args[:2] == (PKG, "-R"):
            raise Refused("Package operation failed. Check the signed NetdataLab catalog and OPNsense dependencies.")
        raise Refused(f"{Path(args[0]).name} {args[1]} failed. Check the appliance and refresh.")
    return result


def query(*args):
    return command(*args).stdout.strip()


def read_owned(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
            "Unexpected file ownership or permissions. Inspect the installation.")
    return path.read_text()


def replace(path, text):
    if os.path.lexists(path) and read_owned(path) == text:
        return
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        tmp.write(text)
        tmp.flush()
        os.fchmod(tmp.fileno(), 0o644)
        os.replace(tmp.name, path)


def template(enabled):
    sample = read_owned(SAMPLE)
    require(sample.count("enabled: no") == 1 and '"http://127.0.0.1:18796/' in sample,
            "Invalid lab repository template.")
    return sample.replace("enabled: no", "enabled: yes") if enabled else sample


def refresh():
    # Firmware can call this during package replacement or boot, including with the origin offline.
    replace(ACTIVE, template(False))


def settings(enabled, port):
    require(enabled in ("0", "1") and re.fullmatch("[1-9][0-9]{3,4}", port)
            and 1024 <= int(port) <= 65535, "Use a port from 1024 to 65535.")
    return {"enabled": enabled, "port": port}


def current():
    if not os.path.lexists(RC):
        return None
    match = re.fullmatch(RC_PATTERN, read_owned(RC))
    require(match, "A different startup file exists. Back it up and resolve ownership first.")
    return settings("1" if match[1] == "YES" else "0", match[2])


def configure(values):
    flag = "YES" if values["enabled"] == "1" else "NO"
    replace(RC, f'# Managed by os-netdata-repo\nnetdata_enable="{flag}"\n'
                f'netdata_args="-i 127.0.0.1:{values["port"]}"\n')


def running():
    return command("pgrep", "-x", "netdata", allowed=(0, 1)).returncode == 0


def healthy(port):
    # netdatacli exits 255 until the daemon has opened its command socket.
    try:
        ping = command("netdatacli", "ping", allowed=(0, 1, 255), timeout=3)
    except subprocess.TimeoutExpired:
        # A stuck daemon still needs to be stoppable through its verified rc service.
        return False
    if ping.returncode or ping.stdout.strip() != "pong":
        return False
    listeners = set()
    for line in query("sockstat", "-46l", "-P", "tcp").splitlines():
        fields = line.split()
        if len(fields) >= 7 and fields[1] == "netdata":
            listeners.add(fields[5])
    return listeners == {"127.0.0.1:" + port}


def validate_policy(config, changing=True):
    # pkg expands command aliases before applying the built-in options.
    require(not re.search(r'^\s*"?(query|rquery|version|install|delete|set|check|update|checksum|which|fetch)"?\s*=',
                          config, re.M), "Remove pkg command overrides before managing Netdata.")
    if not changing:
        return
    flags = dict(re.findall(r"^(\w+) = (true|false);$", config, re.M))
    for name in ("RUN_SCRIPTS", "PKG_TRIGGERS_ENABLE", "HANDLE_RC_SCRIPTS", "AUTOREMOVE",
                 "ASSUME_ALWAYS_YES", "DEFAULT_ALWAYS_YES"):
        expected = "true" if name in ("RUN_SCRIPTS", "PKG_TRIGGERS_ENABLE") else "false"
        require(flags.get(name) == expected, f"Check pkg setting {name}. Expected {expected}.")


def packages_snapshot():
    packages = {}
    for line in query(PKG, "query", "-a", "%n|%v|%R|%o|%V").splitlines():
        name, version, repo, origin, vital = line.split("|")
        require(name not in packages, "Unexpected duplicate package in the inventory.")
        packages[name] = (version, repo, origin, vital)
    return packages


def inventory():
    packages = packages_snapshot()
    plugins = set(query("pluginctl", "-g", "system.firmware.plugins").split(","))
    require(not STOCK.intersection(packages.keys() | plugins)
            and not any(map(os.path.lexists, STOCK_FILES)),
            "OPNsense manages Netdata. Remove the stock plugin, package and registration separately before switching.")
    require(BOOTSTRAP in packages and BOOTSTRAP in plugins,
            "Register the Netdata Agent plugin in Firmware first.")
    require(not any(map(os.path.lexists, OTHER_FILES)), "Another Netdata installation exists.")
    return packages.get(AGENT)


def check_service_path():
    # service(8) searches /etc/rc.d before local_startup, independent of pkg ownership.
    paths = query("sysrc", "-n", "local_startup").split()
    require(str(SERVICE.parent) in [path.rstrip("/") for path in paths],
            "The package service directory is missing from local_startup.")
    for path in ["/etc/rc.d", *paths]:
        require(re.fullmatch(r"/[\w./+-]*", path), "Check the service search path.")
        entry = Path(path) / SERVICE.name
        require(entry == SERVICE or not os.path.lexists(entry), "Resolve the competing Netdata service first.")


def check_service_script():
    # pkg which still reports the registered owner after a local replacement.
    read_owned(SERVICE)
    require(os.access(SERVICE, os.X_OK), "The Netdata service script is not executable.")
    prefix = f"{SERVICE} "
    entries = query(PKG, "query", "%Fp %Fs", AGENT).splitlines()
    sums = [line[len(prefix):] for line in entries if line.startswith(prefix)]
    require(len(sums) == 1 and sums[0], "Cannot determine the package service checksum.")
    command(PKG, "checksum", "-q", "-c", sums[0], str(SERVICE))


def inspect():
    installed = inventory()
    check_service_path()
    config = current()
    if not installed:
        require(not any(map(os.path.lexists, (MARKER, DAEMON, SERVICE))) and not running(),
                "Netdata files or a process remain. Check the previous installation first.")
        require(read_owned(ACTIVE) == template(False), "Reload the firmware repository settings first.")
        if config or any(map(os.path.lexists, (RECORD, HISTORY))):
            return {"state": "cleanup", "feed": False}
        return {"state": "available", "feed": False}

    version, repo, origin, vital = installed
    require(AGENT_VERSION.fullmatch(version) and repo == REPO and origin == "net-mgmt/netdata-agent"
            and vital in ("1", "0") and read_owned(MARKER) == "pilot\n",
            "The installed Agent does not match the Netdata pilot.")
    for path in (MARKER, DAEMON, SERVICE, "/usr/local/sbin/netdatacli"):
        require(query(PKG, "which", "-q", path) == f"{AGENT}-{version}", "Unexpected Agent file owner.")
    check_service_script()
    live = running()
    process = None
    if live:
        status = command("service", "netdata", "onestatus", allowed=(0, 1))
        require(status.returncode == 0 and status.stdout.strip(), "An unmanaged Agent is running.")
        process = status.stdout.strip()
    isolated = os.path.lexists(ACTIVE) and read_owned(ACTIVE) == template(False)
    expected = executable_version(version)
    ready = bool(live and config and healthy(config["port"]) and live_version() == expected)
    return {"state": "installed" if vital == "1" and config and isolated else "repair",
            "version": version, "feed": isolated, "config": config, "running": live,
            "healthy": ready, "vital": vital == "1", "process": process}


def executable_version(version):
    release = version.split("_")[0]
    if release.count(".") == 3:
        base, nightly = release.rsplit(".", 1)
        release = f"{base}-{nightly}-nightly"
    expected = "netdata v" + release
    require(query(str(DAEMON), "-v") == expected, "The installed Agent does not match the package.")
    return expected


def live_version():
    try:
        return command("netdatacli", "version", allowed=(0, 1, 255), timeout=3).stdout.strip()
    except subprocess.TimeoutExpired:
        return ""


def check_integrity():
    result = command(PKG, "check", "-qnds", BOOTSTRAP, AGENT, timeout=90)
    require(not (result.stdout + result.stderr).strip(), "Check package integrity and dependencies.")


def verify_service(previous, after):
    require(previous["config"] == after["config"] and previous["running"] == after["running"],
            "Service state changed. Restore the original startup and running state before retrying.")
    if after["running"]:
        require(after["healthy"] and previous["process"] != after["process"],
                "Verify the live Agent version and restart the service before retrying.")


def private_repos(directory, config, vendor):
    directory.mkdir()
    if vendor:
        shutil.copyfile(REPOS / "OPNsense.conf", directory / "OPNsense.conf")
    (directory / ACTIVE.name).write_text(config)
    return PKG, "-R", str(directory), "-o", "AUTOREMOVE=false"


def install(values):
    # Hold the updater lock during staging. Firmware remains free to run until the local apply.
    with update_lock(), tempfile.TemporaryDirectory(prefix="netdata-install-", dir="/var/tmp") as tmp:
        require(inspect()["state"] == "available", "Check existing Agent ownership before installing.")
        plugin = plugin_version()
        directory = Path(tmp)
        local, wanted = stage(directory, {BOOTSTRAP: plugin}, {}, False, enrolling=True)
        with maintenance():
            require(inspect()["state"] == "available" and plugin_version() == plugin,
                    "Installation changed during download. Refresh first.")
            check_port(values["port"])
            apply_packages(directory, local, wanted, {}, None, enrolling=True)
            result = inspect()
            require(result["version"] == wanted[AGENT] and not result["running"], "Unexpected installed Agent.")
            return configure_agent(result, values, start=True)


def service(action, port):
    command("service", "netdata", "one" + action, timeout=55)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if action == "stop":
            if not running():
                return
        elif running() and healthy(port) and command("service", "netdata", "onestatus", allowed=(0, 1)).returncode == 0:
            return
        time.sleep(0.25)
    raise Refused("The service did not reach the requested state. Check its listener and logs.")


def check_port(port):
    with socket.socket() as test:
        try:
            test.bind(("127.0.0.1", int(port)))
        except OSError as error:
            raise Refused("The selected loopback port is unavailable.") from error


def apply_settings(before, values, start=False):
    old = before["config"]
    # A running pilot can outlive its startup file. Its own socket is already bound.
    if old is None:
        change_port = not (before["running"] and healthy(values["port"]))
    else:
        change_port = old["port"] != values["port"]
    if change_port and not start:
        check_port(values["port"])
    configure(values)
    try:
        if before["running"] and change_port:
            service("restart", values["port"])
        elif start and not before["running"]:
            service("start", values["port"])
    except (Refused, OSError, subprocess.SubprocessError):
        if old:
            configure(old)
            # Never launch a second daemon while the result of a start is uncertain.
            if before["running"] and command("service", "netdata", "onestatus", allowed=(0, 1)).returncode == 0:
                service("restart", old["port"])
        raise


def remove(before):
    require(query(PKG, "query", "%?r", AGENT) == "0", "Other packages depend on this Agent.")
    if before["running"]:
        service("stop", None)
    refresh()
    try:
        command(PKG, "set", "-yv", "0", AGENT)
        command(PKG, "delete", "-y", AGENT, timeout=None)
    finally:
        if inventory():
            command(PKG, "set", "-yv", "1", AGENT)
        else:
            cleanup_removed()


def cleanup_removed():
    # A power loss can interrupt the last part of removal. Only touch plugin-owned state.
    if current():
        RC.unlink()
    for path in (RECORD, HISTORY):
        if os.path.lexists(path):
            read_owned(path)
            path.unlink()


def configure_agent(before, values, start=False):
    check_integrity()
    if not before["vital"]:
        command(PKG, "set", "-yv", "1", AGENT)
    apply_settings(before, values, start=start)
    refresh()
    after = inspect()
    require(after["state"] == "installed" and after["running"] == (start or before["running"])
            and (not after["running"] or after["healthy"]), "Verify the Agent installation and service.")
    return after


def execute(action, args):
    before = inspect()
    if action == "repair":
        require(before["state"] == "repair", "The Agent state changed. Refresh first.")
        return configure_agent(before, settings(*args))
    elif action == "remove":
        if before["state"] == "cleanup":
            cleanup_removed()
        else:
            require(before["state"] in ("installed", "repair"), "No pilot Agent to remove.")
            remove(before)
    else:
        require(before["state"] == "installed", "Install or repair the pilot Agent first.")
        if action == "apply":
            apply_settings(before, settings(*args))
        else:
            require(action in ("start", "stop", "restart"), "Unknown action.")
            require(before["running"] == (action != "start"), "The service state changed. Refresh first.")
            service(action, before["config"]["port"])
    after = inspect()
    require(after["state"] == ("available" if action == "remove" else "installed"),
            "The operation is incomplete. Refresh and check the Agent.")
    if action in ("start", "restart", "apply") and after["running"]:
        require(after["healthy"], "Check the live Agent version, listener and service.")
    return after


@contextmanager
def exclusive(path, busy):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), "r+") as lock:
        info = os.fstat(lock.fileno())
        require(info.st_uid == 0 and stat.S_ISREG(info.st_mode), "Check the maintenance lock file.")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise busy from error
        yield


class UpdateBusy(Refused):
    pass


def update_lock():
    return exclusive(UPDATE_LOCK, UpdateBusy("A Netdata update operation is already running."))


def maintenance():
    # Match the firmware launcher's non-blocking lock. Direct pkg use still requires operator coordination.
    return exclusive(LOCK, Refused("Firmware or Agent maintenance is in progress. Refresh when it finishes."))


def installed_versions(agent=None):
    if agent is None:
        agent = inspect()
    if agent["state"] == "available":
        return {}
    require(agent["state"] == "installed", "Repair the Agent before updating.")
    return {BOOTSTRAP: plugin_version(), AGENT: agent["version"]}


def plugin_version():
    plugin = query(PKG, "query", "%v|%o|%R", BOOTSTRAP).split("|")
    require(len(plugin) == 3 and PLUGIN_VERSION.fullmatch(plugin[0]) and plugin[1] == "opnsense/" + BOOTSTRAP
            and plugin[2] in ("unknown-repository", REPO), "Unexpected plugin owner or version.")
    return plugin[0]


def catalog_versions(index):
    versions = {}
    for row in index.splitlines():
        name, version, origin = row.split("|")
        require(name not in versions and (
            (name == BOOTSTRAP and origin == "opnsense/" + name and PLUGIN_VERSION.fullmatch(version))
            or (name == AGENT and origin == "net-mgmt/" + name and AGENT_VERSION.fullmatch(version))
        ), "Unexpected package in the signed lab catalog.")
        versions[name] = version
    require(versions.keys() == {BOOTSTRAP, AGENT}, "Incomplete signed lab catalog.")
    return versions


def candidates(versions, installed):
    wanted = {}
    for name, old in installed.items():
        new = versions[name]
        if old != new:
            require(query(PKG, "version", "-t", old, new) == "<",
                    "Catalog is behind the installed pair. Verify the release before updating.")
            wanted[name] = new
    return wanted


def download(directory, item):
    # Only fixed lab names and versions validated against the signed catalog enter these paths.
    url = LAB_URL.replace("${ABI}", "FreeBSD:15:amd64") + "/" + item
    try:
        command("/usr/bin/fetch", "-q", "-T", "10", "-o", str(directory / item), url, timeout=90)
    except (Refused, subprocess.TimeoutExpired) as error:
        raise Refused(f"Cannot download {item} from NetdataLab. Check the update repository.") from error


def verify_archive(database, directory, name, version):
    # pkg 2.8.4 treats file:// archives as cached. Compare against the authenticated private
    # index before pkg can open any archive. rquery does not expose path, size or checksum.
    uri = (database / "repos" / REPO / "db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as index:
        rows = index.execute("SELECT path, pkgsize, cksum FROM packages WHERE name=? AND version=?",
                             (name, version)).fetchall()
    item = f"All/{name}-{version}.pkg"
    require(len(rows) == 1 and rows[0][0] == item, "Unexpected archive path in signed catalog.")
    archive = directory / item
    require(archive.stat().st_size == rows[0][1], "Archive size differs from signed catalog.")
    result = command(PKG, "checksum", "-q", "-c", rows[0][2], str(archive), allowed=(0, 1), timeout=90)
    require(result.returncode == 0, "Archive checksum differs from signed catalog.")


def check_package_manager(pkg):
    # Live installs check for a pkg upgrade before processing targets. Dry runs skip that step.
    installed = query(PKG, "query", "%v", "pkg")
    available = query(*pkg, "rquery", "-U", "-r", "OPNsense", "%v", "pkg")
    require(installed and available == installed, "Update OPNsense before installing Netdata packages.")
    require(query(PKG, "version", "-t", installed.split(",")[0], "2.8.4_2") in ("=", ">"),
            "Update OPNsense before previewing local packages.")
    # A same-version vendor rebuild can still request a pkg reinstall on the live pass.
    preview = command(*pkg, "install", "-Un", "-r", "OPNsense", "pkg")
    # The first solver run after pkg add can populate missing manifest digests.
    lines = preview.stdout.strip().splitlines()
    unchanged = "The most recent versions of packages are already installed"
    integrity = "Checking integrity... done (0 conflicting)"
    require(not preview.stderr.strip() and lines in (
        [unchanged], [integrity, unchanged], ["Updating database digests format: . done", integrity, unchanged],
    ), "Resolve package manager changes through OPNsense before installing.")


def stage(directory, installed, history, check_only, enrolling=False):
    # Keep network waits and signature checks off the live package database and firmware lock.
    root = directory / "catalog"
    root.mkdir()
    for item in ("meta.conf", "data.pkg"):
        download(root, item)
    template_text = template(True)
    require(template_text.count(LAB_URL) == 1, "Unexpected lab catalog URL.")
    local = template_text.replace(LAB_URL, root.as_uri())
    database = directory / "db"
    database.mkdir()
    pkg = private_repos(directory / "check", local, vendor=False) + ("-o", "PKG_DBDIR=" + str(database))
    command(*pkg, "update", "-f", "-r", REPO)
    index = query(*pkg, "rquery", "-U", "-r", REPO, "%n|%v|%o")
    versions = catalog_versions(index)
    if enrolling:
        require(versions[BOOTSTRAP] == installed[BOOTSTRAP],
                "Install the matching verified bootstrap before enrolling the Agent.")
        wanted = {AGENT: versions[AGENT]}
    else:
        wanted = candidates(versions, installed)
        history["last_check"] = {"at": timestamp(), "versions": versions}
        save_history(history)
        if check_only:
            return local, wanted
    (root / "All").mkdir()
    for name, version in wanted.items():
        download(root, f"All/{name}-{version}.pkg")
        verify_archive(database, root, name, version)
    return local, wanted


def minute(value):
    require(isinstance(value, str) and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value),
            "Check the maintenance window times.")
    return int(value[:2]) * 60 + int(value[3:])


def eligible_window(policy, now, host_id):
    """Use appliance wall time. Both halves of an overnight window share a start date."""
    require(isinstance(policy, dict) and policy.get("automatic") in ("0", "1")
            and policy.get("randomize") in ("0", "1"), "Check automatic update settings.")
    if policy["automatic"] == "0":
        return None
    start, end = minute(policy.get("windowstart")), minute(policy.get("windowend"))
    duration = (end - start) % 1440
    require(duration, "The maintenance window cannot have equal start and end times.")
    current = now.hour * 60 + now.minute
    elapsed = (current - start) % 1440
    if elapsed >= duration:
        return None
    day = now.date() - timedelta(days=int(current < start))
    key = f"{day}/{start}/{end}/{policy['randomize']}"
    if policy["randomize"] == "1":
        require(host_id, "Cannot randomize without an appliance ID.")
        # One reproducible draw per appliance and window, including after a reboot.
        digest = hashlib.sha256(f"{host_id}/{key}".encode()).digest()
        if elapsed < int.from_bytes(digest[:8], "big") % duration:
            return None
    return key


def schedule():
    policy = json.loads(query("pluginctl", "-g", "OPNsense.netdataagent.schedule"))
    # OPNsense's legacy XML reader treats every <schedule> as a repeating element.
    if isinstance(policy, list):
        require(len(policy) == 1, "Expected one automatic update schedule.")
        policy = policy[0]
    require(isinstance(policy, dict), "Check automatic update settings.")
    return policy, read_owned(Path("/etc/hostid")).strip()


def current_window():
    policy, host_id = schedule()
    return eligible_window(policy, datetime.now(), host_id)


def next_check():
    policy, host_id = schedule()
    if policy.get("automatic") == "0":
        return None
    retries = {item["window"]: item["retry"] for item in check_records()}
    # Walk real cron ticks, preserving gaps and repeated minutes on clock changes.
    start = math.ceil(time.time() / 60) * 60
    for tick in range(start, start + 4 * 86400, 60):
        when = datetime.fromtimestamp(tick)
        key = eligible_window(policy, when, host_id)
        if key and (key not in retries or 0 < retries[key] <= tick):
            return when.astimezone().isoformat(timespec="seconds")
    return None


def check_records():
    if not os.path.lexists(RECORD):
        return []
    records = json.loads(read_owned(RECORD))
    if isinstance(records, dict):  # Initial pilot stored a single window.
        records = [records]
    require(isinstance(records, list) and 1 <= len(records) <= 2 and all(
        isinstance(item, dict) and isinstance(item.get("window"), str)
        and type(item.get("retry")) is int and item["retry"] >= 0 for item in records
    ), "Check the automatic update record.")
    return records


def due(window):
    if not window:
        return False
    for record in check_records():
        if record["window"] == window:
            return 0 < record["retry"] <= time.time()
    return True


def record_check(window, retry=0):
    # A clock change can revisit both start dates of an overnight schedule.
    previous = [item for item in check_records() if item["window"] != window]
    records = [{"window": window, "retry": retry}, *previous[:1]]
    replace(RECORD, json.dumps(records) + "\n")


def read_history():
    if not os.path.lexists(HISTORY):
        return {}
    history = json.loads(read_owned(HISTORY))
    require(isinstance(history, dict) and isinstance(history.get("operation"), dict),
            "Check the update history.")
    return history


def save_history(history):
    replace(HISTORY, json.dumps(history) + "\n")


def timestamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def finish(history, state, message=None):
    operation = history["operation"]
    operation.update(state=state, finished=timestamp())
    if message:
        operation["message"] = message
        history["last_failure"] = operation.copy()
    save_history(history)


def idle_history():
    # Only the lock owner can claim a previous worker was interrupted.
    history = read_history()
    if history.get("operation", {}).get("state") == "running":
        operation = history["operation"]
        operation.update(state="interrupted", message="Update interrupted. Verify installed versions before retrying.")
        history["last_failure"] = operation.copy()
    return history


def update_status():
    try:
        with update_lock():
            history = idle_history()
        # A dashboard poll must never make the vendor firmware launcher skip a run.
        status = inspect()
        if status["state"] == "installed":
            history["installed"] = installed_versions(status)
            pending = history.get("verification")
            if (pending and pending["versions"][AGENT] == history["installed"][AGENT]
                    and pending["process"] and pending["process"] == status["process"]):
                # The same release string can represent two different package revisions.
                status["healthy"] = False
            if history.get("last_check"):
                try:
                    history["available"] = candidates(history["last_check"]["versions"], history["installed"])
                except Refused:
                    # An older cached catalog must not hide current state or prevent a new check.
                    history["available"] = {}
            history["next_check"] = next_check()
            status["updates"] = history
        return status
    except UpdateBusy:
        # Never contend for the firmware lock while polling a self-update.
        return {"state": "updating", "updates": read_history()}


def verify_delta(before, after, wanted, dependencies):
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    require(changed == wanted.keys() | dependencies.keys(), "Unexpected package changes. Review the inventory.")
    for name, version in dependencies.items():
        require(name not in before and after[name][:2] == (version, "OPNsense"),
                "Unexpected vendor dependency. Review the inventory.")
    for name, version in wanted.items():
        require(after[name][:2] == (version, REPO), "Unexpected Netdata package source or version.")


def apply_packages(directory, local, wanted, history, window, enrolling=False, verification=None):
    pkg = private_repos(directory / "apply", local, vendor=True)
    check_package_manager(pkg)
    command(*pkg, "update", "-f", "-r", REPO)
    targets = [f"{name}-{version}" for name, version in wanted.items()]
    # pkg 2.8.4 can return 1 for a dry run that found changes.
    plan = command(*pkg, "install", "-Un", *targets, allowed=(0, 1))
    require(not plan.stderr.strip(), "Check package solver diagnostics before updating.")
    dependencies = check_plan(plan.stdout, wanted, enrolling)
    before = packages_snapshot()
    if window and current_window() != window:
        return False
    if not enrolling:
        # A rejected preview must not pin the service state for the next update.
        history["verification"] = verification
        save_history(history)
    # A conflict after fetching can cause pkg to solve again. Never approve a second plan.
    command(*pkg, "install", "-U", *targets, timeout=None, confirmation="y\n")
    verify_delta(before, packages_snapshot(), wanted, dependencies)
    return True


def transaction(action, history, installed, window):
    with tempfile.TemporaryDirectory(prefix="netdata-update-", dir="/var/tmp") as tmp:
        directory = Path(tmp)
        local, wanted = stage(directory, installed, history, action == "check")
        if action == "check":
            return {"state": "available" if wanted else "current", "versions": wanted}
        # A current catalog needs verification, but no exclusive firmware maintenance.
        with maintenance() if wanted else nullcontext():
            require(installed_versions() == installed, "Installation changed during download. Retry later.")
            if window and current_window() != window:
                return {"state": "deferred"}
            before = inspect()
            pending = history.get("verification")
            if pending or not wanted:
                check_integrity()
            if pending:
                # The Agent may already have changed while the plugin is still at its old version.
                if pending["versions"][AGENT] == installed[AGENT]:
                    verify_service(pending, before)
                del history["verification"]
            require(not before["running"] or before["healthy"],
                    "Check the live Agent version and listener before updating.")
            if not wanted:
                return {"state": "current", "versions": installed}
            target = {**installed, **wanted}
            # Persist the pre-update process before handing control to pkg. An interrupted
            # revision-only restart cannot be detected from version strings alone.
            previous = {"config": before["config"], "running": before["running"], "versions": target,
                        "process": before["process"] if AGENT in wanted else None}
            if not apply_packages(directory, local, wanted, history, window, verification=previous):
                return {"state": "deferred"}
            after = inspect()
            require(installed_versions(after) == target, "Unexpected installed versions.")
            check_integrity()
            verify_service(previous, after)
            del history["verification"]
            history["last_update"] = {"at": timestamp(), "versions": wanted}
            return {"state": "updated", "versions": wanted}


def error_message(error):
    return str(error) if isinstance(error, Refused) else "Cannot verify the Agent. Check appliance files and retry."


def run_update(action, window=None):
    with update_lock():
        history = idle_history()
        if window and (current_window() != window or not due(window)):
            return {"state": "waiting"}
        installed = installed_versions()
        require(installed, "Install the pilot Agent before checking for updates.")
        if window:
            record_check(window, int(time.time()) + 900)
        history["operation"] = {"action": action, "started": timestamp(), "state": "running"}
        save_history(history)
        # A plugin upgrade can restart configd. Keep the lock in a detached, one-shot worker.
        worker = False
        exit_status = 1
        try:
            if not window:
                if os.fork():
                    return {"state": "updating", "updates": history}
                worker = True
                os.setsid()
                with open(os.devnull, "rb+") as devnull:
                    for fd in (0, 1, 2):
                        os.dup2(devnull.fileno(), fd)
            result = transaction(action, history, installed, window)
            if window and result["state"] in ("current", "updated"):
                record_check(window)
            finish(history, result["state"])
            if worker:
                syslog.syslog(syslog.LOG_NOTICE, json.dumps(result))
                exit_status = 0
            return result
        except Exception as error:
            finish(history, "failed", error_message(error))
            if worker:
                syslog.syslog(syslog.LOG_ERR, error_message(error))
            raise
        finally:
            if worker:
                os._exit(exit_status)


def scheduled():
    if not os.path.lexists(MARKER):
        return {"state": "inactive"}
    window = current_window()
    if not due(window):
        return {"state": "waiting"}
    return run_update("scheduled", window)


def check_plan(plan, wanted, enrolling=False):
    # Refuse removals, unrelated upgrades and any unfamiliar solver output in this pinned pilot.
    total = re.search(r"^The following ([0-9]+) package\(s\) will be affected ", plan, re.MULTILINE)
    allowed = {"dlib-cpp", "giflib", "jpeg-turbo", "png"}
    if enrolling:
        allowed.update({"abseil", "bash", "jsoncpp", "libuv", "pkgconf", "protobuf"})
    observed, dependencies = set(), {}
    section = None
    for line in plan.splitlines():
        if line.startswith("New packages to be INSTALLED:"):
            section = "dependency"
        elif line.startswith("Installed packages to be UPGRADED:"):
            section = "update"
        elif line.startswith("\t"):
            name, _, change = line.strip().partition(": ")
            if section == "dependency" and enrolling and name == AGENT:
                require(name not in observed and change == f"{wanted[AGENT]} [{REPO}]",
                        "Unexpected installation target.")
                observed.add(name)
            elif section == "dependency":
                version = re.fullmatch(r"([0-9][0-9a-zA-Z.,_+-]*) \[OPNsense\]", change)
                require(name in allowed and version and name not in dependencies,
                        "Unexpected dependency. Review the package plan.")
                dependencies[name] = version[1]
            else:
                require(not enrolling and section == "update" and name in wanted and name not in observed
                        and change.endswith(f" -> {wanted[name]} [{REPO}]"),
                        "Unexpected upgrade. Review the package plan.")
                observed.add(name)
        elif line.endswith(":"):
            section = None
    require(observed == wanted.keys() and total and int(total[1]) == len(observed) + len(dependencies),
            "Unexpected package plan.")
    return dependencies


def main():
    os.environ["PATH"] = "/sbin:/bin:/usr/sbin:/usr/bin:/usr/local/sbin:/usr/local/bin"
    action, *args = sys.argv[1:]
    require(os.getuid() == 0 and os.uname().machine == "amd64", "This pilot requires OPNsense amd64.")
    series = query("opnsense-version", "-a")
    if series != "26.7":
        require(action == "status", "This pilot requires OPNsense 26.7 amd64.")
        print(json.dumps({"state": "blocked", "series": series, "marker": os.path.lexists(MARKER),
                          "startup_file": os.path.lexists(RC),
                          "message": f"OPNsense {series} is unsupported. Return to the verified 26.7 boot "
                                     "environment for recovery. No changes were made."}))
        return
    if action == "refresh":
        refresh()
        return
    if action == "scheduled" and not os.path.lexists(MARKER):
        return
    validate_policy(query(PKG, "-vv"), action in ("install", "update", "scheduled", "remove", "repair"))
    if action == "install":
        print(json.dumps(install(settings(*args))))
        return
    if action == "status":
        print(json.dumps(update_status()))
        return
    if action in ("check", "update"):
        print(json.dumps(run_update(action)))
        return
    if action == "scheduled":
        result = scheduled()
        if result["state"] not in ("waiting", "inactive"):
            syslog.syslog(syslog.LOG_NOTICE, json.dumps(result))
        print(json.dumps(result))
        return
    with update_lock(), maintenance():
        print(json.dumps(execute(action, args)))


if __name__ == "__main__":
    if sys.argv[1:2] and sys.argv[1] in ("check", "update", "scheduled"):
        syslog.openlog("netdata-updater")
    try:
        main()
    except (Refused, OSError, ValueError, TypeError, sqlite3.Error, subprocess.SubprocessError) as error:
        if sys.argv[1] == "refresh":
            sys.exit(1)
        message = error_message(error)
        print(json.dumps({"state": "blocked", "message": message}))
        if sys.argv[1] == "scheduled":
            syslog.syslog(syslog.LOG_ERR, message)
            sys.exit(1)
