# Configuration reference

Forge CI reads repository-local `forge-ci.toml`. Keep it tracked in Git. Paths below are relative to the repository root unless noted. Use existing source directories and merge examples into existing tables rather than declaring a table twice.

This reference covers the core policy settings in the 0.12.10 foundation. Advanced provisioning, scope, worker scheduling and release contracts have separate references.

## Common settings

| Key | Default | Accepted values / purpose |
| --- | --- | --- |
| schema_version | Required | Integer 1 |
| language | Required | python, c, cpp, mixed |
| policy_version | 0 | 0 (legacy), 1 (mandatory policy) |
| profile | library | library or application; project type, not validation profile |
| display.mode | standard | standard or advanced |
| severity.documentation | warning | warning or error |
| severity.annotations | warning | warning or error |

Use policy version 1 for new enrolled projects. Release validation requires the mandatory policy for Python. Select Quick, Smart, Full or Release execution with the CLI `--profile` option, not the TOML project profile.

## Python example

```toml
schema_version = 1
policy_version = 1
language = "python"
profile = "library"

[quality]
module_roots = ["src"]
module_size = "advisory"

[documentation]
interface_contracts = true
markdown_links = true
mermaid_legends = true
mermaid_legend_class = "forge-diagram-legend"
```

The project needs pyproject.toml and its actual package and test configuration.

### Quality

| Key in quality | Default | Accepted values / purpose |
| --- | --- | --- |
| formatting | required | required, advisory, disabled |
| module_root | Unset | One source directory |
| module_roots | Unset | Nonempty list of nonoverlapping source directories; alternative to module_root |
| max_module_lines | 500 | Positive integer |
| module_size | advisory | advisory, required, disabled |
| module_review | Unset | Legacy boolean alternative to module_size |
| max_complexity | Unset | Positive integer; requires source roots |
| module_exceptions | Unset | Existing repository-local exceptions file |
| stages | Policy-dependent | Unique nonempty list of check, types, docs, size, test, build |
| architecture_checks | [] | Lists of script path under ci/ and optional arguments |

Legacy custom line limits without an explicit size mode are required gates. Mandatory policy requires all applicable stages; applications may omit build. Disabling module size does not disable complexity checks.

### Documentation

| Key in documentation | Default | Accepted values / purpose |
| --- | --- | --- |
| interface_contracts | false | Boolean; validate interface documentation |
| markdown_links | false | Boolean; validate Markdown links |
| mermaid_legends | false | Boolean; validate diagram legends |
| mermaid_legend_class | Unset | Required nonempty class when legends enabled |
| doxygen_docstrings | Unset | Boolean; use configured source roots |
| doxygen_generate | false | Boolean; enable docs-build |
| doxygen_version | Unset | Exact version; mandatory policy requires 1.15.0 |
| doxygen_config | Doxyfile | Existing repository-local file |

The top-level doxygen_root selects an existing directory for docstring validation and conflicts with doxygen_docstrings=false. Mandatory policy requires a documentation validator, Markdown links, Mermaid legends and the forge-diagram-legend class.

### Environment and diagnostics

| Key | Default | Accepted values / purpose |
| --- | --- | --- |
| environment.termux_no_deps | false | Boolean; skip dependency resolution on Termux |
| environment.constraints | Unset | Existing repository-local constraints file |
| diagnostics.persist_logs | true | Boolean |
| diagnostics.clipboard_on_failure | true | Boolean |
| diagnostics.retention_days | 30 | Nonnegative integer |

Mandatory policy requires standard diagnostic retention and both diagnostic booleans enabled. Consumer extras select declared project extras; see [Python development](python.md).

### Python tests

| Key in testing | Default | Accepted values / purpose |
| --- | --- | --- |
| incremental | true | Boolean; requires optional selector for reuse |
| always_run | [] | Nonempty string patterns matching pytest node IDs |
| discovery | default | default or colocated |
| timeout | 300 under mandatory policy | Nonnegative integer seconds |
| faulthandler_timeout | 30 under mandatory policy | Nonnegative integer seconds |
| local_timeout | Unset | Nonnegative integer seconds |
| verbose | true under mandatory policy | Boolean |

Mandatory policy fixes timeout, faulthandler_timeout and verbose to the values above. For parallel, exclusive, distribution, max_workers and worker_mib settings see [performance settings](performance-0.12.8.md). See [incremental testing](incremental-python-testing.md) for cache behavior.

The optional testing.gui table enables GUI isolation. Its backend defaults to xvfb (also interactive or none); width and height default to 1280 and 720 (integers 1 through 16384), depth defaults to 24 (8, 16, 24 or 32). Omitting the table leaves the display unchanged.

## Native example

```toml
schema_version = 1
policy_version = 1
language = "cpp"

[native]
source_roots = ["src", "include", "tests"]

[native.build]
compiler = "gcc"

[native.documentation]
config = "Doxyfile"
```

Use language c for C projects. Source roots must be real existing repository directories. Mandatory native policy requires native.documentation.config.

### Build

| Key in native.build | Default | Accepted values / purpose |
| --- | --- | --- |
| source_directory | . | Existing CMake source directory |
| directory | build/forge-ci | Real repository subdirectory; must not contain source directory |
| configuration | Debug | Debug, Release, RelWithDebInfo, MinSizeRel |
| compiler | default | default, gcc, clang |
| jobs | available capacity | Positive integer worker ceiling |
| analysis_jobs | build jobs | Positive worker ceiling for clang-tidy |
| analysis_memory_mib | 1024 | Positive MiB per clang-tidy process |
| memory_mib | 512 | Positive integer MiB per compiler worker |
| warnings_as_errors | true | Boolean |
| sanitizer | none | none, address, undefined, thread, address,undefined |

The optional native.matrix table accepts compilers, configurations and sanitizers as nonempty lists of unique values from the corresponding build choices. Forge expands their Cartesian product; omitted axes inherit build settings.

### Native testing

| Key in native.testing | Default | Accepted values / purpose |
| --- | --- | --- |
| gtest | off | off, system, project |
| gmock | false | Boolean; requires GoogleTest enabled |
| incremental | false | Boolean; opt into conservative test selection |
| timeout | See native testing guide for CTest timeout behavior | Positive integer seconds |
| jobs | build jobs | Positive worker ceiling for CTest |
| memory_mib | 256 | Positive integer MiB per test worker |

See [native testing](native-testing.md) for CMake integration, worker limits and qualification rules.

## Mixed projects

Set language to mixed and combine the Python and native tables above, with only one set of top-level keys. Both language adapters run; retain the Python project metadata and native CMake project. See [native development](native.md) for mixed provisioning limitations.

## Other policy files

- [Release contracts](release-contracts.md): forge-release.toml and ecosystem profiles.
- [Maintenance policy](releases/0.12.5.md): forge-maintenance.toml.
- [Consumer onboarding](centralized-ci.md): registry and provisioning.
- [Dependency revisions](dependency-revisions.md): pinned dependencies.

Use the installed CLI's help and `forge-ci policy-preflight` to check configuration before qualification. This is a manually maintained core reference, not a generated exhaustive schema.

## Consumer setup

Run `forge-ci --repo PATH consumer-setup` to provision the configured project
and execute its setup hooks. Use `consumer-setup --help` without a checkout.
Unsupported arguments exit with status 2 before setup. For a setup failure,
check the reported checkout, configuration, interpreter and hook output.

### Upgrading a locked consumer

Obtain the version and SHA256 of SHA256SUMS independently from the trusted
release publisher. Preview downloads and verifies the manifest, bootstrap
and wheel without executing them or changing the checkout.

```sh
forge-ci consumer upgrade --locked --version "$VERSION" --manifest-sha256 "$DIGEST" --dry-run
forge-ci consumer upgrade --locked --version "$VERSION" --manifest-sha256 "$DIGEST"
forge-ci consumer verify --locked
```

The distribution stays pinned. An optional `--distribution` must match.
Downgrades and replacement digests for an existing version are rejected.
Only the lock is atomically replaced. Keep the exclusive recovery copy
`ci/forge.lock.OLD_VERSION.bak` outside the commit. If recovery is needed,
review and restore the original bytes, verify the restored lock and rerun
setup. An existing backup must be reviewed and moved aside before retrying.
Regular sync and verification never upgrade pins.

### Bootstrap and host recovery

The verified bootstrap commits repository provisioning before installing the
user runtime or registering commands. A host failure returns nonzero and
leaves the qualified environment and its baseline in place. Resolve any
ownership conflict without replacing another tool's command. With the same
trusted distribution and manifest environment variables, retry only the host
phase from the verified bootstrap script.

```sh
bash bootstrap_quality.sh "$VERSION" "$PWD" --host-only
```

This requires the matching repository wheel and keeps newer host runtimes.
Set `FORGE_CI_REGISTER_COMMANDS=0` to skip host changes entirely.

### Dependency selection

Use `[consumer].extras` for the Python features to install and verify.
Set `extras = []` to request base dependencies only. For example, a
Python library declaring a `dev` extra can use the following settings.

```toml
[consumer]
extras = ["dev"]

[testing]
parallel = true
incremental = true
```

Standard Python and mixed libraries use the existing editable setup and
revision checks. Both Python setup modes provision the selected pytest
plugins and verify their versions. Packaging tools follow the build policy.
Termux uses the native package adapter for supported active dependencies.
There is no need to repeat these tools in project requirements. Keep
`[consumer.provision]` for custom requirements, constraints, Termux overrides
or checkout import checks. Applications keep their own installation steps.
Native-only consumers use native setup and the configured GoogleTest policy
without requiring Python project metadata.

Shared platform provisioning and new locked installers use consumer setup.
The verified bootstrap accepts `--consumer` for the complete transaction
starting with 0.12.11. A plain installer invocation retains tool-only mode.
Existing managed wrappers are preserved. Review any wrapper drift separately
with `forge-ci consumer diff --locked` before adopting the new templates.

The hosted provisioning action retains the registry-approved custom installer
and independently checks dependency revisions with the trusted engine.
Explicit registry extras supplement consumer selections. Legacy defaults
select declared dev and quality groups when no consumer selection exists.
Custom installers may use requirements files instead of those groups.
`install-project: 'false'` skips project installation and revision checks
while retaining bootstrap verification and pip checks.

## Provisioning receipts and execution configuration

Starting with 0.12.11, the environment baseline and editable-install check
use the same versioned provisioning fingerprint. On upgrade, refresh older
baselines once through the setup command used for that checkout. Use
`forge-ci consumer-setup` for configured consumers, `forge-ci setup` with
the original extras for direct Python installs, or `forge-ci setup-tools`
for tool-only environments. Verification never rewrites a legacy receipt.
An old or mismatched receipt cannot authorize reuse.

Changing pytest distribution, worker memory, worker count, display mode or
diagnostics does not require provisioning. Invalid configuration still fails
validation. Enabling parallel or incremental testing can change the required
plugins. The receipt also covers configured and installed extras, packaging
and native tool requirements, setup commands, constraints, dependency files,
interpreter, installed distribution metadata and tool versions. Extra order
and TOML comments in `forge-ci.toml` do not affect the provisioning plan.

Stage-cache keys and incremental pytest contexts retain the complete
`forge-ci.toml` content. Release evidence independently binds the exact
policy files, revision and portable environment fingerprint. A matching
local provisioning receipt alone cannot authorize cached or release results.

## Console exit inventory

All commands use 0 for success and argparse uses 2 for usage errors.
Quality warnings can succeed. The internal documentation reporter uses 3
for explicit warnings. Interruption uses 130 where handled.

| Entry point | Other outcomes |
| --- | --- |
| forge | 2 for management errors, delegated command status otherwise |
| forge-ci | 1 for failed checks, 2 for setup or input errors, delegated tool statuses |
| forge-optimize | 1 when check requires changes, 2 for errors |
| forge-release | 1 for failed operations or declined approval, 2 for errors, pending, unknown or conflicting states |
| forge-audit | 1 for findings, 2 for incomplete scans, maximum across repositories |
| forge-audit-provision | 2 for setup errors, otherwise provisioner status |
| forge-clipboard | 1 for clipboard errors, --run preserves child status including 128 + signal, 126 for launch errors and 127 for missing commands |

CLI and live quality summaries include a reason and recommended action.
Execution history retains the numeric status alongside these fields.
Capture diagnostics go to stderr. A failed copy never replaces a child status.

### Hosted DevCore distribution

The existing package workflow checks the closed candidate inventory and
REVISION before processing checksums. Private and public publication share
`development/publish_distribution.sh`, with separate credentials and target
rules. Both copies require exactly one wheel, bootstrap script and SHA256SUMS,
matching provider digests and byte-for-byte downloads. Failed inventory
reads stop publication. Existing releases are verified without replacement.

Use the original authorized actor and a fresh approved dispatch for eligible
operations. For a completed publication followed by a certification failure,
use `forge-release resume-certification --version X.Y.Z --run PACKAGE_RUN_ID`.
Forge selects the original profile when authenticated release evidence
matches one installed profile. If several match, choose one in the terminal
or pass `--profile NAME`. Noninteractive recovery stops on ambiguity.
An override must match the recorded release identity. For older releases
without a signed profile binding, Forge uses configured distribution
profiles for the requested repository. Profile selection grants no approval.

Recovery checks the successful publication job and both inventories
before certification. Only a confirmed latest failed
recovery permits `--retry-run`. Preserve all published assets.

If a recovery dispatch loses its response, repeat the original
`resume-certification` command. Forge reconciles the signed authorization,
tenant and SQLite reservation against the exact run title and engine revision.
Missing hosted evidence stays pending. Conflicting evidence stops recovery.
An existing request can be observed again without authorizing another write.
