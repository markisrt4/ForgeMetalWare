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

Write focused regression tests. The maintainer owns validation, qualification
and release authorization. Run only checks the maintainer explicitly requests.
Report unexecuted checks and leave certification gates intact.

Prefer the native TUI for interactive Forge operations. Do not pipe interactive
Forge commands through tee. Use built-in diagnostic logs and forge-clipboard.
Never expose internal progress protocol messages in user-facing reports.
Use plain output for redirected or noninteractive execution.

### Local and hosted quality

Automatic safe corrections are enabled by default. Use `forge-ci fix` to retain
corrections without qualification. Use `forge-ci quality` to retain corrections
and qualify the result. Use `forge-ci quality --check` for read-only review.
Explicit autonomous transactions roll back failed qualification when safe.
Preserve external edits, managed source boundaries and independent subsystems.

Prefer cohesive modules. Size is advisory by default. Respect explicit gates
and avoid splitting or compressing code solely to satisfy line counts.

Use Quick or Smart for development and Full for review. Ready-for-review
pull requests and subsequent updates require one read-only Full run on the
exact head revision. Keep platform
provisioning separate. Use Release for certification and retain all required
platform gates. Apply the same repository severity settings locally and in CI.
Documentation completeness and annotation findings default to warnings.
Generation failures are errors. Report passed, failed, warned and skipped
checks with the profile and revision. Never reuse evidence for another commit
or certify a dirty checkout as a clean revision.
