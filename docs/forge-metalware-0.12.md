# ForgeMetalWare 0.12.0 development handoff

The development branch starts at 391ab2e on main. No publication, rename or downstream removal is included. The quality installer remains pinned to the published 0.11.1 until a replacement is available. The candidate package version is 0.12.0.

## Local controls

Use a dedicated quality environment with the repository tool pins. Install the optional extras with `python -m pip install -e '.[parallel,metrics]'`. The runtime package remains forge-ci. Offline environments need a wheelhouse containing the selected extras and their transitive dependencies. No new installer requirement applies to serial consumers.

| Command | Scope |
|---|---|
| `forge-ci validate --profile quick` | Local validation skips tests and Python packaging |
| `forge-ci validate --profile quick --with-build` | Include the configured Python build while skipping tests |
| `forge-ci validate --profile smart --explain-plan` | Default local validation with eligible stage reuse |
| `forge-ci validate --profile full` | Fresh configured validation requiring a test stage |
| `forge-ci validate --profile release` | Fresh validation requiring the strict Python policy. Does not authorize publication |
| `forge-ci validate --skip-tests` | Local development only |
| `forge-ci test --changed-tests` | Changed test modules against HEAD, including untracked files. Shared changes, source changes and deletions fall back to complete discovery |
| `forge-ci test --serial --force` | Fresh foreground test run without Forge worker allocation |
| `forge-ci test --cache preview` | Show the current pytest key, component digests and evidence availability without running validation or recording a pass |
| `forge-ci validate --cache inspect` | List local evidence filenames |
| `forge-ci validate --cache clear` | Remove only this checkout's v2 stage records |
| `forge-ci doctor --check-ssh --remote origin` | Explicit noninteractive Git read probe for resolved SSH destinations |
| `forge-ci pr --status` | Check existing PR head against HEAD and report check states |
| `forge-ci metrics --ecosystem --duplicates --json` | Inventory existing sibling checkouts using repositories.toml |
| `forge-ci metrics --ecosystem --compare previous.json` | Compare common repositories using compatible counting policies |
| `python -m forge_design --output dist/design` | Create a new standalone archive and checksum. Existing files are protected |

Python configuration example for an independently reviewed parallel-safe suite

```toml
[testing]
parallel = true
max_workers = 4
worker_mib = 768
distribution = "loadscope"
exclusive = []
```

Use load, loadscope, loadfile or worksteal. Keep shared services, ports, devices, GUI and non-isolated fixtures serial. A nonempty exclusive list serializes the entire invocation. The list does not acquire interprocess locks. Missing xdist, unsupported platforms, low memory, live output and configured GUI also constrain allocation. Do not configure competing xdist options through pytest addopts. No serial retry masks parallel failures.

Workers share a capacity calculation with CMake and CTest. The memory estimate reserves 512 MiB for the controller. Timing observations are separate from validation evidence. Automatic allocation can select fewer workers after at least two observations per compared allocation when median duration improves by over five percent. Samples expire after 14 days. Counts are bounded by current capacity. History is local and may reflect a different revision.

Under [quality], formatting accepts required (compatibility default), advisory and disabled. Explicit format remains available. max_complexity enables the Ruff C901 gate for module roots. Module size defaults to advisory. Set module_size to required, advisory or disabled. Legacy module_review and custom caps remain supported. Source selection does not claim full dependency coverage.

## Termux and mobile operation

The Forge repository now opts into loadfile with capacity-based scheduling. Other repositories still declare compatibility themselves. The mobile budget reserves 512 MiB and at least 768 MiB per worker. A two-worker run therefore requires at least 2048 MiB available. Affinity, load, CPU quota, memory pressure, nested execution and historical timings can further constrain allocation. A peak thermal reading of 85000 millidegrees Celsius or higher keeps execution serial. Missing telemetry is distinct from a confirmed cool device. The peak_zone field reports the thermal zone and sensor type. Thermal zones can report non-CPU sensors. The budget is evaluated at launch.

Use `forge-ci test --cache preview --workers 2 --explain-plan` to inspect the decision without running tests. A worker request cannot override a safety limit. Use `--serial` for a serial baseline. The Quick profile keeps native compilation where analysis requires it. Smart, Full and Release retain their configured builds. The independent `--skip-tests` option retains packaging.

A successful interactive Git fetch may still require a passphrase. Doctor inspects up to 128 bytes of regular default identity files to recognize encryption headers. It skips symlinks and reports only counts. An empty agent and an encrypted key can explain a noninteractive rejection. Load the intended identity interactively with ssh-add if appropriate. Doctor never loads keys or changes SSH settings. Header detection does not establish which identity a host selects.

## Metrics coverage

Classification version 4 includes extensionless scripts, container recipes, more source languages and explicit asset, deployment and documentation categories. Recreate a baseline before comparing with version 4. Prior reports remain historical evidence. Use `forge-ci metrics --ecosystem --explain` for unresolved paths or `--json` for reason, unclassified, unknown_extensions and omission_reasons per repository. An empty source count, unsupported lexer, non-UTF-8 source, omitted file or unknown type keeps the affected record partial.

Local relative symlinks are recorded as aliases only when the target was independently inventoried as a regular file. Links are never followed for measurement. Signing material contributes only its filename and category to the inventory fingerprint.

When a registered checkout lives elsewhere, use `forge-ci metrics --ecosystem --checkout OpenRoadCode=../my-checkout`. The mapping identifies an existing local working tree. Confirm its identity before using the totals. No repository is cloned or switched. Paths in metrics reports may include local untracked filenames. Review the report before sharing.

## Trust boundaries

Stage reuse covers local pytest and mypy only. Git-visible file contents, modes, platform, installed distributions, execution environment except selected volatile SSH and prompt bookkeeping fields, Forge implementation, command and timeout participate. Writes require matching before and after inputs. Retention is seven days and at most 128 records per checkout. Symlinks and submodules disable reuse. Ignored runtime data, remote services and mutable external dependencies are outside this snapshot. Use --no-cache-results or --force where those inputs matter. Hosted, publication and complete profiles bypass local evidence. A local PASS is never sufficient to publish.

Passive SSH diagnosis checks the client, socket, identity count, default files and Keychain availability without evaluating SSH configuration. Active probes use standard OpenSSH configuration, strict host checks, no prompts, no host key updates and a bounded Git read. Custom Git SSH commands are indeterminate. Readability does not establish write permission. Provision explicitly via scripts/provision_host.sh --ssh or --keychain. No keys, shell initialization or agents are installed by validation.

## Ownership and compatibility

| Component | Responsibility and compatibility |
|---|---|
| forge_core | Host limits, authentication, diagnostics, process control and persistence |
| forge_ci_engine | Worker allocation, history, input hashing, selection and documentation engines |
| forge_ci | Existing CLI, validation policy, metrics, adapters, registry, reporting and stage cache interface |
| forge_release | Candidate authorization and consumer monitoring. Retain forge_ci.release and the isolated development entry point |
| forge_audit | Security and private reports remain isolated |
| forge_design | Schema 1 JSON, CSS, Python and C header distribution, separately versioned 0.1.0 |

Preserve forge-ci, forge-release, forge-audit, forge-audit-provision, forge-clipboard, package imports, TOML schema, historical artifact names and checksum bindings. Design colors derive from the existing blue, green, amber and orange application accents. Terminal status names remain unchanged. Pin the independent ZIP digest before extracting and compare the manifest hashes for each payload.

## Evidence and pending work

GitHub release v0.11.1 points to a8375b63354f79845dca4c5eb28f4297d6f68347. Release run 49900423910 succeeded with seven historical consumer successes. Run 49900744475 failed on an unknown isolated runner label. The label is now declared. Its hosted result remains unverified. The earlier historical sample included 19 successful self-maintenance runs, median 90 seconds. OpenRoadCode run 49902142386 took 232 seconds including a 157-second unit job.

Before the maintainer reserved testing, a synthetic 24-case wait workload took 5.211 seconds serial and 3.164 and 3.030 seconds with two workers. A separate synthetic cold/warm pair took 3.281 and 0.195 seconds. These were development observations before later changes. They do not measure consumer speedups. Earlier focused CLI, release and cache tests reported 38 passes after matching the toolchain pins. No final branch validation is claimed.

Pending owner validation includes strict typing and lint, package and offline installation, cache invalidation, parallel coverage, worker crashes and interruption, native OCI and Termux, SSH acceptance, fork isolation, read-only PR evidence and fresh downstream certification. Remaining engineering includes resource-group locking, per-test telemetry, broader dependency selection, effective SSH identity matching, trusted hosted evidence reuse, automatic PR retesting, fuller metrics coverage and downstream consolidation. Individual-test caches, visual history, additional design adapters and separate Python distributions remain deferred.

Track MAR-95 dispatch, MAR-126 GUI, MAR-100 native, MAR-109 dependency policy and MAR-104 onboarding. Preserve completed MAR-89 and MAR-128 history. No Linear completion or new issue is recorded.

### Fixed Android hardware trip readings

With `FORGE_FIXED_THERMAL_READING` unset, Forge recognizes one mobile device pattern.
The only positive CPU hardware trip readings must be `cpu-hw-trip-0` and `cpu-hw-trip-1`,
both exactly 105000 m°C. Each cluster must also have a separate `cpu-0-N-N` or `cpu-1-N-N`
reading from 10°C up to but excluding 85°C. This is a heuristic based on a single snapshot.
Other positive readings still count. Missing positive readings on mobile force serial execution.
Use `FORGE_FIXED_THERMAL_READING=off` to count all positive readings.
An explicit list replaces automatic detection. The plan labels each exclusion as auto or manual.

If a device consistently reports a known fixed trip threshold, preview a local exception with
`FORGE_FIXED_THERMAL_READING=cpu-hw-trip-0:105000 forge-ci test --cache preview --workers 2 --explain-plan`.
For multiple confirmed fixed channels, separate exact matches with commas, for example
`FORGE_FIXED_THERMAL_READING=cpu-hw-trip-0:105000,cpu-hw-trip-1:105000`.
Each distinct entry matches at most one mobile zone by numbered cpu-hw-trip type and exact
temperature in millidegrees Celsius. Wildcards are unsupported.
The preview reports excluded_trip and the hottest remaining zone. A changed reading on the same channel
is considered again. Other sensor types remain active even at the same temperature. If exclusion leaves
no readings the scheduler stays serial. This affects Forge worker allocation only. It makes no changes to
Android thermal controls. Unset the variable to restore automatic recognition.

### Live progress on Termux

The interactive dashboard uses the alternate screen on Android and Termux. Rich redraws four
times per second, with immediate updates for stage changes and cancellation. Short or narrow
terminals show a compact summary. Use `--plain` for streaming output in scrollback.
Display changes do not alter the diagnostic log or the selected pytest command.
