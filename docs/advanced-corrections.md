# Advanced Ruff corrections

Standalone Python `forge-ci fix` applies ordinary corrections without running
the complete test suite. Use `forge-ci quality --check` for read-only quality
validation or `forge-ci fix --push` for validated publication.

```sh
forge-ci fix --advanced
forge-ci fix --advanced --dry-run
forge-ci fix --advanced --rule TRY004
forge-ci fix --advanced --push
```

Advanced application adds a selected Ruff safe-fix pass before ordinary
corrections. The default selection is TRY004, TRY300, TRY301 and SIM117.
Repeat `--rule` to select multiple rules for that additional pass.
Ordinary corrections still follow repository configuration.

Dry runs are read-only and use the repository's configured Ruff rules unless
rules are explicitly selected. Diagnostics are printed and submitted to the
existing clipboard transport when available. Dry-run exit codes are zero for
no violations, one for reported violations and two for execution or parsing
failure.

TRY004 and RET501 have source-preserving review candidates. Changing exception
types requires review of callers and handlers. Custom candidates are not
automatically applied. Other rules may remain unresolved if Ruff has no safe
fix. Advanced application is not a blanket unsafe-fix mode.

Publication requires full validation and rejects behind or diverged branches.
Ahead-only branches can publish validated commits even when no corrections
are needed. No force-push is used.
