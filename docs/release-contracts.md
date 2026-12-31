# Repository release contracts

Run `forge-release contract` or `forge-release contract --json` from the Git
root. Both read the local GitHub origin, named branch, HEAD, version metadata
and profile without contacting GitHub, writing evidence or approving a release.
The target revision is the cached `origin/<target>` commit if present, otherwise
`null`. Only hosted preflight verifies the current target.

The engine distribution and installed Forge DevCore version describe the
tool. The repository, candidate version, tag and source revision describe the
product. The existing DevCore distribution uses `builtin:devcore/v1` with its
configured qualification gates, immutable package workflow, synchronized
consumer pins and certification recovery. A local file cannot replace that
adapter. Quality-only projects need no release contract.

## Select an ecosystem

An explicit `--profile NAME` takes precedence over `FORGE_PROFILE`. Without
either, discovery matches the exact distribution or a named repository under
the profile owner. Organization discovery and ownership alone never enroll
a product. Ambiguous headless matches require an explicit override. With no match,
standalone mode can still inspect a local contract.

For example, save this profile as
`${XDG_CONFIG_HOME:-$HOME/.config}/forgemetalware/profiles/acme.toml`.

```toml
name = "Acme"
provider = "github"
owner = "acme"
distribution = "acme/engine"

[repositories.widget]
branch = "main"
qualification = ["quality.yml"]
```

The product entry can constrain the target and require additional gates.
The distribution's own qualification list remains separate. Profile
selection grants no release approval.

## Product contract v1

Commit `forge-release.toml` at the product root. This example describes an
independent Python wheel.

```toml
schema_version = 1
repository = "acme/widget"
version = { path = "pyproject.toml", key = "project.version" }
tag = "widget-v{version}"
source_branches = ["release/{version}", "candidate"]
target = "main"
qualification = ["quality.yml"]
retirement = "keep"

[publication]
workflow = "publish.yml"
inputs = { revision = "expected_sha", request_id = "correlation", version = "release" }

[[artifacts]]
id = "wheel"
file = "widget-{version}-py3-none-any.whl"
verify = ["sha256", "revision"]

[certification]
workflow = "verify.yml"
job = "install"

[certification.inputs]
revision = "expected_sha"
version = "version"
publication_run = "publication_run_id"
release_id = "release_id"
provenance_sha256 = "provenance_sha256"
request_id = "correlation"

[recovery]
workflow = "recover.yml"
inputs = { original_run = "publication", request_id = "request", version = "version" }
```

For a native SDK, use `version = { path = "VERSION" }` with a stable
`major.minor.patch` string. Give each platform its own artifact table and
filename, such as `widget-{version}-linux.tar.gz`. IDs and expanded filenames
must be unique ignoring case. Both verification checks are mandatory.

Only `{version}` substitution is supported. Paths are relative regular files
without symlinks. Workflows are filenames under `.github/workflows`. Input
keys name Forge values and map to distinct workflow input names. Publication
requires `revision` and `request_id` and also accepts `version`, `publish` and
`hosted_candidate`. Recovery requires the three shown values and also accepts
`retry_run`, `revision` and `certification_only`. Independent certification
and recovery use separate workflows. The optional `[downstream]` table requires
a `registry` file and a `job`. Retirement accepts `keep` or
`after-certification` as retirement policies.

Independent certification input mappings are optional for legacy publication-only
contracts. When declared, all six roles shown above are required, with distinct
provider input names. Run and release IDs may use string or number inputs;
other certification inputs must be strings. The workflow must accept dispatch,
be registered on the default branch, contain the declared job and use the
correlated run name `Forge certification / ${{ inputs.correlation }}`
(substitute the mapped request input name). The provenance digest identifies
the verified publication manifest, not a newly built artifact.

## Approval and scope

Use `forge-release preflight --profile acme` on a clean, pushed checkout
to inspect hosted eligibility and qualification evidence. Discovery validates
the declaration. It does not verify that declared publication or recovery
workflows implement their contracts. See [independent publication](independent-publication.md) for the separate
publication-only operation. Use the full release operation to certify and reconcile an independent product.

The contract digest covers normalized policy values. Comments, TOML key order,
artifact order and verification order do not affect it. Qualification order
is significant. The policy fingerprint also binds the selected ecosystem and
product policy. Exact approval includes both digests, product identity,
version, source and hosted target revisions. Changing a committed file also
changes the source revision, even when the normalized digest stays the same.

## Hosted planning in 0.12.9

Run `forge-release preflight --json` at the clean repository root after
pushing the candidate. The source commit must contain the contract, canonical
metadata, any downstream registry and a valid `forge-ci.toml`. The language
selects the existing Python, native or combined release gates. Every product
gate required by the profile must appear in the contract. A missing gate
blocks planning until the contract includes it.

Preflight reads GitHub identity, push permission, branch heads, fast-forward
eligibility, tags, releases and active workflow definitions. It checks the
publication and recovery dispatch schemas, required inputs, certification job
and any synchronization job. Configure optional synchronization with a Forge
schema 1 registry containing enrolled release targets, pin layouts and any
dependency ordering. DevCore also checks its actor variable, consumer pin
layouts and revisions, packaging workflow and prior publication reservations.
The authenticated account needs read access to these resources.

The report separates mandatory workflows from current qualification evidence.
It reports authenticated local results and successful, running or missing
hosted gates for the exact revision. Missing gates need a compatible dispatch
interface. Planning creates no submission reservation and changes no refs.
Workflow structure cannot establish that artifacts will be published correctly,
that credentials will work inside the runner or that certification will pass.
The existing hosted checks remain mandatory.

The `steps` list separates workflow readiness from execution. Legacy contracts
without certification mappings remain planning-only for full release.
`publication_supported` allows publication of already integrated products.
`certification_ready` reports workflow compatibility. Full execution also
requires the publication interface, enrollment and qualification. Independent
downstream synchronization remains unsupported.

DevCore retains its existing execution adapter. Review the exact proposal for
`release`, `prepare-release` or `integrate` before approving interactively or
supplying the matching `--approve` token. Approval binds the operation, profile,
policy, product, tag, revisions, workflow IDs and definition blobs, artifact
checks, certification, recovery and downstream requirements. A change requires
a fresh review. After integration the only expected ref transition is the
approved target advancing to the candidate SHA. Existing authenticated gates,
correlation IDs, durable submissions and publication recovery remain in use.

## Independent lifecycle and recovery

Interactive release and dashboard sessions prefer a matching authenticated
session or compatible enrolled policy. Review any proposed alternative or
new local enrollment before trusting it. For separate enrollment, use
`forge-release configure-profile` from a clean checkout with committed
metadata. For scripted use, supply
`--profile NAME --distribution OWNER/ENGINE --json`, review the challenge
and repeat with its exact approval. This writes a new user profile only.
Existing profiles are never replaced. Headless discovery requires an explicit
override when multiple profiles match.

Run `forge-release release` on the eligible candidate. The operation checks
and reuses authenticated gates, monitors existing runs and dispatches missing
gates. Integration requires the target commit in the local Git history and
proof of ancestry. The GitHub HTTPS push uses the authenticated gh credential
helper and a lease on that exact target. Forge checks the approved HTTPS URL
directly, including Git push-only rewrite rules. No `forge-approved` remote
needs to be configured. If destination validation fails before integration,
keep the checkout, qualification key and execution store intact. Review the
Git URL rules and repeat release on the unchanged candidate. Forge rechecks
existing evidence and runs any missing gates. A moving target requires fresh
approval. Keep the source available through publication. The product workflow
must independently enforce its revision, permissions and immutable version.

Certification receives the verified publication run, release ID, manifest
digest, candidate version and SHA, and a fresh request ID. Its declared job
name must match the hosted job name exactly. Both job and workflow must pass.
Forge verifies the published bytes again before sealing the result. The
repository owns the job's installation and functional checks.

Reopen the dashboard or repeat `forge-release release` on the same candidate.
A recorded publication is observed before any new integration. Starting
certification separately after interruption can require fresh approval.
An uncertain request stays reserved. Inspect its original run instead of
rerunning it. Never discard the original local execution store or qualification
key to bypass a reservation. The dashboard displays signed historical
qualification separately from current checkout validity. Completion requires
the published tag, merged target and verified certification evidence.

## Source retirement

Mapped independent contracts default to `retirement = "after-certification"`.
Use `retirement = "keep"` to retain the branch. Legacy contracts retain their
explicit policy and DevCore keeps its source. Both local and remote cleanup
are enabled by default for retirement. To limit cleanup, add this table.

```toml
[cleanup]
local = false
remote = true
```

Automatic cleanup is covered by release approval. A checked-out source,
dirty tree, changed or protected ref, missing proof or unmerged commit blocks
cleanup. Forge never switches worktrees for you. A warning preserves the
verified release. Switch to the integrated target at the certified revision
and run `forge-release retire --dry-run`. Review `forge-release retire --apply`
and repeat it with the exact approval token. The local deletion compares
the old SHA and the remote deletion uses an explicit lease. Local and remote
updates are separate operations, so inspect both after an interruption.
