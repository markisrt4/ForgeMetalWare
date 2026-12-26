# Consumer policy and source ownership

Forge CI resolves the consumer's owned inputs before applying the filters for
each managed validation tool. A Git consumer owns tracked regular files and
nonignored untracked regular files. Git submodules, nested Git repositories,
symbolic links, and configured ownership exclusions are not consumer inputs.

## Declare ownership boundaries

Add the following optional table to the consumer's `forge-ci.toml`:

```toml
[scope]
exclude = ["generated", "vendor", "fixtures/external"]
subsystems = ["components/renderer"]
```

Paths and patterns are relative to the consumer root. A matching directory
excludes all its descendants. Absolute paths and parent traversal are invalid.
Existing policies without this table continue to use default Git ownership.

An independently managed subsystem has its own `forge-ci.toml` and can be
validated from its own directory. Its parent must declare the subsystem boundary.
A nested Git checkout is already a separate consumer and does not need an
additional exclusion.

Use `forge-ci --display advanced check` or `forge-ci --explain-plan validate`
to inspect included paths and explicit exclusion reasons. Git-ignored
untracked files do not appear in Git's candidate inventory.

Ruff applies its configured discovery filters before mandatory isolated checks.
Mypy and pytest retain their tool-specific selection rules within the ownership
boundary. Imported typing dependencies remain available but are not managed
validation entry points by default. Native checks retain their tracked-source
requirement. Documentation links to existing external-owned Markdown files
are checked for target existence, not for anchors inside those files.

The scope controls Forge-managed validation and corrections, not arbitrary
project execution. CMake, CTest, package builds, Doxygen generation settings,
custom project hooks, and test code can explicitly reference other dependencies.
Independently managed native subsystems should have separate CMake source
directories and build/test definitions.

## Initialize and preflight

```bash
forge-ci init --dry-run
forge-ci init
forge-ci policy-preflight
```

The generator detects flat and `src/` Python layouts, C/C++ CMake projects,
and mixed repositories. Override ambiguous discovery with `--language`,
`--module-root` (repeatable), `--native-root` (repeatable), or
`--cmake-directory`.

Use `--project-profile application` for an application instead of the default
library profile. Application policy does not require a Python package build.
Native generation creates a minimal Doxyfile and LLVM-based clang-format
configuration only when absent.

For an existing policy:

```bash
forge-ci init --update --dry-run
forge-ci init --update
forge-ci policy-preflight
```

Updates add missing settings only. Existing values, comments, and custom
configuration files are retained. Explicitly invalid settings are reported
rather than replaced. The generator validates the proposed configuration before
writing it. Policy preflight does not install tools or run tests; qualifying the
quality environment and executing the required validation stages remain
separate steps.
