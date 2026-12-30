# Developer guide

Start with [getting started](getting-started.md) and the [command quick reference](commands.md).

- [Configuration reference](configuration.md)
- [Python development](python.md)
- [Native development](native.md)
- [Native testing](native-testing.md)
- [Incremental Python testing](incremental-python-testing.md)
- [Terminal reporting](terminal-reporting.md)
- [Consumer operations](consumer-operations.md)
- [Validation architecture](validation-architecture.md)
- [Forge DevCore source development](source-development.md)

## Everyday validation

The bootstrap makes `forge-ci` and `forge-clipboard` available in new
terminals. See [user-local CLI installation](centralized-ci.md#install-cli-commands-for-future-terminals).

Use the native TUI in an interactive terminal. Run Forge directly without
piping it through tee. Use the diagnostic log and `forge-clipboard --last` to
review errors. Redirected output and `--plain` remain supported.

- `forge-ci fix` applies and retains safe corrections without qualification.
- `forge-ci quality` applies corrections and qualifies the result. A failing
  qualification returns failure and leaves the corrections available for review.
- `forge-ci quality --check` runs read-only validation.
- With a tracked maintenance policy, `--transactional` (alias `--autonomous`)
  requests isolated correction and qualification with rollback on failure.
  Existing managed `validate` and explicit publication retain transaction
  semantics. Use `--no-push` to suppress policy-authorized publication.
  Ordinary local fix and quality never auto-publish.
- On a clean checkout with tracked maintenance policy granting both application
  and publication, `forge-ci quality --push` applies safe corrections, verifies
  the candidate read-only, then commits and pushes the verified tree. After a
  failed push, rerun the same command. A retry without new changes requires
  the matching validation receipt and fresh full qualification.
- Hosted self-correction runs only for the configured actor on eligible pushes
  to `main` and `feature/**`. Release certification and manual verification
  remain read-only. A commit marked `[skip ci]` skips push-triggered correction.

Interactive maintenance keeps setup, corrections, revalidation and authorized
publication on one dashboard. Revalidation refreshes existing stage results.
Use `--plain` for streaming text. Use `forge-clipboard --last` for the latest
report or `forge-clipboard --full < path/to/quality.log` for the original log.
Review raw output for secrets before sharing it.

Local `forge-ci validate`, `forge-ci types`, and `forge-ci test` runs reuse
successful mypy and pytest results when the checkout is clean and the revision,
environment, stage command, and platform match. The summary shows
`CACHED PASS` when a result is reused. Preflight checks still run.
Use `forge-ci validate --no-cache-results` for a fresh run, including when
checks depend on ignored files, external services, hardware, or mutable
editable dependencies. Hosted CI, publication, and commands with forwarded
arguments always run fresh.

Run `forge-ci test --live-tests` or `forge-ci validate --live-tests` on an
interactive terminal to see the current pytest test update in place. Failure
details and the final summary still print normally. Redirected output and
hosted CI keep the ordinary pytest output.

Recognized CI environments default to read-only quality. Explicit local
`forge-ci quality --push` uses the existing publication safeguards. Only run these commands on trusted checkouts; tests,
builds and dependency installation execute repository-controlled code.

The private release-candidate artifact is not a permanent package registry.
Consumer workflows must not expose private access credentials to untrusted
pull requests.
