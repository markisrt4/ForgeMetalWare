# Terminal reporting

Install the optional terminal extra with `python -m pip install -e '.[terminal]'`.
Interactive terminals use Rich when available. CI, redirected output and terminals
without Rich retain ordinary streaming output. Use `--plain` or `--verbose`
to request streaming output.

Full subprocess logs remain separate from the live display. Failed and advisory
stages are retained in the Git worktree metadata directory in a SQLite database.
Native output streams from a separate log reader.

## Reading execution progress

Stage completion counts terminal outcomes, including skipped and cancelled
stages. Check the overall result and exit code for success. Nested operations
can overlap, so their times need not add up to the wall time. The retained
report includes stage durations, completion counts and measured operations.

```sh
python -m forge_ci.performance_report --last
python -m forge_ci.performance_report --last --json
```

An allocation shows the scheduler's limit. Analysis assignments come from
the executor threads. A pytest worker result describes a completed call.
Compilation counters come from build output. An indeterminate bar means
there is no measured percentage. Cache misses and bypasses are separate.
Narrow displays abbreviate sampled CPU, available memory, resident memory
and temperature. If the display cannot start, output streams directly.

## Clipboard operations

- `forge-clipboard`: copy active diagnostics from an interactive terminal.
- `forge-clipboard --active --summary` prints open issues even with redirected input.
- `forge-clipboard --last`: copy the latest retained report.
- `forge-clipboard --status`: count retained reports.
- `forge-clipboard --clear`: clear reports for the current branch.
- `forge-clipboard --summary`: print open issues in an interactive terminal.
- `forge-clipboard --full < logfile`: copy an explicit log without filtering.

Reports are retained for up to 30 days, with pruning on insertion. Storage is
limited to 100 reports per worktree and approximately 256 KiB per report.
Identical report payloads are deduplicated and their timestamps refreshed.
Reports are not automatically marked resolved by unrelated successful runs.
Full execution logs remain the authoritative source for truncated reports.

The store is local and may contain sensitive build diagnostics. Do not publish
its contents without review. Forge Audit private findings are not integrated
with this store.

## Local synchronization and workflow reports

From a trusted checkout with the quality environment activated, run
`forge-ci validate --sync` to fetch and fast-forward the existing branch
before validation. The command refuses dirty checkouts, missing remote
branches, divergent history and revision mismatches. It never automatically
stashes or resets changes. Use `forge-ci validate --no-fix` for
uncommitted work. Forge CI itself includes a configuration for its existing
lint, format, strict typing, unit test and package build checks.

Dispatch hosted validation with the [centralized CI instructions](centralized-ci.md).
Retrieve an existing run with
`forge-ci report --run RUN_ID --target-repo example-org/central-ci --clipboard`,
or monitor it with `forge-ci watch-ci RUN_ID --target-repo example-org/central-ci`.
The `report --dispatch` option dispatches the specialized validation workflow
and monitors the exact run it returns.
The `ci-logs` command uses the same concise reporting path. Reports preserve
failed-step context and deduplicate repeated diagnostics across jobs.

Set `FORGE_CLIPBOARD_DISABLED=1` to suppress clipboard delivery. Nested pytest
processes are also prevented from writing to the real clipboard. Local
validation accumulates stage output and copies failure diagnostics only after
completion. Clipboard transport success does not guarantee delivery on every
platform; retain the diagnostic log when delivery cannot be verified.

### Standalone VPS clipboard launcher

From a trusted Forge CI checkout with an existing quality environment, run
`bash scripts/install_clipboard_wrapper.sh`. This installs Forge CI in editable
mode and atomically replaces the user-local launcher in `~/.local/bin`.
Keep that directory on PATH. No virtual environment activation is required
for the launcher. Restart the Termux listener after updating its source.

Use `forge-clipboard --max-bytes 32768 --summary FILE` to preview a bounded
report. The flag overrides `FORGE_CLIPBOARD_MAX_BYTES` (default 131072,
minimum 1024). Clipboard transports may impose smaller limits. Oversized
reports prioritize revision, outcome, log path, errors and traceback lines.
Omission counts describe the report after summarization. `--json` emits
compact history with omitted record counts when truncated. Use
`forge-clipboard --full FILE` for unfiltered input subject to transport limits.

`forge-clipboard --probe` reports relay connectivity and advertised readback
support without changing the clipboard. Advertised support is not proof of
Android clipboard access. Use `forge-clipboard --full --verify FILE` to compare
actual readback bytes. Verification failure may occur after a successful write.
The relay accepts at most 1 MiB per request.
