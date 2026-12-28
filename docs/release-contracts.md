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
a product. Multiple matches require explicit selection. With no match,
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
`after-certification` as declarations only.

## Approval and scope

Use `forge-release preflight --profile acme` on a clean, pushed checkout
to inspect hosted eligibility and qualification evidence. Discovery validates
the declaration. It does not verify that declared publication or recovery
workflows implement their contracts. Independent product publication,
certification recovery and branch deletion are unavailable.

The contract digest covers normalized policy values. Comments, TOML key order,
artifact order and verification order do not affect it. Qualification order
is significant. The policy fingerprint also binds the selected ecosystem and
product policy. Exact approval includes both digests, product identity,
version, source and hosted target revisions. Changing a committed file also
changes the source revision, even when the normalized digest stays the same.
