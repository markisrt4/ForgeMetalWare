# Forge Audit operations

## Deployment configuration

Keep automatic dispatch disabled until certification is complete.
The existing listener accepts FORGE_AUDIT_ENABLED=1 and FORGE_AUDIT_PROFILES.
Its systemd credentials must include audit-app-key and audit-dispatch.
The latter is JSON containing client_id, central_installation_id,
central_repository_id, human_sender_ids, and grants (installation ID to
repository ID to allowed scope list).

The isolated provisioner uses audit-app (JSON client_id), audit-app-key,
and audit-grants (installation ID to repository ID to an object containing
repository and scopes). Use the existing GitHub App, not a new permanent token.
Set AUDIT_PROFILES and AUDIT_SCRATCH to trusted directories outside checkouts.
Optionally configure AUDIT_REPORT_ROOT as an existing owner-only persistent
directory and AUDIT_GITLEAKS_CONFIG as a trusted external configuration.
Private report storage requires a trusted persistent mount if runners are ephemeral.

## Scheduling and checks

The scheduling module supports authorized full and history submissions.
A deployment scheduler must supply trusted head resolution and transport.
The check publication module requires a trusted Checks-write API adapter.
Neither interface installs a timer or publishes live checks by itself.
The retention function likewise requires a trusted periodic invocation.

## Baseline procedure

1. Inventory all owned repositories, including those absent from the CI registry.
2. Fetch authorized branches and tags using trusted credentials.
3. Run full scans, then historical scans and commit metadata scans.
4. Keep detailed reports private; distinguish incomplete coverage from clean results.
5. Classify intentional public attribution separately from private infrastructure.
6. Approve content-bound exceptions only after reviewing the findings.
7. Remediate current content on existing approved branches.
8. Do not rewrite history, rotate credentials, or alter releases without approval.

Use the standalone CLI with a private registry and external profiles:

    forge-audit scan --full --all-repositories "$AUDIT_REGISTRY" --checkout-root "$AUDIT_CHECKOUT_ROOT" --profile-dir "$AUDIT_PROFILES" --format json
    forge-audit scan --history --commit-metadata --all-repositories "$AUDIT_REGISTRY" --checkout-root "$AUDIT_CHECKOUT_ROOT" --profile-dir "$AUDIT_PROFILES" --format json

Redirect output to owner-only files, not public logs. Add a trusted Gitleaks
configuration when available. Missing repositories, unsupported files and
unresolved LFS objects require explicit coverage review.

## Certification

Run Ruff formatting and lint checks, strict mypy, and pytest before deploying.
Validate the GitHub App token lifecycle, runner isolation, report permissions,
webhook compatibility, duplicate submissions and failure recovery in staging.
Do not enable automatic audits until the baseline and reporting policy are approved.
