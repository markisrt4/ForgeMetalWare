# Release quality severity

The Release profile runs read-only style checks even when development formatting
is disabled. Formatting, general Ruff lint and C++ naming findings are warnings.
The isolated mandatory Ruff pass, type checks, tests, security and integrity
gates, tool errors and generation failures remain blocking.

For strict development checks, set these keys in `forge-ci.toml`.

```toml
[severity]
formatting = "error"
lint = "error"
naming = "error"
```

Without overrides, development retains `quality.formatting`, advisory general
lint and required native naming. Documentation and annotations retain their
own severity controls. Explicit complexity and module gates remain independent.

## Dispatch audit

- Python validation builds the Ruff plan in `forge_ci.cli`. The general pass
  precedes isolated mandatory lint. Only check mode can warn on formatting.
- Native and mixed validation report through `native_diagnostics`. Tool errors
  need a distinct outcome from completed checks with findings.
- Hosted validation includes direct Ruff invocations as well as the installed
  CLI and native container. Correction and publication checks must retain
  their postconditions. Fast changed-file checks are development checks.
- The Release profile bypasses the incremental stage cache. Signed local
  receipts and equivalent-tree reuse also need the effective severity policy
  and trusted tool versions. Hosted workflow evidence remains revision-bound.

## Hosted selection and receipts

Consumer branch workflows select Release for `release/*` and Full otherwise.
Manual self-quality review uses Release. Candidate packaging invokes Release
directly. Trusted workflow code reads tool versions from the engine checkout.
The draft PR autocorrection workflow keeps its independent pin because its
checkout contains proposed changes and cannot supply trusted installation code.

A new qualification binds the effective levels, allowed stage names and exit
codes, mandatory Ruff rules, module policy and tool pins. Existing local receipts
without that binding require fresh qualification. A warning never substitutes
for the isolated mandatory Ruff pass. An incompatible tree-equivalent receipt
also requires a fresh run.

## Release cache audit

| Path | Reuse decision |
| --- | --- |
| Local Release validation and local candidate packaging | Resolve the GitHub origin and require a clean checkout for automatic evidence selection. Run fresh when unavailable. |
| Release planning and execution | Read authenticated exact-revision receipts during planning. Only execution may derive a receipt from an authenticated matching tree. |
| Native and mixed consumers | Require the matching native build inputs and tool versions. Missing provenance and external SDK or compiler overrides require fresh execution. |
| Forced and diagnostic validation | `--force`, `--no-cache-results`, clean rebuilds and live test requests bypass receipt reuse. |
| Hosted candidate packaging | Keep independent runner verification with `--no-cache-results`. Wheel builds and installed-package checks always run. |
| Isolated consumer certification | Keep forced execution after installing the candidate artifact. Its wheel digest or SDK selection must be independently verified. |
| Fresh Release execution | Keep Python stage reuse, incremental test selection, native smart selection and documentation caches disabled. Development cache results cannot establish a release receipt. |

The qualification display distinguishes an exact hit, an equivalent-tree hit
and fresh execution. A failed or interrupted refresh blocks reuse without
overwriting the previous signed result. The parent rechecks the original
revision after the quality interpreter returns.
