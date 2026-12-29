# Native development

## Native C and C++ validation

Install CMake 3.24 or newer, a C/C++ compiler, clang-format, clang-tidy,
and CTest. Install Doxygen and Graphviz when native documentation is enabled.
The hosted native workflow provisions these tools on Ubuntu.

For a CMake-based C++ repository, configure:

```toml
schema_version = 1
language = "cpp"

[native]
source_roots = ["src", "include", "tests"]

[native.build]
source_directory = "."
directory = "build/forge-ci"
configuration = "Debug"
compiler = "gcc"
jobs = 2
warnings_as_errors = true

[native.matrix]
compilers = ["gcc", "clang"]
configurations = ["Debug", "Release"]
sanitizers = ["none", "undefined"]

[native.documentation]
config = "Doxyfile"
```

Use existing source directories and a repository-local .clang-format file.
The optional build source_directory selects a repository-relative CMake project
(default: repository root). Build output must not contain the source directory.
The matrix and documentation tables are optional. Use language = "c" for C,
or language = "mixed" to combine native and Python validation in one repository.
Mixed projects retain their Python configuration alongside the native table.
Centralized mixed provisioning currently supports the standard library setup;
applications requiring custom dependency provisioning need separate integration.

```sh
forge-ci doctor
forge-ci check
forge-ci build
forge-ci types
forge-ci test
forge-ci docs
forge-ci validate
```

Native types runs clang-tidy using the compilation database. Native test runs
CTest and rejects an empty test suite. Native format and fix explicitly modify
source formatting; automatic native correction publication is not supported.
The central workflow validates an exact revision on a hosted runner without
consumer write credentials.

Full native validation remains mandatory even for documentation-only changes.
The incremental classifier is preparatory infrastructure, not authorization
to skip compilation or tests. Reduced native gates require a trusted baseline
and explicit build-dependency eligibility in a future release.


See [native testing](native-testing.md) for test registration, selection and worker allocation.
