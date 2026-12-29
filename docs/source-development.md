# Forge DevCore source development

From the checkout root on Linux or Termux, use the host Python (3.11 or
newer) with venv and pip available. On Termux install the platform Ruff
package first. No released Forge CI wheel or existing launcher is required.

```bash
python -m forge_ci.bootstrap
python -m forge_ci.bootstrap --run forge-ci doctor
python -m forge_ci.bootstrap --run forge-release contract
```

Bootstrap installs the build prerequisites from `pyproject.toml` into
`.venv-quality`, installs the checkout editable and runs the existing
`setup` project dependency reconciliation and baseline checks. The `--run`
launcher checks the local interpreter, distribution version, editable origin
and imported package paths before starting an isolated local module. It
does not provision or select a global executable. It leaves system pip and native packages
under platform control. Use the same command after moving or renaming the
checkout, especially when an old launcher cannot start. Explicit local
`setup` and `setup-tools` also recover a relocated source environment.
The old environment stays under the adjacent setup lock until qualification
succeeds and is restored on failure. Avoid editing shebangs or activation
scripts. Read-only commands reject stale paths and report the affected file,
recorded and expected paths, recovery command and diagnostic log. Temporary
logs respect `TMPDIR`. Retrieve saved diagnostics with `forge-clipboard --last`.


The installed package exposes `forge`, `forge-ci`, `forge-audit`, `forge-release` and `forge-clipboard`.
See [release contracts](release-contracts.md) for release authorization.

## Recover after switching versions

An editable installation can retain distribution metadata from the previous branch.
If Forge reports that the installed version differs from the checkout version,
run these commands from the trusted DevCore checkout:

```sh
.venv-quality/bin/python -m pip install --no-deps -e .
.venv-quality/bin/forge-ci setup
.venv-quality/bin/forge-ci doctor
```

The first command refreshes the editable installation without resolving dependencies.
Setup reconciles the project dependencies and provisioning baseline. Restart the
CLI after repair. Do not bypass the version check or manually edit package metadata.
For a missing or relocated environment use the bootstrap procedure above.
