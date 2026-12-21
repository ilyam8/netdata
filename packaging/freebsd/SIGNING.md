# Signing BSD package repositories

The manual [signing workflow](../../.github/workflows/bsd-sign.yml) accepts one reviewed
upstream release at a time. It exports a verified directory as an Actions artifact. An operator
must separately stage and promote it on Linux. Only use release inputs cleared for distribution
through the repository's Actions artifacts. Signing a catalog does not activate a feed.

## Configure access

Keep the repository variable `BSD_SIGNING_ENABLED` unset until the controls below have been
verified with staging keys. Set it to `true` for an authorized exercise. Clearing it prevents new
jobs from entering the release path. Cancel outstanding jobs separately.

1. Pre-create the **freebsd-signing** and **opnsense-signing** GitHub environments. Restrict
   each to the exact protected branch `master`. Require independent reviewers, prevent self-review
   and disable administrator bypass. Restrict changes to release code, workflows, environment
   policy and pins. Review the [GitHub environment settings](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments).
2. Provision the following settings. Encode each PEM file as one base64 line, preserving its exact
   bytes. Separate staging and release trust. Never put signing keys in build jobs or fork settings.
3. Independently deliver public keys to the Linux operator and catalog trust to clients. Verify
   the OPNsense public key file matches the bytes used to build the plugin. Rehearse recovery
   and key replacement before trusting a production signing job.

| Scope | Setting | Purpose |
|---|---|---|
| Each environment, secret | `BSD_CATALOG_PRIVATE_B64` | Distinct unencrypted RSA catalog key per product. Exposed only to the offline signing step. |
| Each environment, variable | `BSD_CATALOG_PUBLIC_B64` | Corresponding public PEM. |
| Each environment, variable | `BSD_APPROVAL_PUBLIC_B64` | Independent release approver's public PEM. The approval private key stays outside Actions. |
| Repository variable | `BSD_OPNSENSE_PUBLIC_B64` | Copy of the appliance public PEM for keyless assembly. |
| Repository variable | `BSD_SIGNING_ENABLED` | Explicit opt-in for assembly and signing. |

Keep the environment-scoped names out of repository and organization secrets and variables.
The signing runner is trusted with the catalog key. Keyless provisioning uses a networked FreeBSD
guest. The signing step starts a fresh overlay with no NIC, uses a temporary read-only key drive
backed by runner memory, and mounts the key in guest tmpfs. The runner verifies the result with
the Linux publisher before exporting it. Only the closed inventory goes into the artifact.

## Dispatch and approve

Use **Sign BSD package repositories** on the current upstream master. Reruns are disabled for
release operations. If a build attempt or master changes, review the new selection and submit a
fresh dispatch. For every operation pass `artifact_id`, `artifact_sha256` and `candidate_sha256`
from the [verified FreeBSD build](REPOSITORY.md#approval-and-trust). Use lowercase hex digests
without a prefix. A completed upstream master run of `freebsd.yml` is required. Automatic package
builds must still match the triggering Build attempt and distribution artifact.

| Target | Additional input | Output |
|---|---|---|
| `assemble` | Leave approval empty. Optionally select an earlier pair to reuse its exact plugin archive. | Unsigned `bsd-pair-1` with `pair.json` and two packages for review. |
| `freebsd` | External approval of `candidate.json`. Leave pair fields empty. | Signed stable or nightly FreeBSD export, as identified by the reviewed candidate. |
| `opnsense` | Pair selection and external approval of its exact `pair.json`. | Signed CE 26.7 export with the approved Agent and plugin. |

For a pair selection supply `pair_artifact_id`, `pair_artifact_sha256` for the whole unsigned ZIP,
and `pair_sha256` for the original JSON. The pair must come from a successful assembly dispatch.
To update only the Agent, select the previous pair during assembly. A newly built plugin requires
a new version if its bytes change. Archive reviewed components before expiry. If the original run
has expired, requalify a new release or use the [operator procedure](../opnsense/RELEASE.md) for
retained components. Never reuse an existing version with different bytes.

The external approver checks the build, QA, licenses, source and destination and, for an appliance,
the [exact pair](../opnsense/RELEASE.md#3-authorize-the-exact-pair). On the approval host sign
the original JSON bytes. Pass only the resulting single line as `approval_b64`.

```sh
openssl dgst -sha256 -sign "$APPROVAL_PRIVATE_KEY" -out approval.sig "$RECORD"
openssl base64 -A -in approval.sig
```

The GitHub environment reviewer checks the target, workflow revision and selected artifacts
against the change record before releasing the job. The workflow verifies the detached approval
before provisioning and again before native signing. After Linux verifies the private export,
a read-only step rechecks the package run, any triggering Build and distribution artifact,
the selected pair producer if present, and the signing revision against current master.
A failed check stops the upload. A successful job produces `bsd-signed-<target>-<run>-<attempt>`.
Archive the ZIP digest, receipts, approvals, original packages and source evidence within 14 days.

**Before promotion**, repeat the checks against the change record. Confirm the signing revision
is still current, all selected attempts and artifacts are still valid, and the approval covers
the exact release and destination. The upload cannot freeze those inputs. If they changed, stop
and review a fresh dispatch. Otherwise follow the [FreeBSD](REPOSITORY.md#stage-and-promote-on-linux)
or [appliance](../opnsense/RELEASE.md#5-stage-and-activate-on-linux) procedure. Retry transport
with the original export. A fresh signing run can produce different catalog bytes.

## Disposable rehearsal

The [rehearsal workflow](../../.github/workflows/bsd-signing-rehearsal.yml) uses temporary keys.
It cannot approve a release for distribution. It has read access to code and Actions artifacts
and no deployment step. It discards its catalogs after checking the Linux import.

### Select the input

From a reviewed upstream FreeBSD build, retain the exact ZIP and its GitHub artifact ID.
Independently verify [release evidence](REPOSITORY.md#approval-and-trust) before using it.
Compute the SHA-256 of both the ZIP and the original `candidate.json` inside it. Pass these as
`artifact_sha256` and `candidate_sha256` in lowercase hexadecimal, without a prefix.

Run **BSD signing rehearsal** from master with the artifact ID, both digests and one target.
Choose `freebsd` for one stable or nightly candidate, or `opnsense` for the CE 26.7 test pair.
The selected record establishes the Agent version, channel, package digest, recipe commit,
package attempt and any triggering Build attempt. The workflow rechecks these against the
current successful runs. An expired or superseded artifact requires a fresh selection.

Fork push jobs call `bsd-signing-rehearsal.yml` directly with the fixture workflow and artifact
identifiers. The rehearsal rechecks the package after signing. The protected `bsd-sign.yml`
accepts only manual dispatch and has no reusable entry point for fixtures.

### What to verify

1. The input check identifies the expected package and digest. A ZIP with substituted bytes,
   an unexpected member, mismatched evidence or a stale run must fail before guest creation.
2. Provisioning boots a pinned FreeBSD image with network access and no private signing key.
   Subsequent operations use a fresh disk overlay with no virtual network device.
3. For OPNsense, a keyless guest builds and inspects the Agent and plugin using the pinned
   framework and the disposable public fingerprint. This fixture never changes a live channel.
4. An invalid approval must fail. The runner then signs the original record with a disposable
   approval key. Only the catalog key enters the offline signing guest on a separate read-only
   drive. The guest checks both native catalog formats and creates a signed receipt.
5. The runner copies only the expected files and uses the Linux publisher to stage a private
   copy. Check for the final successful verification message. No live head should exist.

The exercise checks the artifacts and the signing software. The same runner creates both
disposable keys, so this cannot establish independence of production approval and signing.
Use the [FreeBSD](REPOSITORY.md) and [appliance](../opnsense/RELEASE.md) operator procedures
for release review, Linux activation, recovery and client verification.
