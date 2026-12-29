# Consumer operations

## Asynchronous agent validation

After pushing a meaningful implementation batch, an agent with a repository-scoped
credential can request full read-only validation of its exact commit. The VPS
endpoint returns a GitHub run receipt without waiting and reuses the receipt for
the same repository and SHA. Retrieve results later with
`forge-ci report --run RUN_ID --concise` or the GitHub connector.
See the [agent dispatch setup](../infrastructure/deployment/agent-dispatch.md).


## Central validation and rollout

Use [centralized CI onboarding](centralized-ci.md) to register a consumer
and validate an exact revision on GitHub-hosted Ubuntu. The specialized
pipeline in `.github/workflows/ruff-quality.yml` runs Ruff and static validation
on a self-hosted runner and runs typing, unit tests and applicable package
builds on hosted Ubuntu. Its aggregate gate requires all applicable checks.
Default and protected branches cannot receive automatic corrections.

Hosted Python jobs select concrete interpreter versions using the exact consumer
revision and the central runner policy. See the
[consumer certification guide](../development/consumer-certification.md) for
compatibility rules and recovery of certification after successful publication.

Before retiring consumer workflows, verify an active same-repository PR:
safe correction reproduction, exact patch digest, non-force push, all applicable
validation jobs, and the Forge CI / validation status on the final PR head.
The hosted reporting job uses a repository-scoped GitHub App token with
commit-status write access. Configure the App in the
[central CI guide](centralized-ci.md#commit-status-reporting). Keep existing
required checks until this verification succeeds.

Routine tests and builds belong on hosted Ubuntu, not developer devices.
Reserve local testing for hardware and targeted platform compatibility.



## Validation trigger policy

The trusted repository registry controls automatic push validation. For an enabled
repository, default-branch pushes are enabled by default and feature pushes are
disabled by default. Override with `default_branch_push` and `feature_push`
boolean keys in the repository entry. Automatic validation is read-only.
Explicit agent dispatch additionally requires `agent_dispatch = true` and an
allowed `agent_branches` entry. Manual correction publication remains a separate
explicit operation with its existing branch protections.

During authorized development, run `forge-ci fix --push` from a clean checkout
to validate and publish safe corrections when policy permits publication.
Managed transactions reject `--include-existing`. Omit `--push` to retain
local fixes without qualification. Hosted certification never applies corrections.

### Local quality lint severity

Full CLI quality validation treats unresolved safe Ruff corrections and advisory
lint findings as warnings. An isolated mandatory lint pass checks E9, F821,
F822 and F823. Tool execution errors, formatting failures and mandatory
lint findings remain blocking. Standalone `forge-ci check` remains strict.
Warning-only full validation returns zero and reports PASSED WITH WARNINGS.

Quality validation persists its full diagnostic log by default. Automatic clipboard
reports include repository identity, the validation summary, the log location,
and failed-stage output. Warning details are included when no stage failed. Explicit `persist_logs = false`
continues to disable persistence. Clipboard delivery does not affect gate status.

