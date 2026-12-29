# Getting started

## Existing enrolled repository

Use the repository's documented bootstrap and pinned Forge CI version. Do not install from a moving branch. Activate its quality environment or use its repository-local launcher if provided.

```sh
forge-ci --version
forge-ci doctor
forge-ci setup
forge-ci validate --profile full --no-fix
```

For native-only projects use `forge-ci setup-tools` for tool provisioning. Setup may install dependencies; use only trusted repositories. Read-only validation does not apply source corrections.

## New repository

Follow [consumer onboarding](centralized-ci.md#onboard-a-new-python-consumer) for Python or [native configuration](developer-guide.md#native-c-and-c-validation) for C/C++. Use the pinned distribution and repository policy. For native tests see [native testing](native-testing.md).

## Everyday work

See the [command quick reference](commands.md). Run interactive commands directly, without piping through tee. Use `forge-clipboard --last` to retrieve retained diagnostics.

## Developing Forge DevCore

See [source development](developer-guide.md#forge-devcore-source-development).
