# Operating the FreeBSD package publisher

[publish.py](publish.py) stages a single approved Netdata package and signs the native pkg catalogs.
A separate command makes the release visible on either `stable` or `nightly`. No keys or deployment
credentials go to the build workflow. This is a standalone publisher for a filesystem-backed origin.
Public routing, production keys and an upstream release job still need infrastructure integration.

## Inputs and trust

Use a dedicated, trusted FreeBSD 15 amd64 publisher with Python 3.12+, base tar and pkg-static 2.9.2.
Run the reviewed code from the Agent checkout. Use a single local filesystem supporting advisory locks,
hard links, symlinks and atomic rename. Only the publisher may write state. Keep the signing key outside
that tree with mode 0600 or stricter. Run with a umask that lets the web server read the published files.
Keep the state directory and signing workspace inaccessible to other writers.

1. Approve an exact release from a trusted run of the [build workflow](README.md). Check the source
   and recipe commits, signed source manifest, version, revision, QA including `service_upgrade=pass`,
   dependency inventory, platform results and release approvals. Record the approved package SHA-256
   independently of the input directory. A checksum supplied by an untrusted artifact cannot authorize signing.
2. Provide that digest, channel and exact package version to the publisher. It checks the copied bytes,
   package identity, origin, ABI, prefix and Python exclusion before invoking `pkg-static repo -t rsa`.
   It does not determine who approved a digest or authenticate an Actions run.
3. Provision the RSA public key independently on clients and the publisher. Use an authenticated trust
   source or a separately verified fingerprint. The native `pubkey` catalog signature covers package
   checksums. The existing OpenPGP source manifest and the unsigned `.pkg` alone cannot provide this trust.
   A key change requires a coordinated trust migration. Never fetch replacement keys on verification failure.

## Stage and promote

For example, use the following in a FreeBSD shell with the named variables set by the release operator.
`STATE`, `PUBLIC_KEY`, `SIGNING_KEY` and `ARTIFACT` are local paths. `APPROVED_SHA256` comes from
the release approval. `VERSION` is the package version, e.g. `2.13.1_1` or `2.13.0.654_1`.

```sh
publisher=packaging/freebsd/publish.py
python3.12 "$publisher" stage --root "$STATE" --channel "$CHANNEL" \
    --version "$VERSION" --sha256 "$APPROVED_SHA256" --public-key "$PUBLIC_KEY" \
    --package "$ARTIFACT/netdata-$VERSION.pkg" --signing-key "$SIGNING_KEY"

python3.12 "$publisher" promote --root "$STATE" --channel "$CHANNEL" \
    --version "$VERSION" --sha256 "$APPROVED_SHA256" --public-key "$PUBLIC_KEY" \
    --expect "$CURRENT_VERSION"
```

- Stage has no public effect. It checks both `data.pkg` and the fallback `packagesite.pkg` in isolated
  pkg databases, queries the one expected package, fetches it and verifies its SHA-256. Promotion repeats
  the checks against the retained signed files. It does not need the private key.
- Set `CURRENT_VERSION=empty` only for first activation. Otherwise supply the previously observed
  package version. An already active target is an idempotent retry. Unexpected current versions and
  non-increasing promotions fail. The two channels have independent version order and package pools.
- A single writer lock covers all state changes. A retry reuses existing signed bytes. A different
  digest at the same identity fails. Rebuild under a higher package revision instead.
- During activation the package becomes available in the channel's `All/` pool before the catalog
  switch. The final symlink rename changes the catalog at once. A failed operation may leave an
  unreferenced package or prepared catalog. Retry the same approved operation. Do not edit signed state.
- Retain the state tree including hard links. Historical package URLs still work for clients with
  cached catalogs. Storage grows with every published package. No automatic retention or deletion runs.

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
when the command exits successfully. Confirm `pkg rquery -U -r Netdata -a '%n %v %q %o'` returns
only the expected name, version, ABI and origin. Fetch with
`pkg fetch -Uy -r Netdata -o "$EMPTY_DIRECTORY" netdata` and compare the file in `All/` with the
approved SHA-256. Check the planned publisher, versions and dependency changes with
`pkg install -Un netdata` or `pkg upgrade -Un netdata`. An existing distribution package may require
an explicit migration. Verify the installed package and [live service](README.md#service-behavior-during-direct-package-upgrades)
after the actual operation. A successful pkg command alone cannot establish any of these results.

## Roll back a channel

```sh
python3.12 "$publisher" rollback --root "$STATE" --channel "$CHANNEL" \
    --version "$PREVIOUS_VERSION" --sha256 "$PREVIOUS_SHA256" --public-key "$PUBLIC_KEY" \
    --expect "$CURRENT_VERSION"
```

Rollback selects an older retained release in the same channel and advances the HTTP modification
times. Repeat the independent client checks without forcing a refresh. Previously installed clients
can remain on the newer package. For a necessary downgrade, review compatibility and take a backup,
preview `pkg install -Unf "netdata-$PREVIOUS_VERSION"`, verify the exact package and dependency plan,
and preserve the actual running state. Stop a running service before applying a downgrade to a recipe
without a service trigger. Restart only if previously running and check version, health and retained data.
To recover forward, promote the known newer digest again with the rolled-back version as the expectation.

## Infrastructure handoff

Before a public release, confirm the approved build-to-publisher identity transfer, signing access and
key rotation, client trust bootstrap, endpoint and cache policy, read-back monitoring, retention and
backup/restore. Keep signing out of PR and fork builds. Test the final public route including failure
recovery before advertising availability. An object-storage backend needs its own publication and
consistency checks. Kickstart and operator-managed OPNsense delivery remain separate.
