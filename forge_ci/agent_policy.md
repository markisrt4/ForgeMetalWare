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
