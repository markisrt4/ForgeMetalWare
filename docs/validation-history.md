# Validation history

Use `forge-ci quality --check --quiet` to suppress dashboard and summary
stdout. Errors on stderr remain visible. Use `forge-clipboard --json` for
branch-local execution and issue timelines, or `--history` for retained reports.
Raw historical reports remain snapshots even after resolution. The issues
array groups multiline diagnostics and deduplicates them per adapter, invocation, configuration and
stage. Only a passing rerun of that gate closes an issue. Changing arguments
can leave older issues open. Clear all three views with `forge-clipboard --clear`.
Keep exports private. Termux native transfers above 240000 bytes are refused.

CMake checks enabled C and C++ drivers during fresh configuration, including
default selection, toolchain flags and sanitizer linking. The configure timeout
is 180 seconds. For trusted host builds set `FORGE_NATIVE_RUN_PROBE=1`
to test runtime startup. Set CMAKE_SYSTEM_NAME in cross toolchains so CMake
detects cross compilation and skips execution. Link diagnostics are in
CMakeFiles. For missing Clang UBSan archives on Ubuntu install the matching
libclang-rt package, for example libclang-rt-18-dev for LLVM 18.

Ruff source excerpts and hints stay with their rule. Mypy and compiler notes
stay with the primary error. Pytest uses failure summary identities when
available. Unrecognized output is retained as a bounded block. Older line
records remain until a matching passing run or expiry. Use
`forge-clipboard --active --summary` to inspect open issues. Passing runs
do not overwrite the system clipboard. Archived snapshots remain available
through --last, --history and --json.

## Termux cache reuse at e045139

Maintainer observations on Python 3.14.10 from one pair of local runs.
The first `forge-ci test --explain-plan` completed serial pytest in 101.97 s
and saved success. The preview reported a hit. The next invocation reused
pytest and still checked dependency revisions. Wall time fell from 102.721 s
to 0.407 s. This measures reuse on unchanged inputs only.

Quick validation also saved and reused mypy. Both runs skipped pytest and
reported Ruff I001 in forge_ci/stage_cache.py. Package building accounted
for 3.19 s of the second run's 3.7 s. Release certification remains pending.
