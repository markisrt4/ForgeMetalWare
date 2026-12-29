# Python development

## Python consumer configuration

Use the repository's pinned published Forge CI distribution and verified bootstrap.
Follow [centralized onboarding](centralized-ci.md) for installation and pinning.
Private candidate artifacts are for release qualification, not routine consumer setup.
Do not install from a moving branch.

For an existing legacy-policy repository, the following is a minimal example.
For new enrolled projects use the mandatory policy in [configuration](configuration.md).

```toml
schema_version = 1
language = "python"
doxygen_root = "src/example"

[environment]
termux_no_deps = true

[documentation]
doxygen_generate = true
doxygen_version = "1.15.0"
doxygen_config = "Doxyfile"
```

The environment and documentation tables are optional. On Termux, the
termux_no_deps policy installs the editable project without resolving
dependencies and runs pip check afterward. Install native and quality
dependencies separately before setup. This policy does not create or delete
virtual environments or install operating-system packages.

Activate the repository's existing quality environment, install the pinned
Forge CI wheel, then run:

```sh
forge-ci setup --extra quality
forge-ci check
forge-ci types
forge-ci test -- -k example
forge-ci docs
forge-ci docs-build
forge-ci validate
forge-ci build
```

Setup always provisions the managed quality tools. An explicit `--extra quality`
also selects the project's `quality` extra when declared. Otherwise it requests
the tools with base dependencies. Other project extras must be declared.
Omit explicit selections to use `[consumer] extras`. Run `forge --version`,
`forge-ci --version` or `forge-release --version` to identify the active CLI.

## Incremental validation

Use `forge-ci types -- path/to/package` for focused mypy checks. Targets
must exist inside the repository; forwarded options are not supported.
The configured policy and platform-specific mypy flags remain active.
Without targets, `forge-ci types` checks the configured default scope.
Focused checks do not replace `forge-ci validate`.

Use `forge-ci types-report` to count explicit TOML mypy file targets.
This is an entry-point inventory, not proof of strict typing coverage.
Imported modules and per-module overrides are not measured. Configurations
with competing INI files or discovery exclusions are rejected.

For multiple production directories, configure:

```toml
[quality]
module_roots = ["src", "controllers"]
module_size = "advisory"
max_module_lines = 500
module_exceptions = "forge-ci-exceptions.toml"
```

Roots must exist, be repository-relative and not overlap. With
`module_roots`, exception keys are repository-relative. Existing
`module_root` configurations retain source-root-relative exception keys.
Do not configure both root options.

Module size defaults to an advisory at 500 physical lines. Set
`quality.module_size` to `"required"` for enforcement or `"disabled"` to skip
the size check. Set `max_module_lines` to a positive warning threshold with
`module_size = "advisory"`. Legacy custom caps remain mandatory when the mode
is omitted. The older `module_review` boolean still selects advisory (true)
or required (false). Use one selector. Complexity checks remain independent.
Keep cohesive modules together and avoid artificial compression.



## GUI regression testing

Opt in to isolated GUI tests in the repository's Forge CI TOML configuration:

```toml
[testing.gui]
backend = "xvfb"
width = 1280
height = 720
depth = 24
```

On Debian/Ubuntu (including GitHub Actions), install the runtime dependencies:

```sh
sudo apt-get install xvfb xauth x11-utils
```

On Termux, enable the X11 repository and check availability of Xvfb,
xauth and xdpyinfo for the installed distribution. Missing dependencies
fail the test stage rather than falling back to the desktop.

Run `forge-ci test` or `forge-ci validate` normally. Each pytest stage
receives its own authenticated virtual display. Tk, Qt and GTK can use
the X11 backend without opening windows on the active desktop.

Use `backend = "interactive"` only for deliberate desktop testing.
Use `backend = "none"` to remove inherited display access without
starting a server. Omitting the GUI section preserves existing behavior
and does not require Xvfb. This is environment isolation, not a security
sandbox for untrusted test code. Native GPU and hardware validation
remain separate.
