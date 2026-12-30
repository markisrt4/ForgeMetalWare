# Native documentation enforcement

Add a documentation table to the existing native configuration in forge-ci.toml.
Forge checks Git-tracked C and C++ files under the selected roots, including
working-tree edits. Add new headers to Git before checking them.

```toml
[native]
source_roots = ["include", "src"]

[native.documentation]
config = "Doxyfile"
profile = "development"
```

Both profiles enforce documentation for classes, functions, members, named
parameters and non-void results. Development excludes private declarations.
Release includes private declarations. The release validation profile always
selects release enforcement. Forge runs the XML inventory even when Doxygen
reports warnings. The CLI applies the existing `[severity]` policy. Set
`documentation = "error"` and `annotations = "error"` for a strict gate.
The CLI defaults both to `"warning"`. Opt-in CMake enforcement without
an explicit severity table uses `WARN_AS_ERROR = FAIL_ON_WARNINGS`.
Generator failures, unsafe inputs and unresolved `FORGE_DOC_REQUIRED`
markers always block validation.

```cpp
/** Return an indexed reading.
 * @param index Zero-based sample position.
 * @return Reading in volts.
 */
double reading(int index);
```

Use the project's Doxygen 1.15.0 toolchain. Run `forge-ci docs` to validate
without HTML or `forge-ci docs-build` to regenerate HTML in
`build/forge-ci/documentation/html`. Configured validation runs the same check.
Diagnostics include location, symbol and missing tags in the native stage log.
Fix all reported declarations and rerun. XML and warning logs are transient
under the build directory.

A successful validation stores a per-profile fingerprint of source paths and
contents, effective configuration, validator code and Doxygen identity.
Full and Release qualification, HTML builds, `--force`, `--no-cache-results`
and unknown input identities bypass reuse. Included configurations, external
filters, snippets and environment substitutions also bypass reuse.
Use `forge-ci docs --force` for external inputs such as documentation snippets.

## Optional CMake build gate

With Forge installed in the development interpreter, locate its module:

```sh
module=$(python -c 'from pathlib import Path; import forge_ci; print(Path(forge_ci.__file__).with_name("ForgeDocumentation.cmake"))')
cmake -S . -B build -DFORGE_DOC_MODULE="$module" -DPython3_EXECUTABLE="$(command -v python)"
cmake --build build
```

After defining your library target, add the following to the top-level
CMakeLists.txt (CMake 3.18 or newer). Replace my_library with your target.

```cmake
if(CMAKE_SOURCE_DIR STREQUAL PROJECT_SOURCE_DIR AND FORGE_DOC_MODULE)
  include("${FORGE_DOC_MODULE}")
  forge_enforce_documentation(my_library PROFILE release)
endif()
```

Omit PROFILE to use the TOML policy. The shared forge_documentation target
runs even when no compilation is needed. CMake release scope checks afresh.
It writes under the CMake binary directory. Leave the module unset for normal
consumer builds. Keep the include out of installed package configuration.
Neither Python nor Doxygen is a link or runtime dependency.

## Generate C++ documentation scaffolding

Run these from a C++ or mixed checkout with clang++ on PATH. The default
operation prints a unified diff. Only `--apply` writes files.

```sh
forge-ci docs-generate --dry-run
forge-ci docs-generate --file include/widget.hpp --file src/widget.cpp
forge-ci docs-generate --changed-only --apply
forge-ci docs
```

Selection is limited to tracked C++ sources and headers under native source
roots. Changed-only selects working tree differences from HEAD, including
staged edits. File filters intersect that selection. Source files use their
CMake compilation database entry when available. For headers requiring project
flags, supply an associated translation unit explicitly.

```sh
forge-ci docs-generate --file include/widget.hpp --context src/widget.cpp \
  --database build/forge-ci/compile_commands.json
```

Without a compilation context the parser uses C++17 and the configured roots
as include paths. Clang must parse the complete selection before any writes.
The generator skips macro expansions, included declarations, implicit nodes,
function bodies and declarations without a safe source range. Split shared
declaration ranges before retrying. Review generated changes in Git.

The generator keeps existing summaries and tags and derives simple hints from
names and types. Each new field, including a member's brief description, has
a blocking marker. For example, a generated field might read
`@param index index (int). FORGE_DOC_REQUIRED`. Replace the hint and marker
with a meaningful description such as `@param index Zero-based sample index.`
Both profiles and the CMake gate reject unresolved markers. Diagnostics identify
the source line, symbol and field. Running the generator again preserves the
scaffolding and any descriptions you have completed.
