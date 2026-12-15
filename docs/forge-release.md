# Forge Release

Run the installed executable from the trusted forge-ci checkout. Planning
is offline and accepts a future stable version. For example,

```sh
forge-release plan 0.11.0 --repository OWNER/forge-ci
```

For additional ordering constraints supply a TOML file with `--graph`.
The optional table describes dependencies between enrolled consumers.

```toml
[dependencies]
OpenRoadCode = ["libNavigationForge"]
```

The engine precedes consumers. The order is advisory for planning.
The existing package workflow owns distribution, pin updates and consumer
certification. Its own registry order remains in effect.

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
