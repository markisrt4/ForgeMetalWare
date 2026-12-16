# Changelog

## 0.11.1 (unreleased)

- Aggregate automatic validation clipboard reports and bound their size.
- Redact recognizable credentials from automatic reports.
- Require Rich and repair damaged dashboard dependencies.
- Separate global launchers from consumer quality environments.
- Verify native Termux legacy wheel tags during tool synchronization.
- Add explicit host prerequisite provisioning and regression coverage.

## 0.10.4 (unreleased)

- Avoid empty editable-install extras selectors in hosted provisioning.
- Honor registry dependency extras in mixed-language library validation.
- Verify enrolled consumer static policy before publishing release artifacts.
- Distinguish verified artifact publication from downstream certification.
- Reuse active or successful certification for the same consumer revision
  across attempts of a release workflow.
- Remove disposable static cgroup probes without a shutdown grace delay.
- Add workflow safety regression assertions.

All six enrolled Python consumer configurations now explicitly enable both
Doxygen docstring and interface contract checks. These remain independent
requirements; source compliance must still be validated.

The hosted bootstrap remains pinned to 0.10.3 until 0.10.4 artifacts are
published and the release synchronization step updates the pin.

### Outstanding acceptance

- Maintainer quality gate and downstream consumer certification.
- Confirm the separately reported native-only provisioning failure.
- Measure probe cleanup on the self-hosted runner.
- Dispatch deduplication is scoped to retries of the same release workflow;
  separate workflow runs and simultaneous dispatch races are not covered.
