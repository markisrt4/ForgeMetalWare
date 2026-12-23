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
selects release enforcement. Both use Doxygen's `WARN_AS_ERROR = FAIL_ON_WARNINGS`
and a separate XML inventory so a warning cannot hide unrelated omissions.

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
Included configurations, filters and environment substitutions bypass reuse.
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
checks the fingerprint on each build, including when no compilation is needed.
It writes under the CMake binary directory. Leave the module unset for normal
consumer builds. Keep the include out of installed package configuration.
Neither Python nor Doxygen is a link or runtime dependency.
