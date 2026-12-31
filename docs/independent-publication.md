# Independent publication in Forge CI 0.12.9

Use the [v1 release contract](release-contracts.md). DevCore retains its
combined package, consumer synchronization and certification adapter.
Use `forge-release release` for products with a complete certification contract.
The narrower command below stops at publication verification.

## Publication only

1. Run `forge-release preflight --json` in the clean product checkout.
   Register the publication and recovery workflows on the default branch
   with dispatch enabled before proposing a release. The candidate must
   contain all required workflows, jobs and input mappings. A new or renamed
   workflow present only on the candidate cannot be dispatched safely.
2. The target must already equal the approved candidate SHA. Keep the source
   branch available. Authenticated local qualification and every required
   hosted gate must have passed for that revision. Products requiring
   downstream synchronization cannot use this operation yet.
3. Run `forge-release publish-only`. Review the product, revision, workflow,
   files and policy. Confirm interactively or repeat with the exact
   `--approve` token. Approval covers the target, contract, policy, repository
   IDs, workflow ID and definition, gates, version, tag and artifact policy.
   The command cannot integrate, retire branches or dispatch certification.

The product owns packaging and publication. Forge maps the approved SHA and
reserved correlation to the contract's revision and request_id inputs.
Mapped version, publish and hosted_candidate receive the product version and
two true booleans respectively. For a request_id mapped to `ticket`, use this
exact workflow title template, substituting the actual input name.

```yaml
run-name: Forge publication / ${{ inputs.ticket }}
```

The workflow must reject an unexpected GitHub SHA, actor or ref before writing,
serialize publication per product version and refuse existing tags or releases.
Use immutable assets and a stable published release. The host can move a branch
between a read and a dispatch. Forge checks the target again and validates
the actual run, but cannot atomically lock GitHub refs or guarantee the
repository workflow's behavior. Workflow availability alone proves no such
behavior. The SQLite reservation protects callers sharing that execution store.
Separate machines need shared coordination or equivalent hosted protections.

## Artifact provenance v1

In addition to exactly the declared product files, publish `SHA256SUMS` and
`forge-provenance.json`. Reserve these two names for metadata. Each checksum
line contains 64 lowercase hexadecimal SHA-256 digits, a space, a space or
asterisk and a safe declared basename. Use ASCII and LF. Include each product
exactly once and no metadata or extra entries.

The JSON below illustrates the complete schema for a single native artifact.
Values are synthetic. Use the full SHA, actual request and run, and measured
sizes and hashes. The JSON object and each entry have closed field sets.
Every contract artifact ID and expanded filename must occur exactly once.

```json
{
  "schema_version": 1,
  "repository": "example/sdk",
  "version": "1.2.3",
  "tag": "sdk/1.2.3",
  "revision": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "workflow": "ship-sdk.yml",
  "run_id": 12345,
  "request_id": "fa494800-2575-41ab-b85c-985279e523e3",
  "artifacts": [
    {
      "id": "linux",
      "file": "sdk-1.2.3-linux.tar.gz",
      "size": 1048576,
      "sha256": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    }
  ]
}
```

Upload the identical JSON bytes as the only root file in an Actions artifact
named `forge-provenance-<request_id>` during the publication run. Retain this
artifact for the required observation period. Forge checks the provider's
archive digest, matches the manifest byte for byte, then checks every release
asset against both metadata sources. It peels annotated tags, checks the exact
commit and compares inventories before and after downloading. The evidence
anchor trusts GitHub and the approved workflow and its dependencies. It cannot
detect a compromised builder producing consistent false evidence. An expired
or missing anchor prevents fresh verification.

Product bytes stream in 128 KiB chunks without extraction, execution or
temporary files. Limits are 8 GiB per product, 1 MiB per metadata file and
2 MiB for the provenance ZIP. Each release download has a 90 second idle
limit and a 30 minute deadline.

## Observation and recovery

Run `forge-release observe-publication --repository OWNER/PRODUCT --version X.Y.Z`
with the original local execution store. No checkout is needed. Observation
makes read-only hosted requests and appends local evidence. It matches the
original tenant, workflow, first run attempt, correlation, source SHA and
target. An uncertain dispatch can be reconciled only to one exact matching
run. If the run is outside the bounded history window, inspect it manually.

The release database stores approval and lifecycle records by
`OWNER/PRODUCT@VERSION`. The `publication` field distinguishes reserved,
submitted, unresolved, running, failed, release-unverified, verification-failed
and publication-verified outcomes. The last outcome always carries
`certification=pending`. The first verified release and asset identities are
retained for comparison. Changes to the contract or revision cannot open a
second reservation. Missing receipts, ambiguous runs and failed workflows
require inspection. There is no automatic independent retry because a failed
run alone cannot prove the absence of publication side effects.

The forge-platform 0.2.0 example in the tests is hypothetical. Its repository
still needs its own publication, certification and recovery workflows.

### Producing schema v1 metadata

After checking the build revision and project version, call
`forge_release.artifact_metadata.generate(directory, plan, run_id, request_id)`
on the directory containing exactly the declared payloads. It returns bytes
keyed by `SHA256SUMS` and `forge-provenance.json`. Preserve these exact bytes
in the release and use the same provenance bytes for the run evidence.
The plan supplies repository, revision, version, tag, publication workflow
and ordered artifact IDs and filenames. Generation grants no authorization.
Local Forge CI package candidates retain their two-line checksum format
and separate REVISION file.

### Save verified assets locally

```sh
forge-release observe-publication --repository OWNER/PRODUCT --version X.Y.Z --materialize ./verified --json
```

Use an absent destination under an existing trusted directory without symlink
components. The original approval and execution reservation are required.
Forge streams into a private sibling directory and checks the run, prior
receipt and complete local inventory before an exclusive atomic rename.
The destination contains only the payloads and both release metadata files.
Nothing is extracted or executed. Linux and macOS require filesystem support
for exclusive rename. Unsupported systems fail closed.

The JSON result and publication observation include a materialization receipt
with the destination, release identity, run, request and fingerprint of the
verified asset evidence. The original verification record remains independent
of the destination. A process interruption can leave a private staging tree
or a complete directory before the observation is recorded. Inspect existing
files and repeat observation with a fresh path. Never republish for recovery.
Omit the option for the existing verification-only behavior.

### Local release receipts

Publication approvals, observations and verified inventory use the existing
private qualification key. Each append atomically updates an authenticated
head for its evidence kind and scope. A missing key or inconsistent signed
head stops reconciliation. Preserve the database and private key together.
Existing unsigned history remains readable and still requires hosted checks
before observation can verify a publication. Approval tokens bind the exact
action, repository and canonical plan. They cannot substitute for a reservation.

### Certification reconciliation

Both adapters use the same integrated release transition and require one
completed successful job per declared gate. Forge checks the run identity
again after verifying publication evidence. DevCore uses the original
package workflow's publish and certify jobs. Independent products retain
their own certification workflow and functional job.

From an independent product checkout, use
`forge-release resume-certification --version X.Y.Z --run PUBLICATION_RUN_ID`
to reconcile an existing approved certification. Supply the original
publication run, even if the certification request lost its response.
This path never starts a first certification or retries a failed job.
Use `forge-release release` to approve first certification of an already
verified publication. DevCore keeps its dedicated recovery workflow and
requires the latest failed recovery for an explicit retry.

### Reusable hosted jobs

Pin calls to `markisrt4/forge-devcore/.github/workflows/publish-artifacts.yml`
and `certify-artifacts.yml` at a reviewed full commit SHA. The nested
`release-tooling.yml` reads the exact workflow reference from the run
attempt. Set the product's `FORGE_CI_ACTOR` variable. Both dispatch wrappers
retain the contract's exact run names, target branch and request mapping.
Keep version concurrency in the publication wrapper and disable cancellation.
Pass string inputs `expected_sha`, `version` and `request_id` to both jobs.

* Build and qualify in a product-owned read-only job. Upload only the declared
  payloads as `release-products`. The publication job needs that job, Actions
  read and contents write. It generates the metadata and anchors provenance
  before creating a draft. Any existing tag or release stops publication.
  Inspect interrupted drafts manually. Never rerun a write to repair one.
* Certification requires Actions and contents read plus `publication_run`,
  `release_id` and `provenance_sha256` as strings. It emits
  `verified-products-REQUEST_ID` and `verification-REQUEST_ID` in the current
  run. The product's declared functional job must depend on verification,
  download the verified payloads and perform installation and functional
  qualification itself. Verification alone cannot certify the product.

No inherited secrets or caller-supplied build commands are required.
Changing a job layout does not grant automatic retry eligibility.

### Dashboard enrollment

Open `forge-release` at the GitHub checkout root. The dashboard resolves the
origin, committed release contract, profile and distribution before reading
hosted release state. Explicit profile selection takes precedence over
`FORGE_PROFILE` and automatic matching. Select a compatible existing profile
when prompted. If enrollment is missing, review the new local profile,
distribution, branch and required workflows. A unique same-owner distribution
from local profiles is a suggestion only. Confirming creates a private user
profile and reopens discovery in the same session. Existing profiles are
never overwritten. Mandatory gates and target conflicts require review.

Press Enter to cancel enrollment. Release approval remains separate.
Redirected and JSON commands never prompt. Automation can continue to use
`configure-profile` with its exact approval challenge.

### Hosted prerequisites

`forge-release preflight --json` checks the selected operator, repository
access, Actions policy, target protection, workflow registration and static
workflow dependencies. DevCore also checks its distribution destination and
required rollout secrets. A failed check includes a prerequisite state and
recommended action. A denied request, incomplete listing or ambiguous 404
does not prove a setting is missing. Only complete inventories can establish
absence. Secret checks establish name availability only. The hosted runner
still validates the credential and its effective permissions.

Review protected branches through the repository's normal integration process.
Forge checks required statuses against the exact candidate after qualification
and never relaxes protections. Unsupported policies, dynamic dependencies or
unverifiable environment settings block release. An unprotected target is
reported as such. Release approval binds the observed operator, workflow
identities and policy. Changes require a fresh review.

Choose **Review hosted prerequisites** to see the blocking check. When a
complete inventory proves that only the actor variable is missing and the
authenticated operator is a repository administrator, the dashboard offers
to create `FORGE_CI_ACTOR`. Review the repository ID, revision and operator.
Confirmation authorizes that one creation only. Forge checks the proposal
again, never overwrites an existing setting, and reads back the result even
after a lost response. The separate release approval still applies.

For other blockers, correct the prerequisite through the authorized GitHub
process and select recheck to continue in the same session. Forge never asks
for secret contents or changes permissions, protections or workflow activation.
JSON and preauthorized commands report the blocker without attempting repairs.

### Resume a release session

Run `forge-release release --version X.Y.Z` from the candidate checkout or
choose Release in the dashboard. Both use the same local session, scoped by
repository and version. Repeat the command after interruption. The version
must match the checkout. Forge verifies the revision, contract, profile and
fresh operation challenge before reusing an interactive approval. Changes
require a new decision. The dashboard can reuse an authenticated profile
selection. Conflicting trust policies still require an explicit choice.

Configuration and release approvals remain separate. A session handles at
most eight decision passes. Declining stops the session. JSON, redirected
and explicitly authorized invocations never inherit interactive consent.

Each successful hosted gate is checkpointed and checked again by run ID on
restart. Local validation still expires. An observed fast-forward can reuse
approval only when all other plan fields still match. DevCore releases look
up the exact package reservation even before tag creation. After publication
succeeds, interactive recovery offers certification separately and allows
one separately approved retry per session. Uncertain submissions stay pending.

## Recovering an integrated product

For a release such as forge-platform v0.4.0, check out the exact published
revision and run `forge-release release --version 0.4.0` or choose **Resume
release**. If the local approval is absent or stale, reconciliation is
read-only. Forge checks the target, tag, immutable asset inventory, anchored
provenance, unique dispatches and certification job. A successful job alone
cannot prove its dispatch inputs. Without the authenticated certification
binding, the result stays pending (exit 2). Restore the original protected
Forge state and qualification key and repeat the command. Never recreate
a missing approval from a run title.

For a failed authorization before any build, the interactive session can
offer a separately approved publication retry. Existing publication retry
checks still apply. A tag, artifact, uncertain submission or changed plan
prevents that retry.

When several profiles match, the session prefers a matching authenticated
session or publication plan. If trust is ambiguous, review the proposed
distribution before proceeding. Enrollment suggests a free local profile
name. A matching signed integration checkpoint and the original publication
approval allow an interrupted session to continue to certification after
fresh hosted checks. Changed inputs require a fresh review.

Before publication, an unclaimed active dispatch on the integrated commit
blocks another submission. The session shows the observed run ID. Resume
with the original state store to reconcile the reservation. Ambiguous or
potentially truncated dispatch lists block recovery.

## Product release impact

Independent products can opt into `[consumer_qualification]` in the release
contract. Its committed registry uses the existing schema v1 release targets
and `[release_dependencies]` (consumer to providers). For example,
`libEarthForge = ["libMathForge"]` makes Earth a direct consumer of Math.
Consumers of Earth remain affected even if Earth is ignored. Forge rejects
cycles, unknown endpoints and policies outside the affected graph.
The existing DevCore synchronization job remains separate.

### Isolated candidate inputs

Upload the exact declared payload files at the root of one Actions artifact
from the producer qualification workflow. Forge authenticates the first
attempt, archive digest and inventory before generating local provenance.
No candidate archive paths are extracted directly on the host.

For each active consumer set `native_execution` to an approved Docker or
Podman GHCR digest in its registry entry. Preload the image with a Forge
runtime in a virtual environment, Git and all offline dependencies. Add
`candidate = { artifact = "sdk", package = "MathForge" }` to libEarthForge.
The SDK tar.gz must contain a CMake prefix, with no links. The build must
resolve MathForge_DIR inside that prefix. For a wheel, use its distribution
name. Forge checks the installed archive digest before and after validation.
Optional `graphics = true` checks forge-platform runtime and development
prerequisites without installing system packages. This requires the digest-pinned
image to supply the schema 1 `forge_platform.provisioning.provision_graphics`
API. The optional forge-platform 0.1.0 performance wheel does not provide it.
Missing or incompatible probes fail qualification when graphics are requested.

Each invocation fetches an exact consumer commit into temporary storage.
Only the bare source, worker and verified inputs are mounted read-only.
Provisioning and release validation run offline inside a disposable container.
No consumer checkout, dependency pin or remote ref is updated.

### Release policy and recovery

Example additions to the producer's `forge-release.toml` follow. The named
workflow must already be a qualification gate. Its successful first attempt
on the exact source branch and revision must supply the candidate before
approval. The CLI discovers the run and displays the archive digest.

```toml
[consumer_qualification]
registry = "repositories.toml"
workflow = "candidate.yml"
artifact = "release-products"
policies = { libEarthForge = "required", Atlas = "advisory" }
```

In this example the registry must enroll all three products using existing
release entries. Add these provider edges to its release dependency table.

```toml
[release_dependencies]
libEarthForge = ["libMathForge"]
Atlas = ["libEarthForge"]
```

| Policy | Action before integration and publication |
| --- | --- |
| required (default) | Run the gate and stop on failure or unverifiable evidence. |
| advisory | Run the gate and report failures or unavailable consumers without blocking. |
| deferred | Record that qualification is outstanding. Do not run it now. |
| ignored | Record the explicit exclusion. Do not run it. |

Invalid registry configuration always blocks planning. Only required and
advisory consumers need execution settings. Each receives the same verified
producer bundle. Transitive consumers need their other prerequisites in
the pinned image. Forge never builds or releases an intermediate product
on behalf of the producer.

Map `candidate_run` and `candidate_digest` to string dispatch inputs alongside
the existing publication inputs. The product workflow must supply identical
payloads and forward both inputs into `publish-artifacts.yml`. The digest is
Forge's canonical SHA-256 fingerprint of the ordered payload records,
distinct from the provider ZIP digest. The reusable workflow independently
checks the source run and payloads before preparing metadata and publishing.
Existing contracts without this section retain their previous inputs.

Repeat the same release command after an interruption. Forge rechecks
consumer heads and the producer archive. Signed checkpoints preserve passes
only for identical revisions, payloads, workflow definitions, execution
environment and policy. Failed required gates can be retried without
repeating earlier passes. The publication-only path enforces the same gates.

## Release session display

Use `forge-release release --version VERSION` or choose the release action
in the dashboard. Both keep the same session through prerequisite reviews,
approval, qualification, integration and hosted recovery. Review the exact
revision and operation before confirming. Authorization never comes from
a displayed stage. Interrupting a watch leaves the hosted run alone.

Elapsed time accumulates across prompts and resumed invocations with the
same release binding, excluding time between invocations. Current stages
are observed again on resume. The dashboard shows the last saved activity
and next action. JSON release results include a `session` object with
elapsed seconds, stage states and durations, activity and recommended
action. JSON and redirected input retain explicit authorization.

### Reading downstream progress

Press **D** on the release dashboard to see the dependency graph. Each
consumer lists affected parents, direct or transitive impact, policy and
the observed result. Saved results are historical until the release engine
rechecks the plan. The live view prioritizes running consumers and blockers
on narrow screens. Progress counts evaluated required and advisory gates.
Deferred and ignored consumers are listed separately from that count.
Cached passes come from verified checkpoints. Advisory failures remain
visible even when the release succeeds.

JSON exposes the same observations under `session.consumers`, including
revision, parents (`via`), policy, status (`state`), elapsed seconds and
reuse. Resolve a required failure before repeating the release command.
