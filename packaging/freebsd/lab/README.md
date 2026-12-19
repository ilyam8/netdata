# Disposable signing trial

This fork-only lab tests a Linux origin without a persistent FreeBSD VM. The two workflows
are tied to the trial branch, specific input artifacts and an exact build attempt. They cannot
publish to a package server. Keep all output isolated from end users.

1. The input workflow calls the unsigned package builder for a newer stable revision.
2. The signing workflow downloads that artifact and two earlier candidates using their GitHub
   artifact digests. It reconstructs the earlier candidate records from the original QA and
   signed source evidence. The newer package must supply its own candidate record.
3. A fresh FreeBSD guest uses the reviewed plugin framework and generates three disposable keys
   on tmpfs. For this rehearsal the approver and catalog signers share the guest. The current
   publisher stages and verifies both native catalog formats for each release. The guest also
   checks release order using native pkg. It signs the resulting ordered plan, including file
   hashes. Only the plan, public keys, signature, public catalogs and package bytes are exported.
4. On an isolated Linux system, use a trusted checkout and Python 3.12+ with OpenSSL. Verify the
   artifact against the chosen run and the public key and plan digests from its log. Put the
   verified `approval.pub`, `freebsd.pub`, `appliance.pub`, `plan.json` and `plan.sig` in a private
   writer-owned state directory. Keep the unpacked upload outside state and outside the web root.
   Never combine plans from different runs. Keys and plugin fingerprints change on each run.
5. The Linux operator selects an exact target from the signed order. Start with the first
   release per channel. Read the channel before approving the next action. Use `empty` only for
   first publication. Bind each subsequent request to the observed generation.

```sh
tool=packaging/freebsd/lab/deploy.py
python3 "$tool" "$STATE" stable status
python3 "$tool" "$STATE" stable promote --target "$VERSION" --expect "$GENERATION" \
    --upload "$INPUT/stable/$VERSION"
python3 "$tool" "$STATE" stable rollback --target "$PREVIOUS" --expect "$NEW_GENERATION"
```

The other channels are `nightly` and `opnsense`. The latter uses a pair digest as its target.
The operator can also `withdraw` the current target with the same generation check. Only serve
`$STATE/www` over loopback, following the managed links. Linux verifies hashes in private copies,
reuses immutable objects, serializes writers and uses the existing atomic generation switch.
An interrupted upload must leave the previous channel available. A rollback changes the index
and keeps prior download URLs for cached clients. It cannot downgrade installed software.

This is a fixed test plan. Production still requires independent authority and key custody,
persistent release authorization across runs, transport and recovery qualification. The existing
standalone publishers retain their own operating procedures. Run the deployment tests with
`python3 -B -m unittest discover -s packaging/freebsd/lab`.
