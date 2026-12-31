# Forge Release

Use the repository's pinned Forge environment and a trusted, clean checkout. Release operations bind evidence and approval to an exact revision.

## Current workflow

From the clean, pushed candidate checkout, run the following command with
the version declared by the product.

```sh
forge-release release --version VERSION
```

Alternatively, open `forge-release` in an interactive terminal and choose
the release action. Both paths discover the product, offer enrollment and
supported prerequisite corrections, then review the exact release operation.
The session runs missing gates and reconciles existing work. Repeat the same
command after interruption. Preserve the checkout, execution store and key.

For an inspection without release authorization, use `forge-release contract
--json` locally and `forge-release preflight --json` for hosted readiness.
A noninteractive authorization challenge returns exit 2. Inspect the
operation and revision before explicitly supplying the returned
`approval_token` with `--approve`. Fresh approval is required for changed
inputs. A release invocation can observe existing work even without a token.

See the [0.12.13 acceptance matrix](releases/0.12.13.md),
[release contracts](release-contracts.md) and
[downstream qualification policy](independent-publication.md).

For historical context only, see [the earlier publication workflow](releases/legacy-publication.md).


## Explicit independent publication recovery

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
