# Standards assessment and documentation migration

Forge CI provides a read-only standards assessment for local consumer checkouts. It does not execute consumer code, enroll repositories, approve certification, or modify files.

## Assessment

Run from a prepared consumer checkout with Forge CI installed:

```sh
python -m forge_ci.onboarding_assessment . --module-root navigationforge --docs docstrings
```

The JSON report includes the selected language and profile, applicable quality gates, and violations grouped by whether the *existing conservative migration tool* can correct them. A zero exit status means that the implemented static assessment found no violations; it is **not** a certification and does not replace the hosted quality gates. Formatting, typing, builds, native analysis, and tests are listed as required gates, not executed by assessment.

The onboarding CLI can also include a checkout assessment in an existing discovery or provisioning plan:

```sh
forge-ci onboard OWNER/REPOSITORY --dry-run --assessment-checkout /path/to/checkout --module-root navigationforge --docs docstrings
```

Inspect each reported violation before requesting hosted certification. Run the same assessment against every registered consumer, selecting its configured source root and documentation profile. Native-only repositories receive native-specific requirements and do not receive Python-only requirements.

## Conservative Doxygen migration

The existing Doxygen migration engine recognizes public Python modules, classes, functions, and methods. It supports previewing docstring-only changes:

```sh
python -m forge_ci_engine.check_docstrings --root navigationforge --diff
```

To apply only safe transformations after reviewing the diff:

```sh
python -m forge_ci_engine.check_docstrings --root navigationforge --fix
```

The fixer converts pre-existing prose into Doxygen form and inserts parameter or return descriptions only where established vocabulary or existing prose makes them defensible. Provide explicit, reviewed descriptions through `--vocabulary path/to/descriptions.json` when needed. Missing descriptions remain violations for semantic review. No executable AST change is permitted.

## Mermaid and Markdown

Use a `forge-diagram-legend` HTML class on documents containing Mermaid diagrams, with meaningful interpretation of nodes, edges, and semantics. Do not insert empty generic legends. Verify local Markdown paths and section anchors as part of static assessment and hosted validation.

## Approval and certification lifecycle

1. Discover language, dependencies, and source roots with the read-only onboarding plan.
2. Assess standards and classify structural versus semantic corrections.
3. Review documentation, run conservative migration, and address remaining violations manually.
4. Generate the pinned installer, configuration, and first-PR-triggered quality workflow.
5. Open a draft PR on the authorized existing branch. PR validation must not depend on registry activation.
6. Obtain maintainer-run hosted CI, review results, and correct findings.
7. Obtain maintainer approval to merge and separately enable trusted central registry enrollment.
8. Certify the exact merged revision, update release pins only after publication, and validate consumers.

Registry entries remain disabled until the maintainer authorizes activation. Do not bypass quality requirements, dispatch CI from routine agent pushes, or treat assessment as proof of certification.

## Release integration

The central release workflow synchronizes explicitly enrolled installer pins after artifact verification. It dispatches the shared validation workflow against each exact synchronized revision. Native authorization comes from the trusted registry; mixed-language validation requires both the native and Python gates. A registry release entry is distinct from agent dispatch permission. Keep new consumers out of release enrollment until their initial PR is certified and merged.

The assessment is a static preflight, not a substitute for executing Ruff, mypy, pytest, native tools, or package builds. The maintainer runs the full quality gate before publishing a release candidate.


## Standardized documentation policy (0.10.3)

Python and mixed-language consumers must enforce Doxygen documentation for public
modules, classes, functions and methods. Interface contract checks run **in
addition** for public interface methods. Markdown links and Mermaid legends
remain independent required checks. Configure them explicitly:

```toml
[documentation]
doxygen_docstrings = true
interface_contracts = true
markdown_links = true
mermaid_legends = true
mermaid_legend_class = "forge-diagram-legend"
```

The Doxygen source roots come from `quality.module_root` or `quality.module_roots`. Existing
`doxygen_root` is still accepted and must agree with that root. Registry
`static.docs = "docstrings"` and `"interfaces"` remain valid legacy defaults.
An explicit trusted `repositories.<name>.documentation` policy overrides those
defaults and permits both checks together. Consumers may continue using the
legacy configuration until migrated, but an explicitly enrolled 0.10.3
documentation profile must match the trusted hosted policy.

A read-only assessment reports both gates and contract-specific findings when
both are selected. Use `--docs both` to request both checks for a legacy
checkout without an explicit policy. The assessment is not certification.

For C/C++ and mixed-language onboarding, generated templates include an
explicit `[native.documentation]` Doxyfile, strict native Doxygen validation,
and hosted Doxygen provisioning. Native Doxygen is distinct from Python's
`doxygen_docstrings` check; mixed projects require both. The read-only
assessment flags missing native Doxygen configuration and does not claim that
native source comments are compliant without running the native gate.

### Native and mixed certification

Discovery reads the selected commit's `forge-ci.toml` before considering
packaging hints. Repeat `--module-root` or `--native-root` to replace a
declared list in the plan. Review the workflow inventory separately.
An existing workflow does not prove coverage.

The legacy Python static profile retains `root`. Extended profiles use
`language`, an ordered Python `roots` array when applicable, and an ordered
`native_roots` array for C, C++ and mixed projects. Native-only profiles use
`docs = "none"` and `size_exceptions = false` for the Python checks.
The native gate owns native documentation, analysis, builds and tests.

Release certification continues to dispatch the central read-only full gate
at the selected SHA. Mixed profiles require the Python adapter and explicit
native validation. Both paths must pass at that SHA. Hosted static checks
run docstring and size checks per Python root and repository checks once.
Release preflight compares declarations only. Checkout authorization also
rejects missing or redirected roots before executing extended profiles.
