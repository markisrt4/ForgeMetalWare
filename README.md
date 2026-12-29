# ForgeMetalWare

ForgeMetalWare is the development, validation, security audit and release management platform.
Its source repository is [markisrt4/forge-devcore](https://github.com/markisrt4/forge-devcore).
The independent public distribution repository remains [markisrt4/forge-ci-dist](https://github.com/markisrt4/forge-ci-dist).

See [Forge CI onboarding and dependency qualification](docs/releases/0.12.7.md).
See [Repository release contracts](docs/release-contracts.md) for local discovery and release policy.

Forge Core, Engine, CI, Audit, Release and Design retain their Python imports.
The Python distribution remains `forge-ci`. The `forge` command manages shared platform installations; `forge-ci` validates projects, `forge-audit` audits security, and `forge-release` manages releases. See the [shared installation and release guide](docs/releases/0.12.2.md)
for standalone setup, channel selection, migration and the release dashboard.

See [0.12.5 maintenance and evidence](docs/releases/0.12.5.md) and the [roadmap](docs/roadmap.md).

See [Consumer drift and migration](docs/releases/0.12.3.md) for the shared and locked contracts.

See [incremental Python testing](docs/incremental-python-testing.md) for Quick and Smart validation.

M.R. TechForge is one optional ecosystem profile.
See [Operate a centralized Forge CI repository](docs/centralized-ci.md) for local and hosted onboarding and optional VPS deployment.

See [Verify Python dependency revisions](docs/dependency-revisions.md) for declaration, installer, and runtime integration.


## Python consumer configuration

Install the validated wheel from the private package-release workflow using an
authorized GitHub account. Verify SHA256SUMS before installation. Pin the
artifact run and revision; do not install from a moving branch.

Create forge-ci.toml in the consumer repository:

```toml
schema_version = 1
language = "python"
doxygen_root = "src/example"

[environment]
termux_no_deps = true

[documentation]
doxygen_generate = true
doxygen_version = "1.15.0"
doxygen_config = "Doxyfile"
```

The environment and documentation tables are optional. On Termux, the
termux_no_deps policy installs the editable project without resolving
dependencies and runs pip check afterward. Install native and quality
dependencies separately before setup. This policy does not create or delete
virtual environments or install operating-system packages.

Activate the repository's existing quality environment, install the pinned
Forge CI wheel, then run:

```sh
forge-ci setup --extra quality
forge-ci check
forge-ci types
forge-ci test -- -k example
forge-ci docs
forge-ci docs-build
forge-ci validate
forge-ci build
```

Setup always provisions the managed quality tools. An explicit `--extra quality`
also selects the project's `quality` extra when declared. Otherwise it requests
the tools with base dependencies. Other project extras must be declared.
Omit explicit selections to use `[consumer] extras`. Run `forge --version`,
`forge-ci --version` or `forge-release --version` to identify the active CLI.

The v0.10.1 bootstrap makes `forge-ci` and `forge-clipboard` available in new
terminals. See [user-local CLI installation](docs/centralized-ci.md#install-cli-commands-for-future-terminals).

Use the native TUI in an interactive terminal. Run Forge directly without
piping it through tee. Use the diagnostic log and `forge-clipboard --last` to
review errors. Redirected output and `--plain` remain supported.

- `forge-ci fix` applies and retains safe corrections without qualification.
- `forge-ci quality` applies corrections and qualifies the result. A failing
  qualification returns failure and leaves the corrections available for review.
- `forge-ci quality --check` runs read-only validation.
- With a tracked maintenance policy, `--transactional` (alias `--autonomous`)
  requests isolated correction and qualification with rollback on failure.
  Existing managed `validate` and explicit publication retain transaction
  semantics. Use `--no-push` to suppress policy-authorized publication.
  Ordinary local fix and quality never auto-publish.

Interactive maintenance keeps setup, corrections, revalidation and authorized
publication on one dashboard. Revalidation refreshes existing stage results.
Use `--plain` for streaming text. Use `forge-clipboard --last` for the latest
report or `forge-clipboard --full < path/to/quality.log` for the original log.
Review raw output for secrets before sharing it.

Local `forge-ci validate`, `forge-ci types`, and `forge-ci test` runs reuse
successful mypy and pytest results when the checkout is clean and the revision,
environment, stage command, and platform match. The summary shows
`CACHED PASS` when a result is reused. Preflight checks still run.
Use `forge-ci validate --no-cache-results` for a fresh run, including when
checks depend on ignored files, external services, hardware, or mutable
editable dependencies. Hosted CI, publication, and commands with forwarded
arguments always run fresh.

Run `forge-ci test --live-tests` or `forge-ci validate --live-tests` on an
interactive terminal to see the current pytest test update in place. Failure
details and the final summary still print normally. Redirected output and
hosted CI keep the ordinary pytest output.

Recognized CI environments default to read-only quality. Explicit local
`forge-ci quality --push` uses the existing publication safeguards. Only run these commands on trusted checkouts; tests,
builds and dependency installation execute repository-controlled code.

The private release-candidate artifact is not a permanent package registry.
Consumer workflows must not expose private access credentials to untrusted
pull requests.

## Asynchronous agent validation

After pushing a meaningful implementation batch, an agent with a repository-scoped
credential can request full read-only validation of its exact commit. The VPS
endpoint returns a GitHub run receipt without waiting and reuses the receipt for
the same repository and SHA. Retrieve results later with
`forge-ci report --run RUN_ID --concise` or the GitHub connector.
See the [agent dispatch setup](infrastructure/deployment/agent-dispatch.md).

## Central validation and rollout

Use [centralized CI onboarding](docs/centralized-ci.md) to register a consumer
and validate an exact revision on GitHub-hosted Ubuntu. The specialized
pipeline in `.github/workflows/ruff-quality.yml` runs Ruff and static validation
on a self-hosted runner and runs typing, unit tests and applicable package
builds on hosted Ubuntu. Its aggregate gate requires all applicable checks.
Default and protected branches cannot receive automatic corrections.

Hosted Python jobs select concrete interpreter versions using the exact consumer
revision and the central runner policy. See the
[consumer certification guide](development/consumer-certification.md) for
compatibility rules and recovery of certification after successful publication.

Before retiring consumer workflows, verify an active same-repository PR:
safe correction reproduction, exact patch digest, non-force push, all applicable
validation jobs, and the Forge CI / validation status on the final PR head.
The hosted reporting job uses a repository-scoped GitHub App token with
commit-status write access. Configure the App in the
[central CI guide](docs/centralized-ci.md#commit-status-reporting). Keep existing
required checks until this verification succeeds.

Routine tests and builds belong on hosted Ubuntu, not developer devices.
Reserve local testing for hardware and targeted platform compatibility.


## Incremental validation

Use `forge-ci types -- path/to/package` for focused mypy checks. Targets
must exist inside the repository; forwarded options are not supported.
The configured policy and platform-specific mypy flags remain active.
Without targets, `forge-ci types` checks the configured default scope.
Focused checks do not replace `forge-ci validate`.

Use `forge-ci types-report` to count explicit TOML mypy file targets.
This is an entry-point inventory, not proof of strict typing coverage.
Imported modules and per-module overrides are not measured. Configurations
with competing INI files or discovery exclusions are rejected.

For multiple production directories, configure:

```toml
[quality]
module_roots = ["src", "controllers"]
module_size = "advisory"
max_module_lines = 500
module_exceptions = "forge-ci-exceptions.toml"
```

Roots must exist, be repository-relative and not overlap. With
`module_roots`, exception keys are repository-relative. Existing
`module_root` configurations retain source-root-relative exception keys.
Do not configure both root options.

Module size defaults to an advisory at 500 physical lines. Set
`quality.module_size` to `"required"` for enforcement or `"disabled"` to skip
the size check. Set `max_module_lines` to a positive warning threshold with
`module_size = "advisory"`. Legacy custom caps remain mandatory when the mode
is omitted. The older `module_review` boolean still selects advisory (true)
or required (false). Use one selector. Complexity checks remain independent.
Keep cohesive modules together and avoid artificial compression.


## Native C and C++ validation (0.10.0)

Install CMake 3.24 or newer, a C/C++ compiler, clang-format, clang-tidy,
and CTest. Install Doxygen and Graphviz when native documentation is enabled.
The hosted native workflow provisions these tools on Ubuntu.

For a CMake-based C++ repository, configure:

```toml
schema_version = 1
language = "cpp"

[native]
source_roots = ["src", "include", "tests"]

[native.build]
source_directory = "."
directory = "build/forge-ci"
configuration = "Debug"
compiler = "gcc"
jobs = 2
warnings_as_errors = true

[native.matrix]
compilers = ["gcc", "clang"]
configurations = ["Debug", "Release"]
sanitizers = ["none", "undefined"]

[native.documentation]
config = "Doxyfile"
```

Use existing source directories and a repository-local .clang-format file.
The optional build source_directory selects a repository-relative CMake project
(default: repository root). Build output must not contain the source directory.
The matrix and documentation tables are optional. Use language = "c" for C,
or language = "mixed" to combine native and Python validation in one repository.
Mixed projects retain their Python configuration alongside the native table.
Centralized mixed provisioning currently supports the standard library setup;
applications requiring custom dependency provisioning need separate integration.

```sh
forge-ci doctor
forge-ci check
forge-ci build
forge-ci types
forge-ci test
forge-ci docs
forge-ci validate
```

Native types runs clang-tidy using the compilation database. Native test runs
CTest and rejects an empty test suite. Native format and fix explicitly modify
source formatting; automatic native correction publication is not supported.
The central workflow validates an exact revision on a hosted runner without
consumer write credentials.

Full native validation remains mandatory even for documentation-only changes.
The incremental classifier is preparatory infrastructure, not authorization
to skip compilation or tests. Reduced native gates require a trusted baseline
and explicit build-dependency eligibility in a future release.

## How Forge CI evaluates code

Both language families use the same quality interface. The following
comparison shows the full validation objectives, not a fixed execution order.

| Quality objective | Python | C / C++ |
| --- | --- | --- |
| Formatting | Ruff format --check | clang-format --dry-run --Werror |
| Static analysis | Ruff check, strict mypy | Compiler diagnostics, clang-tidy |
| Build | Python package build (libraries) | CMake, GCC or Clang |
| Unit tests | pytest | CTest |
| Documentation | Configured documentation validators, Doxygen | Optional Doxygen validation |
| Additional policy | Configured architecture and module-size checks | Compiler/configuration/sanitizer matrix |
| Result | Aggregate required checks | Aggregate required variants and checks |

<p class="forge-diagram-legend">Arrows show validation order. The language decision selects the Python or native stages.</p>

```mermaid
flowchart TB
    A["Exact revision + forge-ci.toml"] --> B{"Language"}
    subgraph PY["Python"]
        direction TB
        P1["Ruff: lint and format"] --> P2["mypy: types"]
        P2 --> P3["pytest: tests"]
        P3 --> P4["Package build if required"]
        P4 --> P5["Configured documentation and policy"]
    end
    subgraph CPP["C / C++"]
        direction TB
        C1["clang-format: format"] --> C2["CMake + compiler: build"]
        C2 --> C3["clang-tidy: analysis"]
        C3 --> C4["CTest: tests"]
        C4 --> C5["Optional Doxygen"]
    end
    B --> PY
    B --> CPP
    PY --> G["Aggregate required results"]
    CPP --> G
    G --> R["PASS or FAIL"]
```

<div class="mermaid-legend">
Legend: rectangles are quality stages; diamond is language selection;
arrows show conceptual progression. Mixed projects require both paths.
Python stage order is policy-dependent; hosted Python jobs may run in parallel.
Native build, analysis and tests repeat for each configured variant.
</div>

### Python validation sequence

```mermaid
sequenceDiagram
    participant U as Developer / CI
    participant F as Forge CI
    participant T as Python tools
    U->>F: validate
    F->>F: Read policy and construct stage plan
    opt Strict policy
        F->>T: Check dependencies
        T-->>F: Result
    end
    loop Configured stages
        F->>T: Ruff / mypy / pytest / build / docs
        T-->>F: Exit status
    end
    F-->>U: Validation result
```

### Native validation sequence

```mermaid
sequenceDiagram
    participant U as Developer / CI
    participant F as Forge CI
    participant T as Native tools
    U->>F: validate
    F->>F: Read native policy and expand matrix
    F->>T: clang-format check
    T-->>F: Result
    loop Each variant, if formatting passes
        F->>T: CMake configure and build
        T-->>F: Result and compilation database
        opt Build passed
            F->>T: clang-tidy
            T-->>F: Result
            opt Analysis passed
                F->>T: CTest
                T-->>F: Result
            end
        end
    end
    opt Matrix passed and documentation configured
        F->>T: Doxygen validation
        T-->>F: Result
    end
    F-->>U: Aggregate validation result
```

### Centralized execution

```mermaid
sequenceDiagram
    participant D as Dispatch
    participant F as Forge CI authorization
    participant V as VPS
    participant H as Hosted Ubuntu
    D->>F: Repository, branch, expected SHA
    F->>F: Authorize and verify revision / language
    alt Python
        F->>V: Static quality checks
        V-->>F: Result
        F->>H: Required hosted validation jobs
        H-->>F: Results
    else C / C++ or mixed
        F->>H: Native workflow at exact SHA
        H->>H: Provision tools and isolated environment
        H->>H: Validate native or mixed policy
        H-->>F: Result
    end
    F->>F: Aggregate required results
    F-->>D: Gate result
```

These sequences summarize read-only full validation. Failed prerequisites
prevent dependent stages from running. Publication of Python corrections is a
separate authorized path. Native correction publication is disabled.
Centralized native consumer runtime verification remains pending.

## Local synchronization and workflow reports

From a trusted checkout with the quality environment activated, run
`forge-ci validate --sync` to fetch and fast-forward the existing branch
before validation. The command refuses dirty checkouts, missing remote
branches, divergent history and revision mismatches. It never automatically
stashes or resets changes. Use `forge-ci validate --no-fix` for
uncommitted work. Forge CI itself includes a configuration for its existing
lint, format, strict typing, unit test and package build checks.

Dispatch hosted validation with the [centralized CI instructions](docs/centralized-ci.md).
Retrieve an existing run with
`forge-ci report --run RUN_ID --target-repo example-org/central-ci --clipboard`,
or monitor it with `forge-ci watch-ci RUN_ID --target-repo example-org/central-ci`.
The `report --dispatch` option dispatches the specialized validation workflow
and monitors the exact run it returns.
The `ci-logs` command uses the same concise reporting path. Reports preserve
failed-step context and deduplicate repeated diagnostics across jobs.

Set `FORGE_CLIPBOARD_DISABLED=1` to suppress clipboard delivery. Nested pytest
processes are also prevented from writing to the real clipboard. Local
validation accumulates stage output and copies failure diagnostics only after
completion. Clipboard transport success does not guarantee delivery on every
platform; retain the diagnostic log when delivery cannot be verified.

### Standalone VPS clipboard launcher

From a trusted Forge CI checkout with an existing quality environment, run
`bash scripts/install_clipboard_wrapper.sh`. This installs Forge CI in editable
mode and atomically replaces the user-local launcher in `~/.local/bin`.
Keep that directory on PATH. No virtual environment activation is required
for the launcher. Restart the Termux listener after updating its source.

Use `forge-clipboard --max-bytes 32768 --summary FILE` to preview a bounded
report. The flag overrides `FORGE_CLIPBOARD_MAX_BYTES` (default 131072,
minimum 1024). Clipboard transports may impose smaller limits. Oversized
reports prioritize revision, outcome, log path, errors and traceback lines.
Omission counts describe the report after summarization. `--json` emits
compact history with omitted record counts when truncated. Use
`forge-clipboard --full FILE` for unfiltered input subject to transport limits.

`forge-clipboard --probe` reports relay connectivity and advertised readback
support without changing the clipboard. Advertised support is not proof of
Android clipboard access. Use `forge-clipboard --full --verify FILE` to compare
actual readback bytes. Verification failure may occur after a successful write.
The relay accepts at most 1 MiB per request.


## Validation trigger policy

The trusted repository registry controls automatic push validation. For an enabled
repository, default-branch pushes are enabled by default and feature pushes are
disabled by default. Override with `default_branch_push` and `feature_push`
boolean keys in the repository entry. Automatic validation is read-only.
Explicit agent dispatch additionally requires `agent_dispatch = true` and an
allowed `agent_branches` entry. Manual correction publication remains a separate
explicit operation with its existing branch protections.

During authorized development, run `forge-ci fix --push` from a clean checkout
to validate and publish safe corrections when policy permits publication.
Managed transactions reject `--include-existing`. Omit `--push` to retain
local fixes without qualification. Hosted certification never applies corrections.

### Local quality lint severity

Full CLI quality validation treats unresolved safe Ruff corrections and advisory
lint findings as warnings. An isolated mandatory lint pass checks E9, F821,
F822 and F823. Tool execution errors, formatting failures and mandatory
lint findings remain blocking. Standalone `forge-ci check` remains strict.
Warning-only full validation returns zero and reports PASSED WITH WARNINGS.

Quality validation persists its full diagnostic log by default. Automatic clipboard
reports include repository identity, the validation summary, the log location,
and failed-stage output. Warning details are included when no stage failed. Explicit `persist_logs = false`
continues to disable persistence. Clipboard delivery does not affect gate status.

## forge-devcore source development

From the checkout root on Linux or Termux, use the host Python (3.11 or
newer) with venv and pip available. On Termux install the platform Ruff
package first. No released Forge CI wheel or existing launcher is required.

```bash
python -m forge_ci.bootstrap
python -m forge_ci.bootstrap --run forge-ci doctor
python -m forge_ci.bootstrap --run forge-release contract
```

Bootstrap installs the build prerequisites from `pyproject.toml` into
`.venv-quality`, installs the checkout editable and runs the existing
`setup` project dependency reconciliation and baseline checks. The `--run`
launcher checks the local interpreter, distribution version, editable origin
and imported package paths before starting an isolated local module. It
does not provision or select a global executable. It leaves system pip and native packages
under platform control. Use the same command after moving or renaming the
checkout, especially when an old launcher cannot start. Explicit local
`setup` and `setup-tools` also recover a relocated source environment.
The old environment stays under the adjacent setup lock until qualification
succeeds and is restored on failure. Avoid editing shebangs or activation
scripts. Read-only commands reject stale paths and report the affected file,
recorded and expected paths, recovery command and diagnostic log. Temporary
logs respect `TMPDIR`. Retrieve saved diagnostics with `forge-clipboard --last`.


The installed package exposes `forge`, `forge-ci`, `forge-audit`, `forge-release` and `forge-clipboard`.
See the [0.11.0 candidate checklist](docs/releases/0.11.0.md) for validation,
privacy boundaries and release authorization. The published 0.10.4 assets
remain unchanged.

## GUI regression testing

Opt in to isolated GUI tests in the repository's Forge CI TOML configuration:

```toml
[testing.gui]
backend = "xvfb"
width = 1280
height = 720
depth = 24
```

On Debian/Ubuntu (including GitHub Actions), install the runtime dependencies:

```sh
sudo apt-get install xvfb xauth x11-utils
```

On Termux, enable the X11 repository and check availability of Xvfb,
xauth and xdpyinfo for the installed distribution. Missing dependencies
fail the test stage rather than falling back to the desktop.

Run `forge-ci test` or `forge-ci validate` normally. Each pytest stage
receives its own authenticated virtual display. Tk, Qt and GTK can use
the X11 backend without opening windows on the active desktop.

Use `backend = "interactive"` only for deliberate desktop testing.
Use `backend = "none"` to remove inherited display access without
starting a server. Omitting the GUI section preserves existing behavior
and does not require Xvfb. This is environment isolation, not a security
sandbox for untrusted test code. Native GPU and hardware validation
remain separate.
