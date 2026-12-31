# Operate a centralized Forge CI repository

Python consumers use [dependency revision verification](dependency-revisions.md)
after provisioning and before quality checks.

## Create the central repository

Create a GitHub repository in the same organization as the consumers. Put a reviewed
Forge CI revision on its protected `main` branch. Use `repositories.toml` in that
branch as the repository registry. Copy the structure in
[repositories.example.toml](../repositories.example.toml), replace the example
name with a consumer repository name and explicitly enable the branches you
intend to validate. Give registry changes the same review as workflow changes.

## Validate locally

From the central checkout, install the engine in an isolated environment and
point it at a consumer checkout. Run `forge-ci --repo ../sample-library init`
once if the consumer needs an initial policy, then review and commit the
generated policy in the consumer. For a configured consumer, run:

```sh
python -m venv .venv-quality
. .venv-quality/bin/activate
python -m pip install .
forge-ci --repo ../sample-library setup-tools
forge-ci --repo ../sample-library setup
python -m pip check
forge-ci --repo ../sample-library validate
```

Native projects also need the compiler, CMake or Make, and the native lint and
documentation tools required by their policy. Use
`forge-ci watch-ci RUN_ID --target-repo example-org/central-ci` to retrieve a
workflow report where available. The report command also accepts the central
repository in `FORGE_CI_TARGET_REPOSITORY`.

## Install CLI commands for future terminals

The v0.10.1 bootstrap registers the wheel's commands, including `forge-ci` and
`forge-clipboard`, in `~/.local/bin`. The launchers use the installed entry
points and put the repository's `.venv-quality/bin` first for child processes.
Keep that environment in place after installation.

Bootstrap adds a guarded PATH entry to the user's Bash startup files on Linux
and Termux. Zsh and Fish use their own configuration files. Other POSIX-style
shells use `~/.profile` for login sessions. Open a new terminal and verify the
commands without activating the quality environment:

```sh
command -v forge-ci forge-clipboard
forge-ci --help
forge-clipboard --help
```

Rerunning bootstrap upgrades the user-local launchers to the most recently
bootstrapped environment and repairs dangling links from moved quality
environments. If a command name is already in use, bootstrap reports the
conflict and preserves the existing command. Set
`FORGE_CI_REGISTER_COMMANDS=0` for CI jobs or other installations that should
skip user-local links and shell startup changes.

## Synchronize pinned quality tools

Run `forge-ci sync-tools` from the shared quality environment, or through the
bootstrap's user-local launcher, after updating the engine. It installs only
missing or mismatched Ruff, mypy, and pytest pins, repairs broken entry points,
and verifies the resulting versions and dependency consistency. It can run
from any directory. Ordinary validation checks the tool versions without
installing packages. Preflight, validation, and corrections resolve Ruff
beside the Python interpreter that runs Forge CI. Python modules such as mypy,
pytest, and build run through that same interpreter. This works when the CLI
is invoked through a symbolic link. Version diagnostics show the selected
executable. Native tools such as CMake and Doxygen prefer the quality
environment and can use the platform installation when needed.

On Termux, use the package manager to provide the required Ruff version.
`sync-tools` manages the Python-installed tools there. Use `forge-ci setup-tools`
for initial provisioning, including the build frontend where required.

## Run on GitHub-hosted runners

Set the central repository variable `FORGE_CI_ACTOR` to the GitHub login
authorized to dispatch validation. An unset variable disables dispatch jobs.
Enable GitHub Actions and dispatch **Hosted consumer validation** from
`main` with the registered repository name, branch and exact tip commit SHA.
This workflow supports public consumers in the same organization. It uses
read-only permissions and runs the consumer's Forge CI policy on Ubuntu.

```sh
gh workflow run hosted-validation.yml -R example-org/central-ci --ref main \
  -f repository=sample-library -f branch=feature/ci-onboarding -f revision="$revision"
```

Use the run ID from GitHub Actions with `gh run watch RUN_ID --exit-status`.
Use a dedicated distribution repository if you operate the release workflows.
Set `FORGE_CI_DIST_REPOSITORY` to its `owner/repository` in GitHub Actions and
in the environment of callers of the checkout's bootstrap script.

## Optional VPS execution

[Infrastructure](../infrastructure/) contains the VPS administration scripts
and [deployment templates](../infrastructure/deployment/). The independent
worker retains its standard service unit, service account, state directory and
locking protocol. Set `FORGE_CI_OWNER` in the worker's systemd drop-in and in
the provisioning environment. Set `FORGE_CI_TARGET_REPOSITORY`, `FORGE_CI_ACTOR`
and `FORGE_CI_REGISTRY` in the webhook service environment. Use an absolute
path to a reviewed registry and install Forge CI in the interpreter that runs the
listener. Keep service credentials in systemd credentials and SSH keys in
host-local protected storage.

The specialized correction and VPS pipelines still use legacy consumer
profiles. Follow the [maintenance](../infrastructure/deployment/maintenance.md)
and [runner coordination](../infrastructure/deployment/runner-coordination.md)
documentation for an established installation. Keep the worker and runner
coordination pilots disabled unless you are conducting a separately authorized
pilot.

## Enroll consumers in a release rollout

Add a `release` table to a repository entry in the trusted registry to opt in
to version-pin synchronization and full consumer validation. For example:

```toml
release = { branch = "main", pins = "installer" }
```

Choose the consumer's default branch. The `installer` layout updates the
consumer bootstrap pin. The `application` layout also updates its quality
gate and matching regression test. Release enrollment is independent of
webhook activation. The central action pin is synchronized separately.

Configure `FORGE_RELEASE_TOKEN` for the GitHub API calls and configure
`FORGE_RELEASE_SSH_KEY` and `FORGE_RELEASE_SSH_KNOWN_HOSTS` for Git transport.
The SSH identity needs write access to the central repository and enrolled
consumers. The workflow checks that the SSH transport can read the enrolled
branches before creating release artifacts.

The publication job records release availability before the consumer
certification job runs. To recover failed certification after publication,
follow the [consumer certification recovery guide](../development/consumer-certification.md)
to verify the existing release and reuse successful checks for matching
consumer commits.

The hosted `python-matrix.yml` workflow resolves an authorized consumer's
manifest at its exact commit. Build, unit and strict typing jobs use its
compatible patch versions on Ubuntu 24.04. Specialized validation uses the
highest compatible matrix version. Static validation continues to run
independently with the trusted documentation and module size policy.

The specialized static and correction gates use the same trusted registry to
select each consumer's module root and documentation check. Set `static` on
the consumer entry when enrolling it in these gates:

```toml
static = { root = "src/sample", docs = "docstrings", size_exceptions = false }
```

The documentation modes are `docstrings`, `interfaces`, and `none`.
Enabling size exceptions selects the consumer's `forge-ci-exceptions.toml`.
A static profile configures checks and does not grant correction or webhook
authorization.

## Preview and adopt consumers

From the central checkout, preview one or more consumers without creating
files, downloading release assets or posting credential probes.

```sh
forge-ci onboard owner/library
forge-ci onboard markisrt4/libMathForge markisrt4/libEarthForge
forge-ci onboard owner/math owner/earth --branch owner/earth=feature/geographic-asset-pipelines
```

### Choose an ecosystem profile

Onboarding resolves one profile for the whole batch. The explicit
`--profile NAME` option takes precedence over `FORGE_PROFILE`. Otherwise,
discovery matches the central GitHub origin and the owners of all targets.
It prefers the profile that manages the engine's `repositories.toml`.
Without a registry match, discovery considers profiles that explicitly
enroll the entire batch. A product profile can reference DevCore as its
distribution without managing the consumer registry.

When several profiles still match, an interactive preview asks for a name
or number. Redirected commands, CI, `--json`, `--preflight` and `--apply`
never prompt. They stop before contacting consumers and list preview
commands for the matching profiles. Choose one and repeat the same selection
when applying. Profile selection grants no repository or release permissions.

```sh
forge-ci --profile techforge onboard markisrt4/libMathForge markisrt4/libEarthForge
python -m forge_ci onboard markisrt4/libMathForge markisrt4/libEarthForge --profile techforge --json
```

The human preview shows the selected ecosystem. JSON records it as
`ecosystem_profile`. The separate `profile` field describes the consumer's
library or application layout. Validation commands retain their own
`--profile quick|smart|full|release` option.

### Review branches and adoption

Without a matching checkout, qualification uses the remote default branch.
Use `--branch NAME` for all targets or repeat `--branch owner/repo=NAME` for
individual targets. The preview lists the inspected commit, source roots,
workflow inventory and disabled enrollment. Release sync is proposed against
each remote default branch, even when qualifying a feature branch. Use
`--release-branch NAME` to override it or `--qualification-only` to omit it.
Review the release branch separately if its policy differs from qualification.

Discovery checks siblings of the central checkout, or direct children of
`--checkout-root DIR`, against GitHub origin and the selected commit.
Use `--checkout PATH` for a single explicit checkout. The selected ecosystem
profile supplies the distribution. An installed channel receipt supplies
the version and trusted SHA256 of SHA256SUMS. When unavailable, supply
`--distribution OWNER/DIST --version X.Y.Z --manifest-sha256 DIGEST`
from independent release evidence. A consumer's lock or wheel checksum
cannot establish trust. Use `--offline DIR` for local release assets.

`--dry-run` remains an alias for preview. Both `--preflight` and `--apply`
probe SSH and post credential probe statuses. They require
`FORGE_QUALITY_TOKEN`. Only standalone preflight accepts `--use-gh-auth`
for the developer's GitHub CLI credentials.

After review, `--apply` writes one local `repositories.toml.onboarding`.
The live registry stays unchanged. An identical proposal is reused.
Move any different proposal aside after review. To also edit consumer files,
use `--apply --adopt` for discovered checkouts or `--apply --checkout PATH`
for one explicit checkout. Review and commit the resulting files separately.

Adoption keeps existing project settings and workflows, reconciles the
managed section in AGENTS.md and verifies locked upgrades. Only recognized
installer bytes qualify for automatic replacement. Shared consumers use
shared sync. A local failure rolls back changes across the batch. Credential
probe statuses are external and remain visible. No probe certifies a revision.

Onboarding reads the local adoption branch and HEAD without switching branches.
A matching checkout supplies the default qualification branch. An explicit
`--branch` overrides that choice. Adoption requires an attached branch and
the exact qualification commit. Resolve any mismatch manually before applying.

The engine origin selects the release profile. The TechForge profile names
the public distribution separately from the source repository. Installed
receipts, authenticated publication records and stable GitHub asset metadata
can supply missing pins. The provider digest must identify SHA256SUMS.
Apply independently verifies the downloaded manifest, wheel and bootstrap.
Offline adoption needs local evidence or explicit pins.

Human previews summarize enrollment and adoption separately. Pass `--json`
for a single object or a list of repository plans with structured outcomes.
Exit 0 means the requested operation is ready or complete. An enrollment
preview may still list checkout prerequisites. Exit 1 indicates failed
credential probes and exit 2 means blocked or invalid input.

The inventory includes regular YAML files directly under `.github/workflows`
at the pinned revision. A placeholder directory does not count. For example,
MathForge needs a workflow proposal, while EarthForge keeps its existing
quality and geographic asset workflows. No workflow is dispatched.

## Independent documentation enforcement

Forge CI 0.10.3 resolves trusted per-consumer `documentation` booleans
(`doxygen_docstrings`, `interface_contracts`, `markdown_links`, and
`mermaid_legends`) independently. Python Doxygen and interface checks both
run when enabled; neither replaces the other. The older `static.docs` mode
remains supported as a compatibility default. Hosted static validation rejects
consumer configuration drift from the trusted registry, including disabled
validators. See [onboarding standards](onboarding-standards.md).


## Commit status reporting

Install the GitHub App on the consumer repositories and grant it
**Commit statuses: Read and write**. Accept any pending permission update
on the installation. An installation covering all repositories also covers
future repositories under the same owner.

In the private central Forge CI repository, set the Actions variable
`FORGE_STATUS_APP_CLIENT_ID` to the App's client ID and the Actions secret
`FORGE_STATUS_APP_PRIVATE_KEY` to the contents of an App private key PEM.
Configure both before merging the workflow change. Keep the private key in
central Actions secrets. The reporting job requests a short-lived token for
the authorized consumer alone, with commit-status write permission.

Keep `FORGE_QUALITY_TOKEN` for correction authorization and publication.
The onboarding service preflight still accepts an explicit credential and
does not authenticate with the App itself.

After merging, dispatch an authorized read-only full validation with status
reporting enabled. Confirm that the report job succeeds and
`Forge CI / validation` appears on the exact consumer commit. If token minting
fails, check the installation's repository access and approved permissions.

### Repository-local quality environments

Run the repository's bootstrap or setup entry point from the checkout.
The registered `forge-ci` command selects the checkout's `.venv-quality`
when it finds `forge-ci.toml`, including when a leading `--repo` selects
another checkout. Validation uses the selected environment read-only.

The release bootstrap reuses a compatible environment. If the existing
interpreter does not match the selected base Python or its native Termux
metadata is invalid, bootstrap moves that environment aside and rebuilds at
the original path. Bootstrap restores the prior environment if setup fails.
`QUALITY_PYTHON` selects the base interpreter explicitly.

Application installers can pass a dependency provisioning command to
`bootstrap_quality.sh` after the version, repository path, and `--`.
Bootstrap runs it with the repository environment first on `PATH`, before
committing the environment replacement. This keeps the project requirements
inside the recovery operation. Invalid metadata in a native Termux package
is reported before Forge CI writes a pip constraint. Repair that package
through the Termux package manager, then rerun repository setup.

### Fast pull request checks

Call `.github/workflows/fast-quality.yml` from your repository's push
workflow. Pin the reusable workflow to a reviewed Forge CI commit.
Use a per-push concurrency key so a later push cannot cancel checks for
the earlier one. Repositories that accept forks can also call it for
external pull requests.

```yaml
jobs:
  fast:
    permissions:
      contents: read
    uses: markisrt4/forge-devcore/.github/workflows/fast-quality.yml@FORGE_CI_COMMIT
```

The reusable job checks out the consumer's revision and uses its
`scripts/install_forge_ci.sh` to install the configured Forge CI version.
It runs Ruff and the documentation checks configured in `forge-ci.toml`
only on files changed in the push. It compares the previous and new branch
tips, or uses the default branch merge base for a new branch. Pull request
runs compare against the PR merge base. Manual runs check the latest commit. Markdown links can still point to unchanged files and anchors.
Set `docs-inventory: true` under `with` if the consumer provides
`ci/docs_inventory.py --check`. The generated index check runs when
Markdown is added, edited, moved, or deleted, or when the generator changes.
Repositories
without Python lint or documentation contracts can disable `ruff` or `docs`.

The job runs on a GitHub-hosted runner with a read-only token and no inherited
secrets. Keep tests, builds, and API reference generation in the full
validation workflow.

### Pytest failure summaries

When pytest fails, the terminal summary lists the reported failing test
IDs and their phases. Forge CI also includes this information in the
clipboard report. The retained diagnostic log contains the tracebacks.

If Forge CI stops a suite at its time limit, the summary shows the limit
and the last test still in progress, the last completed test, or that
pytest had not reported starting a test. An in-progress test ID is a
starting point for a focused rerun. A suite timeout can occur even when
every completed test passed.

The suite limit in `[testing].timeout` applies when `CI` or
`GITHUB_ACTIONS` is true. Local pytest runs have no suite deadline by
default. Set `[testing].local_timeout` to a positive number of seconds to
opt into a local deadline. In both environments, `faulthandler_timeout`
can print a stack trace for a slow test while allowing it to continue.

#### Optional draft PR Ruff corrections

Consumers can call `.github/workflows/ruff-autocorrect.yml` by pinned commit
from a `pull_request_target` workflow on their base branch. Use the
`opened`, `reopened`, `synchronize`, and `converted_to_draft` events. The
job accepts same-repository drafts and needs contents write, actions write,
and pull requests read. It checks out the draft as data and runs a pinned
Ruff without invoking the consumer's installer, hooks, or tests.

The job uses safe Ruff fixes and formatting on changed Python files, then
checks those files again. A correction commit is a direct descendant of
the checked head. It is published only while that draft still points to
the expected commit. The workflow credential's push does not itself
trigger GitHub Actions, so the job explicitly requests the consumer's
read-only micro workflow. The consumer must accept the `micro-only`
and `comparison-base` dispatch inputs. If the PR changes that workflow,
a maintainer can request the micro check after reviewing the workflow diff.

## Consumer agent instructions

Edit the shared body in `forge_ci/agent_policy.md`, bump `REVISION` in
`forge_ci/agent_policy.py` and run `forge-ci consumer sync --agents-only`
from the forge-devcore checkout using the updated CLI. Commit the generated
root section with the source. SHA256 covers the UTF-8 body with LF line
endings, including the final newline.

From a consumer checkout use `forge-ci consumer audit --agents-only` to
check the local package's revision, digest and content offline. Preview with
`forge-ci consumer diff --agents-only` and explicitly apply with
`forge-ci consumer sync --agents-only`. Keep local instructions outside
the markers. Repair ambiguous markers manually before syncing.

The regular consumer audit and sync include this section for both shared
and pinned consumers. Onboarding creates missing instructions and leaves
existing files for explicit synchronization.

## Local and hosted quality in 0.12.x

After platform-specific provisioning, run `forge-ci quality --check --plain`
once from the target checkout. The pinned consumer equivalent is
`bash ci/forge quality --check --plain`. Both select Full. Generated workflows
check out the PR head and run on non-draft opens, reopens, ready-for-review
and subsequent pushes. Existing consumer workflows require a later rollout.

| Explicit option | Scope |
| --- | --- |
| `--profile quick` | Local development without tests or Python packaging unless requested with `--with-build` for packaging |
| `--profile smart` | Configured development checks with eligible incremental reuse |
| `--profile full` | Complete configured suite without stage-result reuse |
| `--profile release` | Full plus release safeguards, including stricter pytest selection |

Keep separate release certification and affected-platform requirements.
The default for legacy `validate` remains Smart. The same `forge-ci.toml`
settings govern Python docstrings, interface contracts and Doxygen diagnostics
locally and on runners. Set either level to `error` to enforce it.

```toml
[severity]
documentation = "warning"
annotations = "warning"
```

Annotations include parameter and return tags. Type checking, malformed
source, broken links, missing tools and failed generation remain blocking.
Review the stage summary for passes, warnings, failures and skips. Execution
history records the profile, initial and final commit IDs and whether both
snapshots were clean. Full and Release fail on revision changes. Dirty or
unknown checkouts provide development diagnostics only.
