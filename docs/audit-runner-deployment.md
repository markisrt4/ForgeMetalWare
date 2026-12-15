# Isolated Forge Audit runner

The central audit workflow is intentionally fail-closed until a trusted
`forge-audit-provision` executable is installed on a dedicated runner.

## Deployment contract

- Register a dedicated ephemeral runner with the `forge-audit-isolated` label.
- Restrict its runner group to the central repository and trusted workflow.
- Configure the `forge-audit` environment to permit only the protected main branch.
- Install the scanner and provisioner from a verified trusted build, outside
  any audited checkout.
- Do not reuse this runner for consumer builds or pull-request code execution.

## Provisioner responsibilities

1. Validate request identifiers and resolve the installation and repository
   against trusted grants, independently of workflow inputs.
2. Mint a short-lived repository-scoped contents-read token.
3. Prepare a disposable checkout at the exact requested revision, without
   submodule initialization, LFS smudging, hooks or consumer build execution.
4. Retrieve private policy and identity configuration from trusted local storage.
5. Invoke the installed audit runner with independently resolved grant variables.
6. Revoke checkout credentials and remove disposable state on every exit path.
7. Publish only fixed status summaries. Never upload private findings to public
   workflow artifacts or logs.

The current workflow does not implement these provisioning steps itself.
Until the provisioner and isolated runner are deployed, it is not an
operational audit service. No credentials should be placed in workflow inputs.

## Validation

Verify runner group restrictions, protected environment configuration, grant
revocation, checkout identity, credential cleanup, and failure behavior before
enabling webhook dispatch. Do not run consumer-controlled code on this runner.

## Private output and recurring runs

Provision an absolute, non-symlink AUDIT_REPORT_ROOT owned by the isolated
runner with mode 0700. The hosted provisioner requires this directory.
Reports are linked into place only after fsync. Duplicate request IDs fail
closed. Set AUDIT_RETENTION_DAYS to a positive integer to prune this tenant
after each successful write. Keep the directory outside all workspaces.

For completed Checks, grant the GitHub App Checks write on enrolled repositories
and set `"publish_checks": true` in the trusted audit-app JSON credential.
The provisioner requests a separate token, checks repository ID and name,
posts a fixed conclusion and revokes the token. Test all three outcomes on
an isolated repository before enabling production. An API failure means
incomplete coverage. Never upload the private report as a workflow artifact.

A trusted timer should call submit_batch with occurrence equal to the planned
UTC slot start in Unix seconds. Reuse that value on retries, including after
a restart. A later slot permits a new scan at an unchanged revision. Omitting
the slot retains revision deduplication. The timer and credentials are site
configuration. Neither is installed by the wheel.
