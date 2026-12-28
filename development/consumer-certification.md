# Consumer certification recovery

Publication records an immutable release tag and distribution assets. The
consumer certification job records a separate outcome after publication and
pin synchronization. It checks the current commit of every release-enrolled
consumer and can be resumed after publication succeeds.

## Maintainer recovery

Merge the trusted Forge CI workflow changes and consumer fixes after
maintainer validation. Verify the central action and consumer pins for the
published version. For Forge CI 0.10.4, dispatch certification from the engine
default branch with the configured maintainer account.

```bash
gh workflow run resume-release.yml \
    --repo markisrt4/forge-devcore \
    --ref main \
    -f version=0.10.4 \
    -f certification_run_id=48210911061 \
    -f certification_only=true
```

Use the original `package-release.yml` run ID for each release. Recovery checks
that the private tag resolves to the commit from that run, and that the public
release identifies the same source revision. It verifies the wheel, bootstrap
script and checksum manifest against the release asset digests, compares the
private and public copies, and verifies both checksum manifests. Recovery uses
the version selected by the current engine configuration.

Certification-only mode preserves the release assets, tags and existing pins.
For incomplete pin synchronization, omit `certification_only` and retain the
original run ID to synchronize pins before certification. Keep publication and
other rollout dispatches separate from the recovery run.

## Correlation and monitoring

The request ID is `release-<original run ID>-<repository>-<consumer SHA>`.
The run title also identifies the consumer branch. The recovery job searches
workflow history from the original release run, using paginated time windows.
A matching successful run is reused once its gate and report jobs are
confirmed. An active matching run is monitored. A terminal unsuccessful run
allows a new dispatch for the same revision. A changed consumer commit
requires a new certification.

GitHub reads retry within deadlines. A dispatch is submitted once. If GitHub
returns a run ID, the job verifies it against the requested identity. If the
response is ambiguous, the job searches for that dispatch for up to three
minutes and can recover runs that completed before discovery. Polling waits up
to 90 minutes for each known workflow, and reports GitHub's terminal
conclusion. A missing result, expired deadline or inaccessible workflow is
reported as a monitoring failure. An individual consumer's monitoring error
leaves the other consumers running.

Review the per-consumer summary before retrying. For an unconfirmed dispatch,
search GitHub Actions for the exact correlation identifier and confirm whether
GitHub accepted the request. GitHub can delay workflow visibility and does
not offer an idempotency key for workflow dispatch. Avoid starting a new
recovery while an earlier acceptance remains unresolved. The summary
identifies that case and includes all known run IDs.

## Hosted Python compatibility

Build, unit and typing workflows select Python from the exact consumer
revision's `pyproject.toml`. The selector applies the declared
`project.requires-python` as a PEP 440 specifier against the stable Linux x64
builds in the Actions Python catalog for Ubuntu 24.04. For each permitted
minor, it chooses the highest available compatible patch and passes the
complete version to setup-python. This preserves patch bounds, exclusions,
compatible-release specifiers and wildcard matching.

Libraries are eligible for Python 3.11 through 3.13. OpenRoadCode is restricted
to Python 3.12, including when its app manifest has no package metadata.
Specialized validation uses the highest compatible selected version. The
matrix fails explicitly if the catalog has no compatible build under the
hosted policy. Matrix selection depends on the Actions catalog being reachable,
and setup depends on the selected interpreter remaining available for download.

The specialized OpenRoadCode check validates the current runit definitions,
including the required services installed by the Termux installer and its
shared logger. OpenRoadCode uses native libSDRForge integration for ADS-B.

## Local validation

The maintainer owns quality validation, workflow monitoring and merge
acceptance. From the Forge CI checkout, use the existing quality environment.

```bash
git fetch origin
git switch hotfix/consumer-certification
git pull --ff-only
forge-ci quality --check
```


## Managed certification recovery

Use the original package-release run ID, not a downstream consumer run ID.
The release must already have a successful publication job.

```bash
forge-release resume-certification --profile techforge \
  --version 0.12.5 --run 52194804741 --timeout 14400
```

Review the generated approval request before supplying its approval token.
To retry a failed managed recovery, add `--retry-run RUN_ID` using the latest
failed recovery with matching certification lineage. A new approval is required.
Do not retry while dispatch acceptance is unresolved; reconcile the original
reservation and inspect existing runs first.

The CLI checks release-scoped history, and the workflow rechecks prior attempts
under the release concurrency lock. History at the GitHub search cap is rejected.
Legacy recovery titles do not establish retry lineage and are not accepted as
retry parents. Inspect legacy attempts manually before initiating managed recovery.

The interactive monitor shows observed consumer runs, not independently verified
certification evidence. Supplemental history failures do not change gate outcomes.
Certification-only recovery verifies existing artifacts without republishing or
synchronizing pins. A corrected package requires a new version and fresh
certification; existing release assets must remain immutable.
