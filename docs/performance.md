# Local execution and evidence

Warm Ninja and Unix Makefiles builds with matching toolchain stamps and an active CMake regeneration
rule let the build tool check declared configure dependencies. Use clean builds for
undeclared configure inputs. Local ccache defaults its base directory to the
checkout and checks compiler content. Mandatory matrices always configure fresh,
disable compiler caching and execute every variant. EQUIVALENT identifies a
local Termux alias with matching driver plans and variant settings.

Analysis schedules bounded batches, emits diagnostics in source order, and
collects ordinary failures across all batches. Interrupts cancel owned process
groups and prevent publication of new analysis results.

Each fingerprint pass reads file content independently. Smart native analysis
indexes compilation commands once per pass and reruns dependency resolution
before saving successes. Pytest evidence remains specific to the invocation.
Serial and xdist runs can differ in collection, fixture lifetime and worker
environment. Cross-allocation reuse remains disabled pending qualification.

Execution history adds `performance.observations` when available. Matrix
counts separate planned, executed, equivalent and failed variants. Configure
and build durations are wall seconds. Delegated configuration runs inside
the build. Analysis time includes fingerprint and verification time.
Hits, misses and bypasses partition the input files. Unstable results are
excluded from verified successes. Python records include allocation reasons,
mypy lookup and invalidation details, and pytest reuse and cache overhead.
These observations do not confer qualification credit.

For local regression work use `forge-ci test -- tests/test_cli.py
tests/test_incremental_pytest.py tests/test_native_quality.py`. The parallel
integration case compares actual allocations across runs and requires full
execution after a change. Native smoke tests share one compiled program per
pytest worker and exercise both exit codes through CTest.
