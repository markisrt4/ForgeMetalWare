# Development and validation

Work on the existing approved branch. The maintainer authorizes validation and releases.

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

For noninteractive local or remote command diagnostics, prefer
`forge-clipboard --run COMMAND ARG...` (including `ssh HOST 'bash -s'`
with a heredoc). It streams combined output, retains a temporary log,
copies after completion and preserves the command exit status. Keep
interactive TUI operations outside this capture mode.

For C++ use PascalCase interface names ending in If, snake_case _if.hpp
headers and _if.cpp implementations. Keep concrete classes in separate
.hpp and .cpp files without the If suffix. Preserve C naming conventions.
<!-- BEGIN FORGE-CI MANAGED POLICY -->
<!-- revision: 6 sha256: 7f622de440e6050adc0478ff33d67119b79c7e0d3bfc43d0b3330130cb6a8d47 -->
## Forge CI development policy

Define completion criteria and stay within approved scope. Inspect existing
implementations first and reuse available capabilities. Complete cohesive
batches, review the changes and batch related corrections before requesting
user validation. Separate release blockers from optional improvements.
Defer unrelated work, cosmetic changes and speculative refactoring.

### Contributor quality and evidence

Apply ORC's Law: inspect, reuse, extend; commonize before specializing.
Before proposing changes, inspect the existing repository instructions,
implementation, relevant branches, quality configuration and actual
dependency interfaces. Use observed environment evidence for commands;
do not assume executable locations, versions or available capabilities.

Before committing Python changes, review production code and tests against
the repository's Ruff and strict mypy policies, including formatting, imports,
annotations, optional values and dependency types. For native changes,
respect configured formatting, static analysis, naming and compiler policies.
Preserve architectural boundaries. Do not weaken gates or introduce
suppressions merely to make a change pass.

Review the complete diff and branch revision before authorized publication.
Keep related implementation and regression tests together. Verify the pushed
revision and changes afterward. When execution is unavailable, perform a
source-level compliance review and explicitly identify unexecuted checks.
Do not represent inspection as successful tool execution.

Own and consolidate corrections to contributor-introduced defects. Correct
them directly within authorized scope when possible rather than transferring
mechanical cleanup to the maintainer. Avoid overwriting external edits or
requesting repeated full qualification for isolated corrections. Preserve
maintainer ownership of independent acceptance and release qualification.

Do not invoke Codex, escalate thinking effort, merge, publish releases or
dispatch hosted CI without maintainer authorization. Use TMPDIR for temporary
artifacts rather than HOME.

### Mandatory Forge-first execution

Use Forge DevCore as the authoritative interface for supported repository
maintenance, automatic corrections, environment provisioning, quality
validation, qualification and release orchestration.

Do not substitute direct tool invocations, custom scripts or manual
orchestration when equivalent Forge functionality exists.

Prefer automatic safe corrections during authorized development validation.
Reserve read-only validation for explicit review, exact-revision qualification
and certification requirements.

Exceptions are permitted only when:

- Forge does not provide the required capability.
- An existing Forge capability is defective or blocked.
- Isolated diagnostics are necessary to investigate a failure.
- The maintainer explicitly requests an alternative.

Explain the exception, limit its scope and return to Forge-managed execution
as soon as practical. Record missing or defective capabilities as improvement
opportunities rather than establishing permanent workarounds.

This policy does not grant execution or publication authorization. Preserve
maintainer ownership of validation, qualification and release decisions.
Use plain git push for authorized routine publication of development commits;
do not invoke full qualification solely to push changes.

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
checks with the profile and revision.
Never certify a dirty checkout. Keep original receipts immutable. Forge may
derive authenticated local qualification for an identical Git tree only after
verifying the original signature, repository, policy, tooling, environment,
platform, profile, stage results and original expiry. Preserve both revisions
and require fresh qualification on any mismatch. Hosted gates, approvals and
publication remain bound to the exact revision.
<!-- END FORGE-CI MANAGED POLICY -->
