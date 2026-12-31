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
