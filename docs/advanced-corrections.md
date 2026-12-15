# Advanced Ruff corrections

Standalone Python `forge-ci fix` applies ordinary corrections without running
the complete test suite. Use `forge-ci quality --check` for read-only quality
validation or `forge-ci fix --push` for validated publication.

The initial advanced review interface is read-only:

```sh
forge-ci fix --advanced
forge-ci fix --advanced --dry-run
forge-ci fix --advanced --rule TRY004
```

Repeat `--rule` to select multiple Ruff rules. Without rule selection, the
repository's configured Ruff rules are used. Diagnostics are printed and
submitted to the existing clipboard transport when available.

TRY004 can produce a source-preserving candidate, but changing exception types
requires review of callers and handlers. Other advanced rules currently receive
review or manual classifications only. No advanced edits are applied. Combining
advanced review with publication is not supported.

Exit codes: zero for no violations, one for reported violations, two for an
execution or diagnostic parsing failure.

This interface is not yet a complete automatic advanced correction engine.
