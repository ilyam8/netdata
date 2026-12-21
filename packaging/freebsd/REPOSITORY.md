# Operating the FreeBSD package publisher

Use [publish.py](publish.py) to sign in a temporary FreeBSD guest and deploy on a Linux origin.
Each FreeBSD 15 amd64 catalog serves one approved Netdata package. Stable and nightly have
independent heads. Building a candidate grants no signing or deployment access.

The [manual Actions workflow](SIGNING.md) automates native signing and private readback.
The commands below also work with an operator-run signer and the same Linux import format.

## Approval and trust

Use Python 3.12+, OpenSSL and the same reviewed checkout on both systems. The signer also needs
FreeBSD 15.1 amd64, base tar and pkg-static 2.9.2. Linux needs only the public keys. Provision its
private state directory on one filesystem with advisory locks, hard links, relative symlinks and
atomic rename. Only the publisher may write state. Keep private keys on their respective systems
with mode 0600 or stricter. Pin both public keys separately from the transfer.

| Role | Responsibility |
|---|---|
| Builder | Produce the [candidate](README.md#build-and-verification), QA and input records. An Actions artifact alone grants no permission to sign. |
| Release approver | Verify the source, recipe, candidate and QA independently. Sign the exact bytes of `candidate.json` with a separate approval key. |
| Catalog signer | Pin the approver's PEM public key as `$APPROVAL_KEY`. Use a separate RSA key for the catalogs and the export receipt. |
| Release operator | Install the same approval key at `$STATE/approval.pub` on Linux. Approve an action against one observed generation and verify the result through the client URL. |

Before the 14-day Actions expiry, retain the exact package and evidence, source archive, recipe revision,
corresponding sources, dependency inputs, workflow and artifact IDs and approvals in protected storage.
Capture the package job's repository, run and attempt. For automatic builds also verify the identified
Build attempt and distribution artifact against GitHub and the signed release manifest. An explicit rebuild
has a null Build reference. Recheck the latest run attempts and artifact IDs immediately before approval,
including after partial reruns. If an input was superseded, repeat selection and review. Inspect the
retained QA receipt, sampled guest progress in the job log, architecture, expected dependency set,
privileged helpers and dashboard redistribution terms. Full guest logs are not exported. Never approve
a record solely because it matches its own files. The private publisher authenticates the approver's
decision. It does not authenticate GitHub itself.

After those checks, the approver signs on a separate system with the approved private key.

```sh
openssl dgst -sha256 -sign "$APPROVAL_PRIVATE_KEY" -out "$APPROVAL" "$ARTIFACT/candidate.json"
```

The signer receives the detached signature, the reviewed package digest, channel and exact package version
including revision. The publisher reconstructs the candidate against the copied package, QA, dependency
inventory, distinfo, source record and manifest files. It verifies approval before signing and again before
activation. It keeps evidence and approval under private `signed/` state. The client's trust anchor is the
catalog public key. Neither the approval signature nor the source OpenPGP signature replaces it.

## Sign on FreeBSD

Use a fresh output directory name on private storage and an independently pinned catalog public key.
Only run trusted release code in the signing guest. Never expose signing credentials to PR jobs.

```sh
publisher=packaging/freebsd/publish.py
python3 "$publisher" sign --output "$EXPORT" --channel "$CHANNEL" \
    --version "$VERSION" --sha256 "$APPROVED_SHA256" --public-key "$PUBLIC_KEY" \
    --package "$ARTIFACT/netdata-$VERSION.pkg" --approval "$APPROVAL" \
    --approval-key "$APPROVAL_KEY" --signing-key "$SIGNING_KEY"
```

The signer checks package identity and key agreement. It verifies both native catalog formats
separately with fresh databases, exact inventories and matching fetches. Only then does it sign
`receipt.json` with the catalog key. The receipt binds the approved record, channel, ABI, catalog
public key and all four metadata files. Archive the resulting directory with its approval evidence.
Retry a transfer with that exact export. A new signing run can produce different catalog bytes.

## Stage and promote on Linux

Transfer only the export to a **private** inbox outside the web root and deployment state. Use an
authenticated transfer and a new directory per delivery. Finish the upload and take exclusive
ownership of a read-only snapshot before staging. Never unpack an untrusted archive as the publisher.
Supply the channel, version, package digest and trusted public keys independently of the upload.
The numeric version fields and package revision are limited to six digits each.

```sh
publisher=packaging/freebsd/publish.py
python3 "$publisher" stage --root "$STATE" --channel "$CHANNEL" \
    --version "$VERSION" --sha256 "$APPROVED_SHA256" --public-key "$PUBLIC_KEY" \
    --input "$INBOX"

python3 "$publisher" status --root "$STATE" --channel "$CHANNEL"
```

`status` describes the live channel. Staging leaves that channel unchanged. Review the current version
and digest when present. Record the observed generation with the approved operation **before** queuing
it. Use `empty` only for a never-published channel. Checking the version alone would allow an old job
to run after a rollback.

```sh
python3 "$publisher" promote --root "$STATE" --channel "$CHANNEL" \
    --version "$VERSION" --sha256 "$APPROVED_SHA256" --public-key "$PUBLIC_KEY" \
    --expect "$APPROVED_GENERATION"
```

- Linux copies only the expected files to a private temporary directory. It verifies the receipt
  signature, recomputes catalog hashes and checks the approval, evidence and package bytes before
  staging and again before activation. It relies on the native signer's readback. A retry of the
  same release returns `already staged`. Changed records or catalogs under that version fail.
  Requalify changed builds with a higher revision.
- After the first promotion, staging and activation require the exact public PEM bytes pinned by
  that channel, even after withdrawal. A pin mismatch leaves the version available for a corrected
  export. For intentional key rotation, use a new state root.
- A writer lock covers all state changes. Each generation prepares its own metadata and hard links to
  the new and historical packages. One symlink rename exposes the complete view. An interruption can
  leave unreachable private state. No new package becomes available via the old view.
- On interruption, inspect status. If the expected generation is unchanged, retry the same operation.
  If the head changed, verify it and obtain a fresh decision before another change. Never automate a
  new expectation on a failed job. Preserve the full state tree including links. Each generation adds
  directory entries for the available packages. Monitor filesystem capacity and link counts.
- Start with a new state root. Older pilot state lacks authenticated export receipts.
  Requalify those releases and re-stage into the new root before any cutover.

## Serve and verify

Expose only `$STATE/www` with a read-only HTTP server that follows the publisher's links into
`$STATE/releases`. Keep directory listing off. Do not serve the state root, private staging area or
keys. For a disposable lab, bind to loopback only. Public service requires HTTPS.
The server must preserve paths and modification times and revalidate catalog metadata. Package URLs
can be cached as immutable objects. Copying these symbolic links directly to object storage will not
implement this activation protocol.

Configure **one** FreeBSD channel alongside the normal FreeBSD dependency repositories. The URL below
is a placeholder. Replace the host, path and channel as appropriate. Do not add a repository to OPNsense.

```ucl
Netdata: {
    url: "https://packages.example.invalid/stable/${ABI}",
    enabled: yes,
    priority: 100,
    signature_type: "pubkey",
    pubkey: "/usr/local/etc/pkg/keys/netdata.pub"
}
```

On a fresh independent client, run `pkg update` to populate **all enabled catalogs**, including
FreeBSD's dependency catalogs. A preview with `-U` skips that refresh and can fail if a catalog is
missing. For subsequent channel checks use `pkg update -r Netdata`. Check for signature errors even
when the command exits successfully. In the FreeBSD 15.1 lab pkg 2.9.2 reported signature errors with
status zero on a wrong-key refresh. Stop on diagnostics and repeat with a fresh database and cache
before trusting a result. An old cached version can still be visible. Confirm that
`pkg rquery -U -r Netdata -a '%n %v %q %o'` returns only the expected name, version, ABI and origin.
Fetch with
`pkg fetch -Uy -r Netdata -o "$EMPTY_DIRECTORY" netdata` and compare the file in `All/` with the
approved SHA-256. Check the planned publisher, versions and dependency changes with
`pkg install -Un netdata` or `pkg upgrade -Un netdata`. An existing distribution package may require
an explicit migration. Verify the installed package and [live service](README.md#service-behavior-during-direct-package-upgrades)
after the actual operation. A successful pkg command alone cannot establish any of these results.

## Rollback, withdrawal and restoration

Freeze new promotions and drain workers first. Verify both a cached client and a fresh client after
each change. Record the highest served metadata modification time (the status `stamp`) outside the origin.

```sh
python3 "$publisher" rollback --root "$STATE" --channel "$CHANNEL" \
    --version "$PREVIOUS_VERSION" --sha256 "$PREVIOUS_SHA256" --public-key "$PUBLIC_KEY" \
    --expect "$APPROVED_GENERATION"
```

Rollback selects a previously live older release and increases metadata times. It retains old payload
URLs for cached catalogs. It cannot recall downloaded bytes or downgrade installed clients. Prefer an
approved higher revision for forward repair. For a required downgrade, validate data compatibility,
back up first and preview the exact version and dependency changes. Stop a running Agent before a
downgrade to a package without a trigger and verify the restored state.

If the first release must be pulled, or downloads must stop, withdraw the current version.

```sh
python3 "$publisher" withdraw --root "$STATE" --channel "$CHANNEL" \
    --version "$VERSION" --sha256 "$APPROVED_SHA256" --public-key "$PUBLIC_KEY" \
    --expect "$APPROVED_GENERATION"
```

The new generation serves no metadata or payloads. Normal refresh fails until the channel is republished.
Disable affected client jobs and invalidate intermediary caches. Already cached metadata or packages can
survive. A subsequent promotion needs the withdrawal generation and starts a fresh set of package links.
Explicitly prevent reuse of affected approvals and stop scheduling stale jobs.

Keep an independent way to disable the HTTP route. Public hard links can outlive a lost private
release directory. If the current generation record and pinned public key remain intact, use
`withdraw` to remove those links from the live view. A missing release directory is never recreated
for rollback. If the publisher cannot verify the current generation, disable the route independently.
Invalidate caches and verify from a client that downloads have stopped. Reconcile all lost state
before resuming publication. Rehearse this before serving either channel.

Take consistent offline backups or atomic filesystem snapshots of the entire state. Preserve ownership,
modes, modification times, hard links and relative symlinks. Keep keys under separate custody. Restore
to an isolated path with writers disabled. Verify the approved release, evidence, keys and link identities
against the independent release log. For each live channel use the restored generation and the highest
timestamp ever served, including changes made after the backup.

```sh
python3 "$publisher" restore --root "$RESTORED_STATE" --channel "$CHANNEL" \
    --version "$VERSION" --sha256 "$APPROVED_SHA256" --public-key "$PUBLIC_KEY" \
    --expect "$RESTORED_GENERATION" --after "$HIGHEST_SERVED_TIMESTAMP"
```

Verify the new generation, a strictly newer timestamp and client readback before routing traffic.
Keep withdrawn channels offline and drain all queued actions, including initial promotions against
`empty`. If a backup predates a release, reconcile the missing immutable identities and cached URLs
from the independent archive before resuming. Never silently reissue a version with different bytes.

For example, a backup can contain a signed newer package that was first promoted after the snapshot.
On the isolated restore, verify that exact package and approval with `stage`, promote it offline, then
roll back to the intended earlier version. Each action needs its own observed generation. This leaves both
package links available. Test an unrefreshed client holding the newer catalog against the same repository
URL, then refresh it normally and fetch the earlier release. Changing the URL can cause pkg to rebuild
its database and invalidate the cache test. Never use this procedure to re-expose a withdrawn release.

## Changing trust

For a planned rotation, stage independently approved releases in a new private root signed by the
successor key. Verify both catalogs under their respective pins. Provision a new endpoint and public
key through authenticated configuration management. Pause updates during the switch, enable only one
channel, force a refresh with the new key and verify an exact fetch. Keep the old endpoint available
only while its key is trusted and clients migrate. An offline client that misses the transition needs
the same independently authenticated configuration or a local recovery bundle before it can update.

If a key is compromised, stop serving affected catalogs and block automated jobs immediately. Revoke
the affected trust through independent management, quarantine cached artifacts and investigate installed
versions. Rebuild clean state from separately approved inputs. Verify the replacement key independently
before re-enabling refresh. Never fetch the only replacement key from the distrusted endpoint.
Production custody, revocation and fleet recovery require a separate SRE exercise.

## Infrastructure handoff

Provision a restricted upload path, persistent Linux state and a single writer. Rehearse how each
serving host receives identical verified generations and retains historical URLs. Confirm the approved build-to-publisher identity transfer, signing access and
key rotation, client trust bootstrap, endpoint and cache policy, read-back monitoring, retention and
backup/restore. Keep signing out of PR and fork builds. Test the final public route including failure
recovery before advertising availability. An object-storage backend needs its own publication and
consistency checks. The [OPNsense lab publisher](../opnsense/RELEASE.md) uses a separate
repository and signs the plugin and Agent together.
