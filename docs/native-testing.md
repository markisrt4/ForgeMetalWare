# Native testing

CTest owns test registration, scheduling, fixture setup and cleanup, resource locks,
processor requests and timeouts. Forge builds each configured variant, reads the
CTest JSON v1 inventory, runs one CTest schedule and checks its JUnit inventory.
Existing CTest projects need no Google dependencies. CMake 3.24 or later and
its matching CTest support this workflow.

### Repository configuration

Keep the existing native source roots, build and matrix tables. Add only the
settings the project uses to forge-ci.toml.

```toml
[native.build]
jobs = 8
memory_mib = 512

[native.testing]
gtest = "system"
gmock = true
incremental = true
timeout = 300
memory_mib = 256
```

For C or C++ repositories, use `forge-ci setup-tools` to provision tools or
refresh a drifted baseline. Python and mixed projects use `forge-ci setup`
for project dependencies. Use `forge init --provision` to create the environment.

GoogleTest defaults to `off`. GoogleMock defaults to false. In system mode
`forge-ci setup-tools` in the selected quality environment checks pkg-config
before installing missing development dependencies through apt or Termux pkg.
Termux keeps its native packages. The hosted Ubuntu 24.04 native job requests
GoogleTest 1.14.0-1. Provide matching libraries in pinned offline OCI images.
On other distributions supply the system development packages before setup.
The compiler must be able to link the requested targets for each architecture
and sanitizer. Run `forge-ci doctor` to check the tools without installing them.

For project mode set `gtest = "project"` and supply the pinned GoogleTest
sources in the checkout or through the project's locked dependency manager.
Forge leaves dependency acquisition to the project. Define the GTest targets
at the top level by the end of configuration. The supplied module expects
a pinned tree under third_party/googletest. Copy
[ForgeTests.cmake](templates/native/ForgeTests.cmake) to the source root,
[example.cpp](templates/native/example.cpp) and optionally
[mock.cpp](templates/native/mock.cpp) into tests. Add these lines after
the C++ project declaration, omitting mock.cpp when GoogleMock is off.

```cmake
include(CTest)
include(ForgeTests.cmake)
if(BUILD_TESTING)
  forge_google_tests(unit_tests tests/example.cpp tests/mock.cpp)
endif()
```

Other frameworks can register ordinary CTest tests with `add_test`. Give each
test a unique name and use CTest labels for grouping across executables.

### Development

```sh
forge-ci test --list-tests
forge-ci test --test-name Arithmetic.Addition
forge-ci test --test-suite Arithmetic --test-label unit
forge-ci test --test-executable unit_tests --workers 2
forge-ci test --changed-tests
forge-ci validate --profile quick --test-label unit
forge-ci validate --profile smart --changed-tests --plain
```

Selectors intersect and match literally. Suite uses the GoogleTest filter or
the CTest name before the first dot. Executable accepts a basename or full path.
Forge includes prerequisites and fixtures. In mixed projects a targeted
standalone native command selects the native adapter. Validation keeps both.
Quick normally skips tests. Selecting tests or enabling incremental validation
opts into native execution. Smart uses all tests unless selected or incremental.

Incremental mode considers staged and unstaged changes against HEAD. It narrows
only tracked test translation units mapped to direct executables in a fresh
CMake File API reply. Production sources, headers, untracked inputs, clean trees,
unknown wrappers, dependencies, fixtures and ambiguous metadata trigger the
complete schedule. Ignore generated build directories in Git.

### Safe native formatting

Local standalone `forge-ci validate` uses the existing maintenance transaction.
With a tracked `forge-maintenance.toml`, its apply and publication settings
remain authoritative. Without that file, a clean C, C++ or mixed checkout
with tracked `forge-ci.toml` and `.clang-format` gets native formatting only.
Forge formats tracked files under the configured native roots in a disposable
checkout, then applies the patch and runs full read-only validation when files
changed. Failed validation rolls back the patch unless concurrent edits prevent
safe restoration. This default cannot install tools or publish changes.

Use `forge-ci validate --no-fix` for read-only validation of ongoing work.
Quick, explicit test selections, hosted validation, Release and exact-revision
qualification skip automatic corrections. See [maintenance policy](releases/0.12.5.md).

### Native worker allocation

`native.build.memory_mib` defaults to 512 per compiler worker and
`native.testing.memory_mib` defaults to 256 per CTest worker. Both accept
positive integers. Existing explicit budgets still apply. Forge subtracts
the controller reserve (512 MiB by default) before calculating worker counts.
For example, with 2048 MiB available, the memory limit allows three compiler
workers or six CTest workers.

Automatic allocation uses available capacity without a fixed worker count. Set `native.build.jobs`
as the fallback for all three workloads. Override it independently with
`native.build.analysis_jobs` or `native.testing.jobs`. Analysis reserves
`native.build.analysis_memory_mib` (1024 MiB by default) per process.
An explicit `--workers N` requests up to N workers
and respects the configured ceiling, CPU affinity, physical cores, quota, load
and memory limits. `--serial` requests one worker. Hot devices, memory pressure,
restricted workers, unknown available memory or missing usable mobile thermal
readings force serial execution. Termux uses the same native budgets as Linux.

Each native execution record includes `native_allocations` for the workloads
that ran. Each entry records the variant directory, workload, requested and
configured limits (null for automatic or unset), allocated workers, per-worker
and reserved MiB, capacity snapshot and limiting factors. The live log shows
the same decision. Analysis counts pending translation units after cache lookup.
CTest counts processor slots for selected enabled tests. Parallel children default
to one thread for common math libraries and one slot for nested CMake, CTest
and Forge invocations.

Linux x86-64 and ARM64 use native toolchains. Cross targets need a working
CTest emulator or launcher. Optional forge-platform adds telemetry. See
[performance settings](performance-0.12.8.md).

### Qualification and diagnostics

Full and Release clean and build every variant and require fresh execution
of every enabled case. Disabled entries are reported separately. Empty,
unavailable, skipped at runtime, incomplete or malformed mandatory results
fail qualification. Native and mixed qualification runs always refresh the
native test stage. Existing receipt authentication, revision checks and
documentation warning policy still apply.

Inspect forge-ci-tests.xml under each variant and the retained Forge log.
A missing test usually means BUILD_TESTING is off, a binary failed to build,
or discovery could not run on this host. Check the listed executable and
configuration. For timeouts, look for a per-test TIMEOUT property overriding
the configured CTest default. Use the printed full-log command or recover
the most recent diagnostic with the following command.

```sh
forge-clipboard --last
```
