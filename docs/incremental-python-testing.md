# Incremental Python testing in 0.13.0

Install the optional selector in the quality environment on Linux or Termux.
From the Forge checkout, use `python -m pip install -e '.[incremental,parallel]'`.
For consumers, enable provisioning with `forge-ci setup-tools` by adding the
following to the existing testing table in `forge-ci.toml`.

```toml
[testing]
incremental = true
always_run = ["tests/network/*", "*::test_subprocess"]
```

Local Quick now includes the configured pytest stage and still omits packaging
by default. Quick, Smart and ordinary `forge-ci test` automatically use
pytest-testmon 2.4.2 when installed. Forge pins the adapter to this version
because it uses testmon's selector and SQLite coverage index. Without it,
with plugin autoload disabled or with `incremental = false`, pytest runs fresh.
Existing explicit subset commands keep their scope. Full, Release, hosted
validation and publication bypass reuse. Existing release policies still apply.

```sh
forge-ci validate --profile quick
forge-ci validate --profile smart
forge-ci test --cache preview
forge-ci test --no-cache-results
forge-ci validate --cache clear
```

Preview shows input digests and candidate evidence. Actual selection requires
collection. Clear removes the checkout's stage evidence, including mypy.
Use `--force` or `--no-cache-results` for a fresh run. A fresh bypass also
withdraws earlier pytest evidence.

Testmon uses Python coverage and code fingerprints to select affected tests.
Forge collects every file and only permits reuse of previously passing nodes.
Changed test modules run again. Unknown sources, added or removed files,
shared fixtures, configuration, Git-visible data, native extensions, dependency
revisions, Python ABI, environment or command changes can force a fresh suite.
Mark tests that rely on ignored data, subprocesses, services or other inputs
outside Python coverage with `@pytest.mark.forge_always` or use case-sensitive
pytest node ID globs in `always_run`. Disable reuse if those dependencies are
unknown. Run Full for independent verification.

The checkout cache under `$XDG_CACHE_HOME/forge-ci/results-v2` (default
`~/.cache/forge-ci/results-v2`) contains paths, node IDs and testmon data.
Keep it private. Each run withdraws the previous manifest before starting
pytest and works in a temporary directory. Only complete success with stable
inputs and matching worker collections can publish evidence. Failure, worker
crash or interruption forces a fresh retry. Skipped nodes run again.

The pytest summary counts distinct nodes started (including skips), reused,
failed, skipped and invalidated (prior nodes not reused). Cache seconds measure
Forge bookkeeping. Elapsed seconds cover the pytest stage including testmon.
Use `--plain` for persistent terminal output.
