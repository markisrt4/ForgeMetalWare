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
