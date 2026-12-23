# Development and validation

Work on the existing approved branch. Fetch and fast-forward before testing.

Use a plain `git push` when publication is authorized. The automatic push
check is read-only and checks only the files changed in the push. Do not
run full suites, repository-wide quality gates, or dispatch or rerun full CI
unless the maintainer explicitly requests that execution. In particular,
`forge-ci quality`, `forge-ci validate`, and `forge-ci quality --push` can
run full validation and are not routine publication commands.

Run any explicitly requested checks in the target repository's quality
environment. Never use unsafe Ruff fixes. Report the pushed revision and
outstanding validation.

Diagnostic clipboard recovery commands must be printed on a standalone line,
without a label or prefix, ready to copy and execute directly.

For C++ use PascalCase interface names ending in If, snake_case _if.hpp
headers and _if.cpp implementations. Keep concrete classes in separate
.hpp and .cpp files without the If suffix. Preserve C naming conventions.
<!-- BEGIN FORGE-CI MANAGED POLICY -->
<!-- revision: 2 sha256: 3f3cf5f8a122c11ca5ed7e39963bcb3c23497cfc009d1e96a1319d3b3f832b98 -->
## Forge CI development policy

Define completion criteria and stay within approved scope. Inspect existing
implementations first and reuse available capabilities. Complete cohesive
batches, review the changes and batch related corrections before requesting
user validation. Separate release blockers from optional improvements.
Defer unrelated work, cosmetic changes and speculative refactoring.

### Risk-based validation

Classify checks as required, recommended or deferred. Use the highest
applicable risk and retain all required release certification gates.

| Change | Validation |
| --- | --- |
| Documentation or comments | Review unless executable contracts change |
| Formatting or routine logging | Consolidated checks |
| Local implementation | Targeted unit tests |
| Feature implementation | Affected subsystem tests |
| Shared interfaces or dependencies | Affected consumer validation |
| Native ABI or architecture | Comprehensive affected-platform qualification |
| Release or major integration | Full required quality validation |

Use incremental checks, caching and dependency-aware selection when available.
Avoid repeating checks when relevant inputs are unchanged. Report what ran
and what remains. Never claim unexecuted validation passed.

### Limited Codex usage

Conserve tokens and execution time for implementation. Focus source inspection,
avoid repeated repository-wide scans and unnecessary rereading of unchanged
files. Keep commentary, reasoning summaries and reports concise. Avoid repeated
confirmation for routine decisions within scope.

Add regression tests and run only minimal targeted checks essential for
correctness. Unless explicitly requested, skip full quality suites, large
native builds, extensive tests and repeated validation cycles. Avoid unnecessary
provisioning or rebuilding of SDKs, containers and dependencies.

Leave comprehensive validation to the user. Consolidate requests into one
local command or sequence per batch. Support Linux and Termux where applicable.
Use Bash with tee and preserve the validation exit status. Keep temporary
artifacts and logs under `${TMPDIR:-/tmp}`. Use forge-clipboard for bounded
diagnostics when available without masking failures.

### Local and hosted quality

Use Quick or Smart for development and Full for review. Ready-for-review
pull requests and subsequent updates require one read-only Full run of
`forge-ci quality --check --plain` on the exact head revision. Keep platform
provisioning separate. Use Release for certification and retain all required
platform gates. Apply the same repository severity settings locally and in CI.
Documentation completeness and annotation findings default to warnings.
Generation failures are errors. Report passed, failed, warned and skipped
checks with the profile and revision. Never reuse evidence for another commit
or certify a dirty checkout as a clean revision.
<!-- END FORGE-CI MANAGED POLICY -->
