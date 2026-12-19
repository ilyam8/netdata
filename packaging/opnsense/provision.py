#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise unattended enrollment through the local OPNsense 26.7 lab plugin API."""

import argparse
import base64
import http.client
import json
from pathlib import Path
import re
import socket
import ssl
import stat
import sys

CERTIFICATE = "/usr/local/etc/lighttpd_webgui/cert.pem"
SERVICE = {"enabled", "port"}
SCHEDULE = {"automatic", "windowstart", "windowend", "randomize"}


class Refused(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def validate(profile):
    require(isinstance(profile, dict) and profile.keys() == {"service", "schedule"},
            "Supply just the service and schedule sections.")
    service, schedule = profile["service"], profile["schedule"]
    require(isinstance(service, dict) and service.keys() == SERVICE
            and isinstance(schedule, dict) and schedule.keys() == SCHEDULE
            and all(isinstance(value, str) for value in (*service.values(), *schedule.values())),
            "Supply all six settings as strings.")
    require(service["enabled"] in ("0", "1") and schedule["automatic"] in ("0", "1")
            and schedule["randomize"] in ("0", "1"), "Use 0 or 1 for switches.")
    port = service["port"]
    require(re.fullmatch("[1-9][0-9]{3,4}", port) and 1024 <= int(port) <= 65535,
            "Choose a port from 1024 to 65535.")
    start, end = schedule["windowstart"], schedule["windowend"]
    require(start != end and all(re.fullmatch("(?:[01][0-9]|2[0-3]):[0-5][0-9]", t) for t in (start, end)),
            "Choose two different 24-hour times.")
    return profile


def credentials(path):
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o077, "Use a private API key file.")
    fields = dict(line.split("=", 1) for line in path.read_text().splitlines() if line)
    require(fields.keys() == {"key", "secret"} and all(fields.values()), "Check the API key file.")
    pair = fields["key"] + ":" + fields["secret"]
    return "Basic " + base64.b64encode(pair.encode()).decode()


class Appliance:
    def __init__(self, path):
        self.auth = credentials(path)
        self.tls = ssl.create_default_context(cafile=CERTIFICATE)

    def __call__(self, action="status", **settings):
        host = socket.gethostname()
        read = action == "status"
        endpoint = "/api/netdataagent/general/" + ("status" if read else "manage")
        body = None if read else json.dumps({"action": action, **settings})
        headers = {"Authorization": self.auth, "Accept": "application/json"}
        if not read:
            headers["Content-Type"] = "application/json"
        print(("GET " if read else "POST ") + endpoint + " " + action, file=sys.stderr)
        # Connect only to loopback. Verify the GUI certificate against the appliance hostname.
        with socket.create_connection(("127.0.0.1", 443), timeout=120) as raw:
            with self.tls.wrap_socket(raw, server_hostname=host) as stream:
                client = http.client.HTTPConnection(host, 443)
                client.auto_open = False
                client.sock = stream
                client.request("GET" if read else "POST", endpoint, body, headers)
                with client.getresponse() as response:
                    require(response.status == 200, f"{action} returned HTTP {response.status}.")
                    data = json.load(response)
        require(isinstance(data, dict) and not data.get("message")
                and data.get("state") in ("available", "repair", "installed"),
                f"{action} refused or busy. Check the plugin status before retrying.")
        return data


def export(api):
    status = api()
    require(status["state"] == "installed" and status.get("config") == status.get("saved"),
            "Reconcile the installed and saved settings before exporting.")
    return validate({"service": status["saved"], "schedule": status["schedule"]})


def provision(api, profile, start=False):
    validate(profile)
    status = api()
    service, schedule = profile["service"], profile["schedule"]
    # Set the maintenance policy before enrollment can make the updater eligible.
    if status["schedule"] != schedule:
        status = api("schedule", **schedule)
        require(status.get("schedule") == schedule, "Schedule did not persist.")

    previous = status["state"]
    if previous == "available":
        status = api("install", **service)
    elif previous == "repair":
        status = api("repair", **service)
    elif previous == "installed" and (status["config"] != service or status["saved"] != service):
        status = api("apply", **service)
    require(status["state"] == "installed" and status.get("config") == service
            and status.get("saved") == service, "Service settings did not converge.")
    if start and not status["running"]:
        api("start")

    # Always re-read. A lost POST response is ambiguous. A new run starts from observed state.
    result = api()
    require(result["state"] == "installed" and result.get("config") == service
            and result.get("saved") == service and result.get("schedule") == schedule
            and result.get("vital") and result.get("feed"), "Verify the installation before retrying.")
    require(not result["running"] or result["healthy"], "Running Agent is unhealthy.")
    require(result["running"] or not (start or previous == "available"), "Agent did not start.")
    return {"state": "installed", "version": result["version"], "running": result["running"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--access", type=Path, required=True, help="Private OPNsense key/secret file")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--export", action="store_true", help="Write the six settings to stdout")
    modes.add_argument("--profile", type=Path, help="Explicitly enroll or reconcile this JSON profile")
    parser.add_argument("--start", action="store_true", help="Also start a stopped Agent")
    args = parser.parse_args()
    if args.export and args.start:
        parser.error("--start requires --profile")
    api = Appliance(args.access)
    if args.export:
        result = export(api)
    else:
        result = provision(api, json.loads(args.profile.read_text()), args.start)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except Refused as error:
        sys.exit(str(error))
    except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
        sys.exit("Cannot confirm appliance state. Check local files, TLS and plugin status before retrying.")
