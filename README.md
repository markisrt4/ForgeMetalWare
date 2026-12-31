# Forge DevCore

Forge DevCore provides development, validation, security auditing and release automation for Python, C and C++ repositories. The Python distribution is `forge-ci`.

## Start here

- [Getting started](docs/getting-started.md): install and run your first validation.
- [Developer guide](docs/developer-guide.md): configuration, Python and native workflows.
- [Configuration reference](docs/configuration.md).
- [Command quick reference](docs/commands.md): everyday commands and their effects.
- [Python development](docs/python.md) and [native development](docs/native.md).
- [Native testing](docs/native-testing.md): CTest, GoogleTest and GoogleMock.
- [Incremental Python testing](docs/incremental-python-testing.md).
- [Terminal reporting and diagnostics](docs/terminal-reporting.md).

## Repository and release maintenance

See the [0.12.13 single-session acceptance matrix](docs/releases/0.12.13.md).

See [0.12.12 engineering reports and acceptance](docs/releases/0.12.12.md).

See [Consumer drift and migration](docs/releases/0.12.3.md) for the shared and locked contracts.

- [Centralized CI and consumer onboarding](docs/centralized-ci.md).
- [Security auditing](docs/forge-audit.md).
- [Release management](docs/forge-release.md) and [release contracts](docs/release-contracts.md).
- [Dependency revision verification](docs/dependency-revisions.md).

## Forge DevCore source development

From a trusted source checkout on Linux or Termux, with Python 3.11 or newer and venv/pip available (install the Termux Ruff package first on Termux):

```sh
python -m forge_ci.bootstrap
python -m forge_ci.bootstrap --run forge-ci doctor
```

See [source development](docs/source-development.md) for details.

## Project history

- [Changelog](CHANGELOG.md)
- [Release notes](docs/releases/)
- [Roadmap](docs/roadmap.md)
- [Documentation maintenance](docs/documentation-maintenance.md)

Source: [forge-devcore](https://github.com/markisrt4/forge-devcore). Public distribution: [forge-ci-dist](https://github.com/markisrt4/forge-ci-dist).
