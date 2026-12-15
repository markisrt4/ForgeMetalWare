# Development and validation

Work on the existing approved branch. Fetch and fast-forward before testing.
For Python development, apply safe corrections before formal validation:

```sh
forge-ci quality --push
```

Use this publication command when authorized to push to the existing branch.
It validates before publishing. Use `forge-ci quality` when publication is not authorized.
Use `forge-ci quality --check` for read-only validation. Never use unsafe Ruff fixes. Use the existing
quality environment and run hardware-independent tests on supported runners.
Do not dispatch central CI merely because a feature branch was pushed. Report the pushed revision and outstanding validation; the maintainer runs
quality gates and initiates formal CI. Explicit agent dispatch requires trusted repository opt-in.

Diagnostic clipboard recovery commands must be printed on a standalone line,
without a label or prefix, ready to copy and execute directly.

For C++ use PascalCase interface names ending in If, snake_case _if.hpp
headers and _if.cpp implementations. Keep concrete classes in separate
.hpp and .cpp files without the If suffix. Preserve C naming conventions.
