# Forge Release

Use the repository's pinned Forge environment and a trusted, clean checkout. Release operations bind evidence and approval to an exact revision.

## Current workflow

1. Inspect the repository contract with `forge-release contract`.
2. Push the intended candidate and inspect readiness with `forge-release preflight --json`.
3. Obtain authenticated local qualification when required using `forge-release validate`.
4. Review the release or integration proposal and approve only the exact operation and revision intended.
5. Use `forge-release release` for publication and certification. Verify the returned state, revision, publication and certification results before retiring branches.

For example, the DevCore release operation accepts:

```sh
forge-release release --profile PROFILE --repository OWNER/REPO \
    --branch main --revision SHA --version VERSION
```

Review the actual approval challenge; never reuse an approval for a different revision or operation. Missing authenticated evidence can block release in 0.12.10. Ordinary quality validation does not substitute for sealed release evidence.

See [release contracts](release-contracts.md) for integration, independent products, recovery and retirement. Use `forge-release --help` for the installed version's options.

For historical context only, see [the earlier publication workflow](releases/legacy-publication.md).


### Independent publication recovery

A failed independent product publication is not automatic retry authority.
Use the original checkout, profile and local release evidence to inspect the
existing attempt with `forge-release observe-publication`. Correct the
authorization prerequisite before requesting a fresh dispatch.

```sh
forge-release publish-only --retry-run FAILED_RUN_ID
```

Review the retry-specific approval challenge, then repeat the command with
the exact `--approve` token supplied by Forge Release. Do not reuse the
original approval token or rerun the original GitHub Actions workflow.

Recovery requires the latest confirmed reservation, unchanged candidate and
qualification plan, a terminal authorization-stage failure, skipped build
and publication work, and no artifacts, release or tag. A new immutable
reservation and correlation identify the replacement attempt; the previous
reservation and approval evidence remain available. Concurrent requests
sharing the same local execution database cannot acquire separate
reservations for the same predecessor. This is not a distributed lock
across developer machines.

If recovery is rejected or the dispatch outcome is uncertain, inspect the
existing evidence with `observe-publication`; do not bypass the guard or
dispatch another workflow manually.

For the explicitly supported 0.12.11 to 0.12.12 recovery transition, retain
the original candidate environment. Historical local qualification is
verified using that environment and independently checked against the
sealed evidence, current candidate, policy, environment and validity
window. Other engine transitions are not implicitly authorized.

After a verified publication, use the original release checkout and run:

```sh
forge-release release --profile PROFILE --repository OWNER/REPO --version VERSION
```

Review the new `certify-existing` approval challenge. This resumes
independent certification of the verified publication rather than
dispatching another publication. The standalone `certify` command serves
downstream consumer certification.

GitHub may briefly return the static workflow title instead of the
correlation-specific run title. Observation permits bounded rereads only
when all other run identity fields match. The exact correlated title
remains mandatory before accepting the run.

The 0.12.12 recovery path was exercised against forge-platform 0.3.0:
original failed publication 52764428161, recovered publication 52779034141,
and independent certification 52784713048. Original qualification runs
52764104105 and 52764259996 were retained.
