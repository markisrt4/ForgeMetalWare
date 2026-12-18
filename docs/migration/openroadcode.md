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

## 0.12.0 rehearsal decisions

At ca12045986e3eeb078ec11b5ea9cfea350772d59 the sparse audit included ci, scripts, root configuration and .github. No production consumer changed. Seven focused test modules covering capture, change planning, quality gate, report, test execution, Termux packages and inventory reported 33 passes before and 33 after candidate patches in a disposable copy. This establishes unit regression parity only. Hosted conditions, application integration, hardware and credentials remain outstanding.

| Decision | Paths and callers | Replacement or retained behavior | Required comparison |
|---|---|---|---|
| Migrated portable stages | ci/quality_gate.py, python-unit-tests.yml and quality-checks.yml | Gate already calls forge_ci.cli with isolated Python and version verification. Workflows call validate, types and size. Keep UI boundaries local. | test_quality_gate.py and hosted failure propagation |
| Wrapped in rehearsal | ci/open_pr.sh called by developers | Delegate to forge-ci pr with master base and forwarded arguments. Keep no implicit pushes. | Existing PR, wrong SHA, browser, clipboard and draft behavior on both platforms |
| Retained | ci/dev_check.sh calls dev_check_changes.py, quality_report.py and run_tests.py | Compare Forge plan, capture, clipboard and discovery before wrapping. Preserve explicit modes, TMPDIR and colocated integration tests. | test_dev_check_capture.py, test_dev_check_changes.py, test_quality_report.py and test_run_tests.py |
| Retained split ownership | ci/setup_quality_env.sh, scripts/install_forge_ci.sh and constraints-quality-linux.txt | Quality and unit workflows install bootstrap and invoke forge_ci.provision. Keep application dependency constraints, navigation and platform features local. | Exact wheel digest, installation offline and online, broken pin rejection |
| Retained | ci/check_termux_quality_packages.py and ci/docs_inventory.py | Local setup and documentation path contracts stay application-owned. | test_check_termux_quality_packages.py and test_docs_inventory.py |
| Proposed removal after parity only | ci/check_markdown_links.py, ci/check_mermaid_legends.py and ci/check_doxygen_contracts.py called by dev_check.sh | Compare forge_ci_engine checkers and forge_ci.interface_docs for exclusions, links, legend class, docstrings and interfaces. | Positive and deliberately broken fixture results and diagnostics |
| Proposed removal after parity only | ci/install_quality_doxygen.sh used by dev_check.sh and quality-checks.yml, ci/check_python_module_size.py with no direct caller found in inspected workflows | Compare pinned Doxygen install and forge-ci size. Preserve exceptions and platform conditions. | Version, checksum, offline and size boundary cases |
| Retained | quality-checks.yml, python-unit-tests.yml and ruff-autocorrect.yml | Review workflow patch for draft and ordinary PRs. Keep privileged correction isolated. Retain UI, X11, audio, JS, logging, hardware and integration checks. | Fork, same-repo, cancellation, skipped jobs and required checks on identical SHAs |
| Retained | branch-lifecycle.yml and linear-reconcile.yml | Existing event and permission boundaries remain local. | Compare archived branches, issue mapping and permissions separately |

For each release target resolve the registered branch to an immutable SHA, verify the current pins with forge_release.release_pins, and compare the patch against that SHA. Update OpenRoadCode installer, gate and gate test together. For libMessagingForge, libMusicForge, libNavigationForge, libNetworkForge, libSDRForge and libWeatherForge, update only the enrolled installer. Preserve repository-specific checks and dependency order in repositories.toml. Do not apply version pins before distribution verification. Certify each resulting commit and record the engine SHA, consumer SHA, workflow and artifacts. Revert the individual pin and wrapper commits to return to 0.11.1.

The source repository ID is 1476563501. Keep forge-ci-dist (1477160094) separate. Before an authorized rename inventory every explicit source URL, remote, registry and API endpoint, required check, release authorization guard, badge, webhook and Linear link. The current forge_release CLI checks the /forge-ci suffix. Change that guard only as part of the authorized cutover. Recheck the old and new reusable workflow paths at the pinned SHA and identities without relying on redirects. Preserve every previous tag and release asset.
