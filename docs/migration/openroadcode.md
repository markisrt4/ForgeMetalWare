# OpenRoadCode migration inventory

The workflow patch targets ca12045986e3eeb078ec11b5ea9cfea350772d59. It is unapplied. The workspace checkout used for metrics is older. Do not apply the patch blindly to that checkout.

The documentation, logging and validation jobs currently depend on the ready_for_review action. The patch covers ordinary non-draft PR events as well. Draft events use the existing quick job. It leaves contents read-only, keeps checkout credentials disabled and preserves the separate privileged same-repository draft correction path. No workflow dispatch is required to inspect the patch.

| Consumer surface | Decision | Caller and equivalence evidence needed |
|---|---|---|
| ci/open_pr.sh | Wrapper candidate around forge-ci pr | Preserve master base, title, body, draft, existing PR, clipboard, browser and remote head behavior |
| ci/dev_check.sh and dev_check_changes.py | Migrate generic capture and planning | Preserve Termux TMPDIR, status, report copying and colocated selection. Compare test_dev_check_capture and test_dev_check_changes |
| ci/quality_gate.py and quality_report.py | Keep adapters pending parity | Maintain pinned tool checking and diagnostic exit status. Compare test_quality_gate and test_quality_report |
| ci/run_tests.py | Retain suite policy | python-unit-tests.yml imports find_suites. Compare test_run_tests and integration discovery with Forge discovery |
| ci/setup_quality_env.sh, scripts/install_forge_ci.sh, constraints-quality-linux.txt | Split shared installation from app dependencies | Both workflows require the quality environment. Keep navigation requirements and installer feature packages local |
| ci/install_quality_doxygen.sh and check_doxygen_contracts.py | Centralize common engine | Compare native installation, interface checks and platform behavior before replacement |
| ci/check_markdown_links.py and check_mermaid_legends.py | Consolidation candidates | Compare repository exclusions, legends, paths and broken-link outcomes |
| ci/check_python_module_size.py | Configuration replacement candidate | Preserve justified exceptions and stricter consumer limits |
| ci/check_termux_quality_packages.py | Retain platform contracts | Compare test_check_termux_quality_packages before provisioning changes |
| ci/docs_inventory.py | Retain app inventory | quality-checks.yml and test_docs_inventory require application paths |
| quality-checks.yml, python-unit-tests.yml, ruff-autocorrect.yml | Keep until workflow equivalence | Preserve UI, logging, hardware boundaries, X11, integration, audio and JS checks |
| branch-lifecycle.yml and linear-reconcile.yml | Retain lifecycle ownership | Verify permissions, archived references and issue mapping separately |

No files were removed. Stage replacements beside existing checks, compare pass, failure, skip, diagnostics and cancellation on the same SHA, then seek removal approval. Roll back by reverting the migration commit and restoring the previous workflow SHA and installer pins.

## Rename rehearsal

The current reusable fast-quality and ruff-autocorrect references pin c55e20ee958a20de175dfed579908c922b1b4f61 on feature/quality-environment-recovery. Those workflow files are absent on the audited main. Preserve that branch and reconcile both definitions before changing references. Inventory the distribution owner in scripts/install_forge_ci.sh and all consumer release pins. Record the repository numeric ID, branch protections, registry entries, webhook targets, badges, API and Linear references, package download URLs and hosted evidence identity. Keep the forge-ci command and wheel naming stable. After separate approval, update explicit repository paths to markisrt4/ForgeMetalWare, verify each reusable workflow SHA and historical asset, then certify each consumer. Do not depend on redirects. Revert consumer pin changes if identity or artifact verification fails.
