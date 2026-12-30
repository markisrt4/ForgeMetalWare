# Forge Release

Use the repository's pinned Forge environment and a trusted, clean checkout. Release operations bind evidence and approval to an exact revision.

## Current workflow

1. Inspect the repository contract with `forge-release contract`.
2. Push the intended candidate and inspect readiness with `forge-release preflight --json`.
3. Obtain authenticated local qualification when required using `forge-release validate`.
4. Review the release or integration proposal and approve only the exact operation and revision intended.
5. Use `forge-release release` for publication and certification. Verify the returned state, revision, publication and certification results before retiring branches.

For example, the DevCore release operation accepts:

```sh
forge-release release --profile PROFILE --repository OWNER/REPO \
    --branch main --revision SHA --version VERSION
```

Review the actual approval challenge; never reuse an approval for a different revision or operation. Missing authenticated evidence can block release in 0.12.10. Ordinary quality validation does not substitute for sealed release evidence.

See [release contracts](release-contracts.md) for integration, independent products, recovery and retirement. Use `forge-release --help` for the installed version's options.

For historical context only, see [the earlier publication workflow](releases/legacy-publication.md).
