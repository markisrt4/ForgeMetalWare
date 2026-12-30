# Changelog

## 0.12.12 (unreleased)

- Show measured stage and worker activity and reconcile certification runs with release enrollment.
- Integrate the 0.12.12 foundation, consumer lock, publication and native build work.
- Add capability discovery, mixed source metrics, native graphs and advisory responsibility reports.
- Distinguish contract records and shared abstract bases in CPP006 diagnostics.
- Capture CMake target metadata, expose cache decisions and scope local CTest runs.
- Verify offline dependencies, upgrade consumer locks atomically and report security scanner results.
- See [migration, limitations and local qualification](docs/releases/0.12.12.md).

## 0.12.11 (unreleased)

- Accelerate native builds through persistent build trees, compiler
  equivalence detection and incremental analysis.
- Parallelize clang-tidy with bounded resource allocation and cancellation.
- Coordinate Python, native and nested workloads using observed host capacity.
- Improve test scheduling, fixture reuse and performance instrumentation.
- Validate consumer setup arguments before provisioning.
- Support explicit, verified consumer release-pin upgrades.
- Isolate repository provisioning from recoverable host installation.
- Share consumer provisioning policy across local and hosted environments.
- Separate provisioning receipts from execution and release fingerprints.
- Validate literal approved GitHub publication destinations.
- Consolidate developer documentation and configuration guidance.
- See [release notes](docs/releases/0.12.11.md).


## 0.12.10 (unreleased)

- Add optional GoogleTest and GoogleMock policy, CTest discovery and targeted native execution.
- Reconcile JUnit results with fresh native builds and require complete qualification evidence.
- See [native testing and onboarding](docs/releases/0.12.10.md).

## 0.12.9 (unreleased)

- Share terminal output and stage progress across provisioning, validation and release.
- Review and approve releases in place, resume publication monitoring and preserve evidence.
- Qualify VPS images before activation and restrict offline cleanup to unused managed images.
- See [release notes](docs/releases/0.12.9.md).

## 0.12.8 (unreleased)

- Preserve Gitlinks, symlinks and excluded files across maintenance previews, corrections and rollback.
- Preserve worker selection through fresh release qualification and identify cached receipts.
- Use optional forge-platform capacity, live pytest telemetry and sampled peaks.
- Add configurable resource limits and [pytest timing diagnostics](docs/performance-0.12.8.md).

## 0.12.7 (unreleased)

- Generate missing project metadata and preview onboarding changes safely.
- Bind project qualification and cache reuse to verified dependency selections.
- Improve launcher and checkout diagnostics. See [release notes](docs/releases/0.12.7.md).

## 0.12.6 (unreleased)

- Correct Git-backed hosted static validation and qualify static image dependencies.
- Preserve diagnostic indentation and prioritize actionable failure excerpts.
- Add managed certification-only recovery with explicit retry lineage and consumer progress monitoring.
- Improve responsive terminal layout and activity colors.
- Preserve published 0.12.5 artifacts; certify the corrected package independently.
- See [release notes](docs/releases/0.12.6.md).

## 0.12.5

- Add opt-in autonomous correction, bounded revalidation and rollback.
- Qualify native environments without requiring Python test packages.
- Share authenticated release qualification across compatible hosts.
- See the [configuration and upgrade guide](docs/releases/0.12.5.md).

## 0.12.2 (unreleased)

- Add the user-local `forge` manager, verified side-by-side installations and compatibility contracts.
- Introduce explicit ecosystem profiles, shared workflow templates and contract-based release enrollment.
- Extend Forge Release with a terminal dashboard, GitHub discovery, restartable monitoring and exact-revision approvals.
- Keep the existing wheel name, commands, release preflight and legacy consumer pins.
- See the [installation, migration and qualification guide](docs/releases/0.12.2.md).

## 0.12.1 (unreleased)

- Prepare the ForgeMetalWare transition while retaining the forge-ci wheel.
- Add validation before publication, incremental native builds and consumer locks.
- See [migration and acceptance](docs/releases/0.12.1.md).

## 0.12.0

- Budget parallel-safe Python suites and native jobs using host limits.
- Add local profiles, content snapshots, changed-test feedback and cache controls.
- Add SSH diagnostics and publication read preflight, PR status and read-only PR validation.
- Separate Forge Release authorization and monitoring while retaining existing entry points.
- Add standalone Forge Design 0.1.0 assets and advisory ecosystem metrics.
- See [the development handoff](docs/forge-metalware-0.12.md) for limitations and pending certification.

## 0.11.1 (2026-12-16)

- Aggregate automatic validation clipboard reports and bound their size.
- Redact recognizable credentials from automatic reports.
- Require Rich and repair damaged dashboard dependencies.
- Separate global launchers from consumer quality environments.
- Verify native Termux legacy wheel tags during tool synchronization.
- Add explicit Debian, Ubuntu and Termux host prerequisite provisioning, including jq.
- Migrate recognized legacy host and repository launchers without replacing unrelated commands.
- Retain validation reports for explicit clipboard retrieval and distinguish OSC52 transmission from confirmed delivery.
- Provide standard and advanced dashboard labels, bounded activity and fixed-height rendering.
- Preserve repository-local interpreter selection and repair same-version host installations.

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
