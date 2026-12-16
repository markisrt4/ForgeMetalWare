# Forge CI 0.11.1 stabilization

The bootstrap maintains a dedicated host runtime at
`~/.local/share/forge-ci/runtime`. Each repository retains its own
`.venv-quality` and pinned engine. Run the updated bootstrap to migrate
managed launchers. Existing unrelated commands are preserved.

Rich is a runtime dependency. Use `forge-ci sync-tools` to repair missing
or damaged tools. Interactive validation enables the dashboard unless plain,
verbose, quiet, live-test or hosted execution disables it.

Automatic validation clipboard modes are selected using
`FORGE_CLIPBOARD_MODE`: failures (default), summary, full or off.
Successful validation copies a summary by default. Full mode includes
successful output. Automatic reports redact recognizable credentials and
are bounded by `FORGE_CLIPBOARD_MAX_BYTES` (default 131072 bytes, subject
to transport limits). Redaction is not a guarantee of secret detection.
Do not share raw logs without reviewing them. Security audit findings
must not be submitted to the automatic validation clipboard.

On Termux, tool synchronization accepts only verified native legacy
AArch64 wheel tag discrepancies for supported packages. Other pip
dependency failures remain fatal.

Use the diagnostic log path printed after validation to inspect complete
output. Clipboard transport failure does not change validation status.

## Release verification

Before publication, verify host migration, interactive rendering, mixed
validation, clipboard failure handling, native package checks and full
regression on Termux and Debian. Certify downstream consumers separately.


## Dashboard presentation

Standard mode uses friendly stage names. Advanced mode preserves technical
stage names. Set a repository preference in forge-ci.toml:

```toml
[display]
mode = "advanced"
```

The command-line option `--display standard` or `--display advanced`
takes precedence over FORGE_CI_DISPLAY, then the repository preference.
The existing `--advanced` correction option is unchanged.
The dashboard reserves test progress space and adapts its activity panel
to terminal height. Full diagnostic logs retain technical stage identities.

## Final acceptance procedure

On each supported host (Debian development VM, Renegade ARM64 and Termux),
record the candidate commit, provision host prerequisites explicitly with
`bash scripts/provision_host.sh`, and run `forge-ci quality --check --no-cache-results`.
Verify the four public launchers resolve to the managed host commands and
that validation selects the repository-local quality interpreter. Use
`forge-clipboard --last --summary` to inspect the retained report and
`forge-clipboard --last` to request clipboard delivery. OSC52 transmission
alone does not establish receipt; verify by pasting on the receiving host.
Check dashboard visibility at narrow terminal sizes and after cancellation.

Publication and downstream certification are separate gates. Parallel pytest
execution and the ForgeMetalWare component transition are deferred to 0.12.0.
