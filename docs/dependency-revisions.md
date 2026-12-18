# Verify Python dependency revisions

Forge CI checks the installed distributions in the Python interpreter that
runs the command. A Git dependency can keep its package version across many
commits. Forge CI compares the installed Git commit and repository identity
when the project declares an exact revision.

## Declare the dependencies

Use PEP 508 requirement strings in `pyproject.toml`. Libraries reuse
`project.dependencies` and `project.optional-dependencies`. Applications that
install from a checkout can use the `forge-runtime` and `forge-optional` PEP 735
dependency groups. Each active group entry is a string. Unrelated dependency
groups are available to other tooling.

```toml
[project]
name = "example-application"
version = "1.0"
dependencies = [
    "httpx>=0.27,<1",
    "tzdata>=2024.1; sys_platform == 'win32'",
]

[project.optional-dependencies]
quality = ["pytest>=8"]

[dependency-groups]
forge-runtime = [
    "example-plugin @ git+https://example.org/team/plugin.git@0123456789012345678901234567890123456789",
]
forge-optional = [
    "example-audio>=2",
]
```

Use a full 40- or 64-digit hexadecimal Git commit for a VCS reference. Use
`git+https://` or `git+ssh://`; SSH supports the standard `git` username. Git
credential helpers, SSH agents, and existing transport configuration supply
authentication. Keep credentials out of declarations. A local wheel or directory
can be declared with a PEP 508 `file://` URL. A local path identifies its
installation source. For revision checks, use a Git pin and an editable
installation from the corresponding local Git checkout.

Select an extra explicitly with `--extra quality` to require it for the current
command. A missing `forge-optional` entry is reported separately and skipped
during an unfiltered sync. Selecting it by distribution name during sync installs
it explicitly. An installed optional dependency still needs to satisfy its
declaration. PEP 508 markers are evaluated with the selected interpreter.
Termux is identified as `platform_system == "Android"` for marker evaluation.
Overlapping active declarations for one normalized name must agree.

<p class="forge-diagram-legend">Arrows show inputs to the verifier. The diamond separates satisfied requirements from those needing repair.</p>

```mermaid
flowchart LR
    M["pyproject.toml"] --> V["Forge dependency verifier"]
    P["Selected Python metadata"] --> V
    G["Local editable Git state"] --> V
    V --> C{"Requirements satisfied?"}
    C -->|Yes| Q["Run application or quality stages"]
    C -->|No| D["Report dependency and repair command"]
    M --> S["Explicit synchronization"]
    S --> P
```

<div class="mermaid-legend">
Legend: rectangles show inputs and operations, the diamond shows the
verification decision, and arrows show the flow of metadata and results.
</div>

## Inspect and synchronize

```sh
forge-ci dependencies check
forge-ci dependencies status --json
forge-ci dependencies sync --dry-run example-plugin
forge-ci dependencies sync example-plugin
forge-ci --repo /path/to/project dependencies check --python /path/to/venv/bin/python
forge-ci dependencies check --extra quality
```

`check` exits with a failure if an active dependency fails verification.
`status` displays installed versions and commits, provenance, distribution
locations, and editable status. Both accept `--json`. Declaration or
interpreter errors fail the command. A normal `check` is read-only and works
offline when the installed metadata is available.

`sync` installs only the named dependencies or, if no names were given, the
active set. Matching dependencies are skipped. It runs pip through the
selected interpreter, installs only the distribution being repaired, and
checks the result. Continue using the project's installer for transitive and
native dependencies. Local source builds use the build tools already in the
selected environment. Pip and Git diagnostics during sync are suppressed so
authenticated URLs cannot be accidentally printed. Failures identify the
package, stage, and pip exit code where applicable. Check local package access,
Git authentication, and the selected environment if installation fails.

## Runtime and installer integration

Call `forge_ci.revisions.check(project_root, names)` before importing application
modules that require those distributions. Applications that ship from source
can bundle `forge_ci/revisions.py` under its MIT license and run its
`check` or `sync` action directly. The standalone exact-Git form uses the
standard library. Version specifiers and markers also need `packaging`.
Ordinary startup never installs dependencies. Use the same interpreter for
verification and application execution.

A library's `forge-ci setup` uses the existing package installer and verifies
the declarations after installation. Use the Forge dependency groups for
application-specific direct references that a project installer manages
explicitly. Application installers that select features should call
`dependencies sync` and then `dependencies check` with the applicable names.
Place a revision in its declaration once. Replace hardcoded installer and
workflow URLs with calls that read that declaration.

## Repair a protected installation

A stale Git install can be repaired with ordinary `sync`. A package installed
from a local wheel, local directory, or editable checkout requires explicit
replacement. The check output explains which policy applies and prints a
command scoped to the affected package and interpreter.

```sh
forge-ci dependencies status --python /path/to/runtime/bin/python --environment runtime
forge-ci dependencies sync --python /path/to/runtime/bin/python --environment runtime --dry-run --replace-local example-plugin
forge-ci dependencies sync --python /path/to/runtime/bin/python --environment runtime --replace-local example-plugin
```

The opt-in replaces the package in the selected Python environment using the
project declaration. It leaves the editable checkout and its changes intact.
Use a separate runtime environment to keep the editable installation active
for development. Replacement from a declared source directory requires a
separately built wheel or an exact Git declaration because building in the
source directory can write files there. Invalid metadata requires manual
repair or a clean environment.

A dry run reports blocked packages, planned installs, and planned replacements
without invoking pip. It exits nonzero for blocked packages. Actual installs
are checked again against the declaration. The `--environment` label describes
the selected interpreter's role, while `--python` selects the interpreter.
Forge CI identifies `.venv-quality` in diagnostics.

## Work with editables and Termux

Create an editable installation with the selected interpreter using
`python -m pip install --no-deps -e /path/to/checkout`. For Git pins, use a clean
checkout at the declared commit with the matching `origin`. A dirty checkout
blocks verification and default synchronization preserves its editable installation. Commit or save the
changes and select the declared revision yourself. Use a disposable
environment and an updated development declaration to test a different commit.

Run checks from the active Termux environment, such as `venv-termux` or
`.venv-quality`. The project installer remains responsible for native packages
such as NumPy. The subprocesses inherit `TMPDIR`. Forge CI quality failures use
the existing clipboard diagnostics, including the Termux fallback. For manual
diagnostics, display the output in the terminal and use `forge-clipboard` or
`termux-clipboard-set` when needed.

## Troubleshoot and onboard

- A missing Git commit in the report usually means the wheel has no PEP 610
  provenance. Reinstall the exact reference explicitly or install a clean
  editable checkout. Package versions do not establish Git identity.
- An ordinary non-editable installation from a local path establishes that
  path, not the revision or bytes from which the installed wheel was built.
- Metadata can be missing, stale, or altered. This check verifies installer
  provenance and local Git state. It does not attest the installed files or
  detect Python modules shadowed by arbitrary import paths.
- Register a consumer using the [centralized CI onboarding guide](centralized-ci.md).
  Reuse the packaging metadata and run the verification step after provisioning
  and before tests and static checks. Repositories without Python dependencies
  require no additional declarations. Existing standalone consumers adopt the
  dependency stage when they adopt a Forge CI release that includes it.
