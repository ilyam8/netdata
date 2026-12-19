# Private OPNsense package releases

This pipeline targets the CE 26.7 amd64 lab. It creates a separate `netdata-agent` archive
from a [FreeBSD candidate](../freebsd/README.md) and pairs it with `os-netdata-repo`. Build
without signing credentials. Approve both outputs together before giving the private publisher
access to them. Never use a fork build with production trust.

The [operator guide](README.md) covers installation and recovery. The plugin uses its isolated
loopback feed, fingerprint trust and OPNsense dependencies. No FreeBSD repository is installed on
the appliance. The test route is separate from the [FreeBSD publisher](../freebsd/REPOSITORY.md).

The [manual Actions workflow](../freebsd/SIGNING.md#dispatch-and-approve) separates keyless
assembly from signing the externally approved pair. The same operations are shown below for
an operator-managed release.

## 1. Prepare reviewed inputs

Use a clean FreeBSD 15.1 amd64 build environment with Python 3.12+, base tar, make, zstd, OpenSSL
and pkg 2.9.2. Run the commands from the Agent checkout. Use new output directories and prepare these inputs.

- `ARTIFACT` containing the unsigned FreeBSD package, original `candidate.json` and all six evidence
  files. Verify the run and attempt, source, recipe, ABI, channel, locked dependencies, QA and digest
  independently as described in [FreeBSD approval](../freebsd/REPOSITORY.md#approval-and-trust).
  Supply the reviewed SHA-256 of the exact candidate JSON as `CANDIDATE_SHA256`. A self-reported
  checksum does not authenticate a build.
- `FRAMEWORK` containing only `Mk`, `Keywords` and `Templates` from
  [opnsense/plugins](https://github.com/opnsense/plugins/tree/fcf2bd2b1b4b40bcee33c24f4109c658866897ec).
  Preserve file contents and executable bits. Review any framework changes before changing the pin.
- `PUBLIC_KEY` containing the independently provisioned catalog RSA public key in PEM format.
  Use this exact file on the build and publishing hosts. The appliance authenticates its SHA-256.

## 2. Build the components and assemble the pair

```sh
tool=packaging/opnsense
python3.12 -B "$tool/pilot_package.py" agent --input "$ARTIFACT" \
    --candidate-sha256 "$CANDIDATE_SHA256" --output agent < "$ARTIFACT/candidate.json"
python3.12 -B "$tool/pilot_package.py" plugin --framework "$FRAMEWORK" \
    --public-key "$PUBLIC_KEY" --output plugin
python3.12 -B "$tool/pair.py" assemble --agent agent --plugin plugin \
    --public-key "$PUBLIC_KEY" --output release
```

The builder reconstructs the FreeBSD candidate, checks the exact receipt and verifies the native
identity. It rewrites both manifests, marks the new Agent vital, checksums the provider marker
and updates the package-name conditions in both the upgrade trigger and the pre-deinstall script.
Compare the original and derived `/usr/local/sbin/netdata` hashes before approval. The service
and executable retain their existing names. The plugin is built in a private framework copy with
the CE 26.7 profile. Only the catalog public key enters the build. The framework copies file
modes. The builder sets payload directories and executables to `0755` and other files to `0644`
in the private copy, including when the sources came from a group-writable Git archive.
Check the installed manager, trust file and repository sample on the appliance.

From plugin 0.7.12, require `GPLv3+` as the single license in both `+MANIFEST` and
`+COMPACT_MANIFEST`. Pair validation rejects the framework's earlier default metadata.
Keep old packages immutable. Use [local recovery](README.md#release-compatibility-and-recovery)
for devices that cannot consume the approved catalog.

Keep the completed component directories. To advance only the plugin, build a higher supported
plugin version and assemble it with the original Agent directory. Reverse that for an Agent-only
update. A fresh build of the same version can change bytes. Reuse the retained archive or advance
the version. Keep one spelling for equivalent plugin versions such as `0.8` and `0.8.0`.
An enrollment requires the exact plugin version in the signed index.

## 3. Authorize the exact pair

The `assemble` command prints the SHA-256 of `release/pair.json`. Inspect the two packages in
`release/All` and the component records. Check the original CI evidence against the candidate digest,
the derived Agent hash and scripts, the approved plugin source and framework digests, the rendered
disabled repository, the key fingerprint and the intended series and versions. Retain the source
revisions, release inputs and appliance test evidence independently. The offline publisher trusts
this review. It does not retrieve the CI workflow.

Sign the original JSON bytes on a separate approval host. Use a disposable approval key for the lab.

```sh
openssl dgst -sha256 -sign "$APPROVAL_PRIVATE_KEY" -out approval.sig release/pair.json
```

Provide the signer with the reviewed release directory and detached signature. Supply the approved
pair digest in `PAIR_ID` through the change record. Pin the approval PEM public key as
`APPROVAL_KEY` on FreeBSD and `$STATE/approval.pub` on Linux. Provision the same catalog public key
on both hosts independently of each delivery.

## 4. Sign and verify on FreeBSD

Use the trusted checkout and interpreter in simple absolute paths for the pkg signing command.
Keep the separate RSA catalog signing key on the signer with mode 0600 or stricter.

```sh
publisher=packaging/opnsense/pair.py
python3.12 -B "$publisher" sign --input release --output "$EXPORT" --approval approval.sig \
    --pair-id "$PAIR_ID" --public-key "$PUBLIC_KEY" --approval-key "$APPROVAL_KEY" \
    --signing-key "$SIGNING_KEY"
```

The signer checks the approval, both native manifests, package hashes, plugin license, scripts
and embedded trust configuration. It signs the native catalogs in fingerprint mode. Independent
empty pkg databases check `data.pkg` and `packagesite.pkg`. Each must list exactly the two approved
origins and fetch both approved files. The signer then signs a receipt binding the approved pair
record to the catalog files, key, ABI and appliance series. Archive this exact export for retries.

## 5. Stage and activate on Linux

Use the [Linux origin requirements](../freebsd/REPOSITORY.md#approval-and-trust) and a fresh,
private appliance state root. Only the publisher may write state. Follow the
[offline transfer procedure](../freebsd/REPOSITORY.md#stage-and-promote-on-linux). Transfer only
the export. Keep the approved `PAIR_ID` separate from the upload.

```sh
publisher=packaging/opnsense/pair.py
python3 -B "$publisher" stage --root "$STATE" --input "$INBOX" \
    --pair-id "$PAIR_ID" --public-key "$PUBLIC_KEY"
python3 -B "$publisher" status --root "$STATE"
```

Linux verifies the receipt, the independent approval, the fingerprint and the exact inventory and
hashes on a private copy. It rechecks them before activation. A changed component needs a new
version. Unchanged components share immutable package objects across pairs. Repeated staging of
the same export is safe. Old state without signed receipts must be requalified in a fresh root.

`status` describes the live feed. Staging alone leaves this record unchanged.

| Field | How to use it |
|---|---|
| `version` | Active pair ID (SHA-256 of `pair.json`). Use this ID for withdrawal or restoration. It is `null` before first activation and after withdrawal. |
| `generation` | Record this value with the intended action and pass it as `--expect`. Only the initial state uses `empty`. Withdrawal creates a new generation. |
| `stamp` | Metadata timestamp in Unix seconds. Keep an independent record of the highest value ever served. Use it for `--after` when restoring an older backup. |

For promotion, use the approved target `PAIR_ID` and the recorded `APPROVED_GENERATION`.
If the generation is stale, inspect the live feed and obtain a fresh decision. Never retry by
silently substituting current status.

```sh
python3 -B "$publisher" promote --root "$STATE" --pair-id "$PAIR_ID" \
    --public-key "$PUBLIC_KEY" --expect "$APPROVED_GENERATION"
```

Serve only `$STATE/www` through a read-only origin following the publisher's relative links.
The route is `/opnsense/FreeBSD:15:amd64/26.7/latest/`. Expose the test origin on loopback only.
Keep listing disabled and private state and keys inaccessible. One head switch changes the whole
view. Existing clients can fetch historical URLs in `All/`. Only the active pair is indexed.
Use one private state root per independent channel. The trial uses a single ordered test feed.
Never infer a stable/nightly channel migration policy from a successful version comparison.

## 6. Verify and recover

- Independently verify the local bootstrap hash before installing it. Then check disabled global
  repository settings, plugin and Agent ownership, exact versions, vital flag, service process,
  startup settings, listener and live version. Check the response body and installed inventory even
  after a command exits successfully. Exercise plugin-only, Agent-only and combined updates.
- Before recovery, freeze campaigns, drain queued jobs and pause client updates. Use the promotion
  command with `rollback` and a previously active older pair ID to roll the catalog back. Neither
  component may move forward in a rollback. A promotion cannot move either component backward.
  Installed appliances reject older catalogs. Provide a higher-version correction or use the
  [verified local recovery path](README.md#release-compatibility-and-recovery).
- Rollback and restore verify the signed receipt and both package hashes. Linux relies on the
  signer for the native license check. Earlier default-license pairs lack a valid receipt. Promote a corrected pair
  with a higher plugin version or withdraw the feed while preparing recovery.
- Use `withdraw` with the current pair ID and its observed generation to expose an empty view.
  This still works if the private signed pair directory is lost and the live files remain.
  If the publisher cannot read the current generation, disable the route at the origin first.
  Purge caches separately. Already downloaded files cannot be recalled.
- Follow the [state backup and recovery procedure](../freebsd/REPOSITORY.md#rollback-withdrawal-and-restoration).
  Preserve the entire state including hard links, objects, approvals and relative symlinks.
  Restore isolated from traffic, reconcile immutable package history, and use `restore` with the
  restored head, its generation and `--after` set to the highest metadata timestamp ever served.
  Do not re-expose withdrawn packages. Verify cached and fresh clients before routing traffic.
- Do not silently rotate a key in the current root. Plan an independent trusted bootstrap transition
  and offline recovery first. Public HTTPS, production key custody and fleet rollout remain separate.

## Run the checks

The PR workflow runs the appliance tests on Linux. For local checks, use OpenSSL, zstd and Python
with SQLite support (on FreeBSD, `py312-sqlite3` for Python 3.12). Run both suites from the checkout.

```sh
python3.12 -B -m unittest discover -s packaging/opnsense
python3.12 -B -m unittest discover -s packaging/freebsd/tests
```

Verify native signatures and package operations on disposable VMs before each supported release.
