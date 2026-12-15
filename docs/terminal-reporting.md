# Terminal reporting

Install the optional terminal extra with `python -m pip install -e '.[terminal]'`.
Interactive terminals use Rich when available. CI, redirected output and terminals
without Rich retain ordinary streaming output. Use `--plain` or `--verbose`
to request streaming output.

Full subprocess logs remain separate from the live display. Failed and advisory
stages are retained in the Git worktree metadata directory in a SQLite database.
Native stage output is currently displayed after each subprocess completes.

## Clipboard operations

- `forge-clipboard`: copy retained reports from an interactive terminal.
- `forge-clipboard --last`: copy the latest retained report.
- `forge-clipboard --status`: count retained reports.
- `forge-clipboard --clear`: clear reports for the current branch.
- `forge-clipboard --summary`: print retained reports in an interactive terminal.
- `forge-clipboard --full < logfile`: copy an explicit log without filtering.

Reports are retained for up to 30 days, with pruning on insertion. Storage is
limited to 100 reports per worktree and approximately 256 KiB per report.
Identical report payloads are deduplicated and their timestamps refreshed.
Reports are not automatically marked resolved by unrelated successful runs.
Full execution logs remain the authoritative source for truncated reports.

The store is local and may contain sensitive build diagnostics. Do not publish
its contents without review. Forge Audit private findings are not integrated
with this store.
