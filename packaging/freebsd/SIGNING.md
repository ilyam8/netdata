# Rehearsing repository signing

The [rehearsal workflow](../../.github/workflows/bsd-signing-rehearsal.yml) uses temporary keys.
It cannot approve a release for distribution. It has read access to code and Actions artifacts
and no deployment step. It discards its catalogs after checking the Linux import.

## Select the input

From a reviewed upstream FreeBSD build, retain the exact ZIP and its GitHub artifact ID.
Independently verify [release evidence](REPOSITORY.md#approval-and-trust) before using it.
Compute the SHA-256 of both the ZIP and the original `candidate.json` inside it. Pass these as
`artifact_sha256` and `candidate_sha256` in lowercase hexadecimal, without a prefix.

Run **BSD signing rehearsal** from master with the artifact ID, both digests and one target.
Choose `freebsd` for one stable or nightly candidate, or `opnsense` for the CE 26.7 test pair.
The selected record establishes the Agent version, channel, package digest, recipe commit,
package attempt and any triggering Build attempt. The workflow rechecks these against the
current successful runs. An expired or superseded artifact requires a fresh selection.

A fork can run the same disposable exercise from a separate push-triggered caller. This path
accepts the earlier fork fixture workflows. It cannot provide approval or keys to the signer.

## What to verify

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
