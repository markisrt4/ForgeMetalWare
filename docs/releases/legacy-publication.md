# Historical candidate-directory publication workflow

The following historical reference describes the earlier candidate-directory workflow. Do not substitute it for the current contract-based release operation.

Run the installed executable from the trusted forge-ci checkout. Planning
is offline and accepts a future stable version. For example,

```sh
forge-release plan 0.11.0 --repository OWNER/forge-ci
```

To preview alternate prerequisites supply a TOML file with `--graph` to plan.
The optional table describes dependencies between enrolled consumers.

```toml
[dependencies]
OpenRoadCode = ["libNavigationForge"]
```

Commit actual prerequisites in the [release_dependencies] table of
repositories.toml. Verification and publication reject external graph overrides.
The engine precedes consumers. Both packaging and resume use the same
topological order for pin edits. Unknown names and cycles stop the registry
reader. Certification runs independent providers concurrently, then starts
OpenRoadCode only if all five providers passed. A blocked dependent fails
certification. Distribution and pin edits precede consumer certification,
so a failure requires review and resume, without rolling back published assets.

For verification use a clean main checkout, authenticated gh, and the
private candidate directory from a successful nonpublishing package run.
Keep the four files together, including REVISION.

```sh
forge-release verify 0.11.0 --repository OWNER/forge-ci --gate RUN_ID --dist "$CANDIDATE"
```

Verification reads GitHub and checks the stable version, main revision, gate,
tag availability, enrolled consumer pins, bootstrap and wheel checksums.
It prints JSON including an approval string. Publish with --dry-run performs
the same checks. Only after explicit maintainer authorization may the
publish action receive --approve with the exact reviewed string. A rebuilt
manifest mismatch blocks distribution. Use the existing designated actor.
The workflow must already be installed on main.

The local Git metadata database reserves one tag per repository. A confirmed
submission means GitHub assigned a run ID. Check that run for actual outcomes.
For interrupted submissions use the recover action with the same version,
repository and checkout. Recovery only reads the latest 100 main workflow
dispatches and local receipts. An unresolved or ambiguous request exits 2.
Do not delete the store or retry from another clone. Reconcile manually
before considering any intervention. The CLI never moves tags or uploads
replacement assets.
