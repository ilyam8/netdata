# Netdata Agent plugin for OPNsense

**Disposable lab appliances only.** This pilot targets OPNsense CE 26.7 on amd64.
It adds **Services → Netdata Agent** and a signed repository on loopback.
Installing the plugin leaves stock Netdata alone. Enrollment requires **Install Agent** or an
explicit API request, including the unattended profile command below.
There is no public repository, production key or official catalog entry.

| Component | Owner | Purpose |
|---|---|---|
| `os-netdata-repo` | Netdata lab | GUI, API, configd actions, scheduled updater, repository template and trust anchor |
| `netdata-agent` | NetdataLab, priority 7 | FreeBSD Agent, rc service, collectors, upgrade trigger and provider marker |
| Dependencies | OPNsense, priority 11 | Libraries from the appliance catalog |
| `os-netdata` and `netdata` | OPNsense | Alternative provider with its own GUI and saved settings |

Use one Agent per appliance. The packages share runtime paths, service name and data. A plugin conflict
declaration can discard the saved stock registration. An explicit package install can replace another
provider even if an upgrade preview looked safe. Keep the two plugin registrations distinct and never
use a forced package replacement to switch providers.

## Operate the plugin

Grant **Services: Netdata Agent (install, configure and remove packages)** only to administrators
trusted with package management. The same ACL covers the GUI and API. All changes go through fixed
configd actions. Coordinate direct shell work separately. Changes use the ordinary firmware
launcher lock. Shell commands and firmware operations that bypass that lock can still interfere.

1. Back up the appliance and take a cold copy of Agent configuration, cache and data before switching.
   If stock is present, the page refuses changes. Remove the stock plugin, package and registration
   separately through Firmware. Check for an existing service, installation and startup file.
   Archive the previous provider's settings and data before a clean installation. The plugin will
   refuse an unrecognized `/etc/rc.conf.d/netdata`. It never migrates a database or removes stock.
2. Select a free port from 1024 through 65535. **Install Agent** installs and starts the Agent on
   `127.0.0.1`. The startup checkbox controls the next boot. **Stop**, **Start** and **Restart**
   act immediately. **Apply settings** restarts a running Agent when the port changes and leaves a
   stopped Agent stopped. The page shows the applied startup configuration and checks the process,
   CLI and listener. Use **Refresh** after an external change or interrupted request.
3. **Repair installation** verifies an existing pilot and restores the vital flag, startup settings
   and repository. Check the service afterward. A failed operation can leave packages installed.
   Inspect firmware logs, ownership and the actual service state before retrying.
4. Back up the system before **Remove Agent**. Confirm to stop the service, pause scheduled updates,
   release package protection, remove the pilot and retire its managed startup file. Local data and
   plugin settings remain. An unchanged sample configuration can disappear when pkg removes the
   package. Remove `os-netdata-repo` through Firmware **last**. Removing it first can strand the
   Agent without its update source. Returning to stock can overwrite settings with its saved values.
   Check the listener and service after every switch.

OPNsense stores the startup preference and port in its own model. The plugin renders a root-owned
rc file with a loopback argument. It does not edit `netdata.conf`, claim the node, expose the
dashboard externally or schedule firmware jobs. Initial installation uses a temporary repository
configuration with the normal pkg database and cache. The vital flag guards against ordinary removal.
Administrators can override that protection.

## Unattended enrollment and recovery

The [pilot client](provision.py) runs on the appliance. It connects to the local OPNsense API
on HTTPS port 443, verifies the web GUI certificate against the appliance hostname and uses
the existing plugin permission. This assumes a local HTTPS listener and a matching certificate.
The client needs no browser, login password, firmware privilege or third-party Python modules.

### Prepare a clean appliance

1. Inspect the installed packages, firmware registration, service, rc file and existing Agent
   data. Stop for operator review if another provider or unknown files are present. Back up
   any existing data. The pilot never authorizes switching providers automatically. Check
   `sysrc -n local_startup` and `/etc/rc.d` for competing Netdata scripts, including stale links.
   The manager requires the standard local rc directory. It verifies the installed script's
   ownership, permissions and package checksum before service operations.
2. Stage the reviewed `os-netdata-repo` package and client in a root-controlled directory.
   Compare the package SHA-256 with a digest obtained independently. Verify the name, version
   and origin with `pkg query -F "$archive" '%n %v %o'`. The initial plugin carries the trust
   anchor. Never download an archive and its only proof of trust from the same untrusted feed.
3. Add the verified plugin only when absent. On retry, confirm its version, origin and integrity
   before resuming. Never force a reinstall or downgrade. Check registration separately with
   `pluginctl -g system.firmware.plugins`. A successful local package add can leave registration
   incomplete. For a missing registration run the registration and firmware reload steps.
   The tested administrative commands, in order, were

   ```sh
   /usr/local/bin/flock -n -o /tmp/pkg_upgrade.progress pkg add "$archive"
   pkg check -qns os-netdata-repo
   /usr/local/bin/flock -n -o /tmp/pkg_upgrade.progress /usr/local/opnsense/scripts/firmware/register.php install os-netdata-repo
   configctl firmware reload
   configctl netdataagent status
   ```

   Stop on errors or unexpected state. Verify the NetdataLab repository is disabled in
   system pkg and the catalog is signed by the expected key. The lab URL points to loopback,
   so the test origin and signed catalog must be present on each test appliance.
4. Provision a separate automation account with only **Services: Netdata Agent (install,
   configure and remove packages)**. Supply its OPNsense API download as a private file
   containing `key=` and `secret=` lines, mode 0600. Keep credentials outside the profile,
   command line and logs. See the [OPNsense API reference](https://docs.opnsense.org/development/api.html).
   Account creation and initial package trust belong to the provisioning system.

### Apply and verify a profile

Use string values for all six fields. The schedule uses the target appliance's local time.

```json
{
  "service": {"enabled": "1", "port": "19995"},
  "schedule": {"automatic": "1", "windowstart": "23:00", "windowend": "01:40", "randomize": "0"}
}
```

Run `python3 -I provision.py --access "$access_file" --profile profile.json`. This is an
explicit request to install a missing Agent. The example uses a fixed start for testing.
Use distinct host IDs and enable randomization if appliances should spread their checks.

| Observed state | Client behavior |
|---|---|
| Available | Save the schedule first if needed. Install and start the Agent. |
| Repair | Use the plugin's repair operation and verify the applied and saved values. |
| Installed with differing service settings | Apply the requested port and boot preference. |
| Already matches | Read status and verify again without issuing a POST. |
| Blocked, busy or unexpected | Exit unsuccessfully. Inspect the appliance before retrying. |

The boot flag controls the next boot. On an existing installation a stopped Agent stays stopped.
Add `--start` when the desired outcome requires a running Agent, including recovery after a
package was installed without the service being started. A running but unhealthy Agent fails
verification. Inspect it before using the service controls.

The client writes the result to stdout and operation names to stderr. After a lost response,
start a fresh run from status. Do not replay a failed POST blindly. A failed operation can
leave an earlier change in place. Serialize provisioning operations per appliance and keep
them outside firmware and Agent maintenance. Check the returned version and running state.

### Restore on a replacement

On the source, run `python3 -I provision.py --access "$access_file" --export`. Save stdout as a
new profile only on success. Export compares the managed rc file with the saved service
settings and refuses a mismatch. Reconcile any differences before making the backup.
Check the running Agent's health and listener separately. Transfer the profile through a
trusted channel and repeat the preparation and profile steps using the replacement's own
credentials.

The profile covers the two OPNsense plugin models only. It excludes API keys, package files,
catalog trust, firewall configuration, host and Agent identity, Cloud enrollment, chart history
and updater records. A clean replacement creates a new Agent identity. Confirm the settings
against the source profile, verify the expected loopback listener and CLI, and test a reboot.
A full OPNsense backup or migration of an existing Agent database requires separate planning.

## Check and update on demand

Go to **Services → Netdata Agent → Updates** after installing the pilot Agent. **Refresh**
reads local state. The two version columns compare the installed Agent and plugin with the
last authenticated catalog. A dash means that the catalog offered no newer version. After a
failure, compare the timestamps before relying on cached results.

- **Check now** fetches the signed catalog and compares versions. It does not fetch package
  archives or modify the installed packages.
- **Update now** asks for confirmation, fetches the catalog again and applies all eligible
  upgrades immediately. A newer catalog can offer different versions from the last check.
  This can restart a running Agent. A stopped Agent stays stopped.
- Both actions work outside the automatic window and with automatic updates disabled. They
  leave the automatic schedule and its retry record alone. Avoid firmware maintenance.
- The page follows the background operation. If configd restarts, refresh after it returns.
  An interrupted operation needs a version and service check before retrying. An interruption
  during installation may have changed packages.
- **Next automatic check** estimates the first eligible cron minute using the appliance clock,
  randomization, retry delay and completed windows. A busy appliance or a missed cron tick can
  delay it. Times include the UTC offset.

### API for operators

Use the same administrator permission as **Install Agent**. Send these POST requests to
`/api/netdataagent/general/manage`. Pass values as strings.

| Request fields | Effect |
|---|---|
| `action=check` | Start a catalog check |
| `action=update` and `confirm=1` | Start an immediate check and installation |

An accepted request returns `state=updating`. Poll `/api/netdataagent/general/status` every
few seconds until it leaves that state. Allow time for configd to return during self-update.
A rejected operation can return an HTTP 200 response with a message. Check the JSON response.
Avoid issuing the same command twice when a connection drops.

| Status field under `updates` | Meaning |
|---|---|
| `operation` | Latest action, start, outcome and finish time when known |
| `installed`, `available` | Current versions and newer versions from the last successful check |
| `last_check` | Time and versions from the last authenticated catalog, even if a subsequent installation failed |
| `last_update` | Time and changed versions from the last verified upgrade |
| `last_failure` | Most recent failed or interrupted attempt and reason, retained after recovery |
| `next_check` | Estimated eligible minute with UTC offset, or null when disabled |

Before the first check, history and available versions are absent. After a successful check,
`available` is a map keyed by package name, empty (`{}`) if no upgrades are offered.
During a job only cached history is returned. Outcomes include `current`, `available`,
`updated`, `deferred`, `failed` and `interrupted`. Only one worker can run at a time.
The local summary retains only the
latest result of each kind. Removing the pilot Agent clears it together with the automatic check record.

## Scheduled updates

Firmware refreshes all enabled repositories before patching. An offline feed blocked a real
26.7.11p2 → p3 patch in the original pilot. Keep the system NetdataLab configuration **disabled**.
The firmware callback restores the disabled sample on reload, including after boot. A disabled
repository can still be named explicitly by an administrator. The GUI indicates configuration,
not reachability.

### Choose the schedule

Use **Services → Netdata Agent → Automatic updates** and **Save update schedule**. Use **Apply settings**
separately for startup and port changes. A stopped Agent remains eligible for updates. Disabling
updates does not change startup, stop the Agent or prevent an explicit installation.

- New lab schedules default to automatic updates from 02:00 to 04:00 in appliance time, with
  randomization enabled. Check the zone shown beside the times. Choose a window away from
  firmware maintenance. Both the installed Agent and its plugin follow this schedule.
- The start minute is included and the end minute is excluded. For example, 23:00–02:00 ends
  the following morning. Equal times are invalid. A transaction already started can finish later.
- With randomization on, the appliance selects a minute in the window from its host ID, the date
  the window starts and the settings. This stays consistent across restarts. Cloned appliances need
  distinct host IDs to spread their checks. Without randomization the check is due from the start.
- A late boot can catch up while the window is still open. A missed window waits for the next one.
  The scheduler uses local wall time, so clock changes can shorten or extend a window. An already
  completed window stays complete across a repeated hour.
- The per-minute cron entry in `/usr/local/etc/cron.d/netdata_agent` evaluates eligibility locally.
  A successful check, even with no update, finishes that window. Changing the times or randomization
  creates a new window key and can make another check due. Turning updates off and on with the
  same settings retains the previous result. Removing the Agent clears the local check record.
- A busy lock before staging leaves the job eligible for the next minute. Once an attempt starts,
  the next retry is allowed 15 minutes after its start, within the same window. If the schedule
  changes or the window ends before installation, the staged update is deferred. Check the system
  log for `netdata-updater` and verify versions with `pkg query '%n %v %R' os-netdata-repo netdata-agent`.

The API uses POST `/api/netdataagent/general/manage` with `action=schedule`. Supply all four
settings as strings. Use `automatic` and `randomize` with `0` or `1`, plus `windowstart` and
`windowend` in 24-hour `HH:MM` format. Read `schedule` and `timezone` from the status response.
Saving a schedule before installation does not enroll the appliance.

### How the updater works

1. Read local ownership and settings. Status polling, catalog checks and staging the signed
   Netdata archives do not take the firmware launcher's exclusive lock. The system-wide
   repository stays disabled. A separate updater lock serializes plugin operations.
2. Stage packages in a private directory under `/var/tmp`. Allow space for both archives,
   the package cache and vendor dependencies. Check the exact archive path, size and digest
   against the authenticated private index before opening a local package. This relies on
   the SQLite layout and checksum command tested with pkg 2.8.4_2,1. File repositories
   can treat archives as already cached.
3. For installation, acquire the nonblocking firmware lock and recheck ownership. Use
   `pkg -R` with the local signed catalog and the existing OPNsense repository. Require
   installed pkg to match the vendor catalog, to be at least 2.8.4_2 and to have
   no changes in a separate vendor package manager preview. Refresh and
   patch through OPNsense first. Keep triggers and scripts enabled, automatic rc handling,
   automatic removal and automatic confirmation disabled. Remove conflicting pkg aliases.
4. Check the preview for both enrollment and upgrades. Accept only the requested Netdata
   targets and new OPNsense dependencies from the tested set. Both paths allow
   `dlib-cpp`, `giflib`, `jpeg-turbo` and `png`. Only enrollment also permits `abseil`,
   `bash`, `jsoncpp`, `libuv`, `pkgconf` and `protobuf`. If another dependency or a vendor
   upgrade is needed, stop and review the appliance with its operator. Send one confirmation
   so a second solver pass cannot silently approve a different plan. Compare the installed
   package inventory against the permitted changes. This cannot undo a transaction already
   committed. Keep direct shell changes outside these operations.
5. Check package diagnostics, installed and live versions, CLI, loopback listener,
   configuration and service state. A running Agent replacement must have a new process
   even when only the package revision changed. A stopped service stays stopped.
   A plugin-only change does not require restarting the Agent. If a replacement did not
   converge, inspect the service and logs. Restore the expected state, use **Restart**
   for a stale running daemon and retry **Update now**. An already-current target still
   needs to pass verification. Starting with the 0.7.12 worker, a rejected preview leaves
   no new recovery record. Correct the cause and retry with the current settings. An older
   worker can leave a record even after a refused preview. Local bootstrap preserves that
   record. As with a partial installation, check both installed versions and restore the
   recorded service state before retrying.

A local application can still overlap a firmware job, especially when vendor dependencies
need fetching. Keep maintenance windows separate. A busy firmware launcher can return
success without patching. Check its log and the resulting OPNsense version and retry a
skipped patch through OPNsense. The plugin never launches or reschedules firmware itself.

### Release compatibility and recovery

The 0.7.12 bridge recognizes signed catalogs with exactly one `os-netdata-repo` from the
0.7 or 0.8 line and one `netdata-agent` from the 2.13 line. Stable and nightly package
versions may include a numeric pkg revision. Keep both packages in every catalog, even
for a plugin-only update. Approve both artifacts together. A catalog behind either
installed version is refused. An initial enrollment requires the installed bootstrap
to match the plugin in the catalog. No automatic plugin upgrade runs without an Agent.

- **Existing 0.7.6 appliance** — Prefer the verified local bootstrap procedure below.
  A remote bridge requires the original revision 1 Agent (nightly 654 or stable 2.13.1),
  compatible historical tooling, trusted keys and an approved historical pair. The current
  publisher requires the new removal guard and plugin license metadata. Keep its checks
  intact. The old manager executes the transition. Verify both versions, Agent health and
  the new manager with a fresh status request before advancing the catalog.
- **Missed bridge or no Agent** — Use an independently verified newer local bootstrap.
  Check the package digest and trust anchor, registration, compatible series and absence
  of another provider. With the verified absolute path in `$archive`, use the commands
  below one at a time. Stop if anything other than that plugin would change. A local
  package preview can say "installed" even for an upgrade. Check the installed version
  and require clean integrity diagnostics. Verify that the lab repository stayed disabled.
  Resume enrollment with a matching catalog or run **Update now** for an existing Agent.
  Do not force a downgrade.

  ```sh
  /usr/local/bin/flock -n -o /tmp/pkg_upgrade.progress pkg install -Un "$archive"
  /usr/local/bin/flock -n -o /tmp/pkg_upgrade.progress pkg install -U "$archive"
  pkg query '%n %v %R %o' os-netdata-repo
  pkg check -qns os-netdata-repo
  configctl firmware reload
  configctl netdataagent status
  ```
- **Interrupted deletion** — A leftover managed startup file or updater records with
  the Agent already absent produce the `cleanup` state. Use **Remove Agent** again
  to finish cleanup. The manager refuses unknown startup files, another provider or
  a remaining process. Back up surviving data before recovery.
- **Offline or rolled-back catalog** — Review the last failure and last successful
  check independently. Restore a compatible signed pair at or above the installed
  versions and retry. A catalog rollback does not roll back an installed package.

### Firmware upgrades

We tested the automatic firmware job from OPNsense CE 26.7 to 26.7.11p3 on amd64 with the
lab origin offline. The system upgraded its packages, kernel and base, then rebooted. Both
pilot packages retained their versions. The Agent started on its configured port and served
historical and new samples. The plugin's own schedule controls subsequent Netdata upgrades.
After we restored the origin and set a new maintenance window, cron upgraded both packages
at the predicted minute. Allow for a brief gap in collection when the Agent restarts.

Before a firmware update, save a verified settings profile and a recoverable appliance backup.
After reboot, check the installed firmware and package versions, plugin registration, disabled
repository, listener, Agent identity and next check time. Verify the running Agent with
`netdatacli ping` and `netdatacli version`. A firmware preview can change after pkg fetches
the archives and resolves conflicts. Check the completed transaction too.

**Stay on the 26.7 series for this pilot.** Before changing series, arrange a compatible
plugin or remove the pilot while its controls still work. Keep a known-good 26.7 boot
environment and a recoverable configuration and data backup. On another series,
`configctl netdataagent status` reports a blocked state with the detected series and
the presence of the provider marker and startup file. All changes, including repair,
removal and repository refresh, remain blocked. If already upgraded, use the appliance
console to return to the verified supported environment, check provider ownership,
identity and service state, then remove or upgrade the pilot there before trying again.
The Agent's boot setting is independent of the version guard.

## Build and publish the lab pair

Use the [paired release guide](RELEASE.md) to turn one reviewed FreeBSD CI candidate into
`netdata-agent`, build the repository plugin with the pinned OPNsense framework and sign a
separate two-package repository on FreeBSD. Stage the signed export on Linux with the trusted
public keys. The plugin pins the SHA-256 fingerprint of the catalog signer’s PEM public key.
Keep the NetdataLab repository disabled in the global pkg configuration.

The plugin and Agent can advance independently. Reuse the exact unchanged component when
forming another pair. Never overwrite an existing version with different bytes. The appliance
refuses a downgrade of either component. Keep the [bridge procedure](#release-compatibility-and-recovery)
for older managers.

## Verify the delivery path

Run `python3.12 -B -m unittest discover -s packaging/opnsense` from the source root. These tests cover
archive contents, startup readiness and lifecycle decisions. Exercise the installed package on a
disposable boot environment to check actual appliance behavior.

1. Serve only the bootstrap and one Agent version per signed catalog. Use
   [pkg repo](https://man.freebsd.org/cgi/man.cgi?query=pkg-repo&sektion=8) in `signing_command:`
   mode for fingerprint verification. The local URL is
   `http://127.0.0.1:18796/opnsense/FreeBSD:15:amd64/26.7/latest`.
   Inspect the generated template and independently verify the public key fingerprint.
2. Install the trusted local plugin with `pkg add` followed by
   `/usr/local/opnsense/scripts/firmware/register.php install os-netdata-repo` and
   `configctl firmware reload`. Confirm that `NetdataLab.conf` matches its disabled sample.
   With stock running, check both registrations, the original PID and configuration hashes
   before and after refused requests. Verify the menu and the blocked state in a browser.
3. On the clean test root, check offline installation failure and retry with the origin online.
   Verify the package owner, origin, vital flag, dependencies, listener and health independently.

   ```sh
   pkg query '%n %v %R %o %V' netdata-agent
   pkg which /usr/local/sbin/netdata
   pkg check -qnds netdata-agent os-netdata-repo
   configctl netdataagent status
   netdatacli version
   sockstat -46l -P tcp | grep netdata
   ```

4. Exercise occupied and invalid ports, stopped and running port changes, boot preference,
   service buttons and repair. The API uses `/api/netdataagent/general/status` and POST
   `/api/netdataagent/general/manage`. Pass `action` as one of `install`, `repair`, `apply`,
   `start`, `stop`, `restart`, `remove`. Settings use the strings `enabled` (0 or 1) and `port`.
   Check the JSON state and any error message. HTTP 200 alone does not establish success.
5. Promote a signed catalog with a newer 0.7-series plugin and the same Agent. Check that the
   scheduled job upgrades just the plugin. Verify that a disabled or closed window makes no
   requests. Set a short test window through the UI. Confirm the selected minute in the origin
   log, unchanged Agent PID and no second check on reboot within the same window.
6. With the origin offline, confirm that `pkg update -f` skips NetdataLab. Review the vendor plan
   with `pkg upgrade -nU`. The [automatic firmware job](https://docs.opnsense.org/manual/settingsmenu.html)
   is system-wide and may reboot. Verify the installed versions and disabled repository after
   the update and reboot. Test a busy firmware lock, an untrusted key, a missing payload and
   a same-size archive with the wrong digest under a valid signed catalog.
7. Restore the origin with a newer plugin and the stable Agent. Check automatic catch-up, trigger,
   service, API version, configuration, identity and the next no-op check. For a direct check,
   run `/usr/local/bin/python3 -I /usr/local/opnsense/scripts/netdataagent/manage.py scheduled`
   as root. This command honors the saved schedule and can install both updates. It uses the
   same path as cron. For another test, explicitly choose a new window.
8. Verify manual operations with the automatic schedule disabled. Compare origin requests and
   installed versions before and after each action. Check that viewing status makes no requests,
   a failed check preserves the previous result, and an unconfirmed update cannot install.
   Exercise a concurrent request, a self-update and a reboot. Compare the next due minute with cron.
9. Verify the removal confirmation, cancellation, retained data and inactive job. Remove the
   plugin and check for leftover registration, hook, fingerprint, cron and repository files.
   Stop the loopback origin, destroy the temporary signing key and return to the original root.

The lab uses disposable trust. Production requires a channel policy, an approved bootstrap and
hosting model, coordinated provider switching and a verified transition for offline clients.
