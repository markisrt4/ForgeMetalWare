# Command quick reference

Run commands from a trusted repository with its quality environment selected.

| Command | Purpose |
| --- | --- |
| `forge --version` | Identify shared CLI version |
| `forge-ci --version` | Identify installed quality CLI version |
| `forge-ci policy-preflight` | Check repository policy |
| `forge-ci doctor` | Check environment |
| `forge-ci setup` | Provision project dependencies and quality tools |
| `forge-ci setup-tools` | Provision quality tools |
| `forge-ci check` | Check lint and formatting policy |
| `forge-ci fix` | Apply safe corrections |
| `forge-ci types` | Static type or native analysis |
| `forge-ci test` | Run tests |
| `forge-ci test --list-tests` | List native tests |
| `forge-ci build` | Build project |
| `forge-ci docs` | Validate documentation |
| `forge-ci docs-build` | Build documentation |
| `forge-ci validate --profile quick --no-fix` | Quick read-only validation |
| `forge-ci validate --profile smart --no-fix` | Smart read-only validation |
| `forge-ci validate --profile full --no-fix` | Full read-only validation |
| `forge-clipboard --last` | Retrieve latest diagnostic |
| `forge-audit --help` | Discover security audit commands |
| `forge-release contract` | Inspect local release contract |
| `forge-release preflight --json` | Inspect hosted release readiness |
| `forge-release --help` | Discover release commands |

Use each command's `--help` for available options. Setup changes the environment; fix changes source files. Ordinary validation can apply corrections under maintenance policy; use `--no-fix` for read-only work. Builds and tests can create generated files. Release and publication operations require the applicable authorization. See [developer guide](developer-guide.md), [release contracts](release-contracts.md) and [security auditing](forge-audit.md).
