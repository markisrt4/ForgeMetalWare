"""Dispatch specialized commands before parsing quality options."""

import sys
from pathlib import Path

from forge_ci.github_tools import main as github_main


def setup_options(arguments: list[str]) -> list[str] | None:
    """Recognize setup before dashboard, environment or shared runtime selection."""
    index = 2 if arguments[:1] == ["--repo"] else 0
    if arguments and arguments[0].startswith("--repo="):
        index = 1
    if arguments[index : index + 1] == ["consumer-setup"]:
        return arguments[index + 1 :]
    return None


def onboarding_options(arguments: list[str]) -> list[str]:
    """Route root ecosystem selectors only for onboarding, leaving quality profiles intact."""
    if "onboard" not in arguments:
        return arguments
    prefix = arguments.copy()
    repo: list[str] = []
    profiles: list[str] = []
    while prefix and prefix[0] != "onboard":
        option, equals, value = prefix.pop(0).partition("=")
        if option not in ("--repo", "--profile") or (not equals and not prefix):
            return arguments
        if not equals:
            value = prefix.pop(0)
            if value.startswith("-"):
                return arguments
        if option == "--repo":
            if repo:
                return arguments
            repo = ["--repo", value]
        else:
            profiles.append("--profile=" + value)
    return [*repo, "onboard", *profiles, *prefix[1:]] if prefix else arguments


def dispatch(arguments: list[str]) -> int | None:
    """Return a specialized command result, or defer to quality parsing."""
    arguments = onboarding_options(arguments)
    action_index = 2 if arguments[:1] == ["--repo"] else 0
    if arguments and arguments[0].startswith("--repo="):
        arguments = ["--repo", arguments[0].partition("=")[2], *arguments[1:]]
        action_index = 2
    if arguments[action_index:] in (["version"], ["--version"], ["-V"]):
        from forge_ci.environment_health import report_version

        return report_version(Path(arguments[1]).resolve() if action_index else Path.cwd())
    if arguments[action_index : action_index + 1] == ["docs-generate"]:
        from forge_ci.native_doc_generation import main as generate_docs

        root = Path(arguments[1]).resolve() if action_index else Path.cwd()
        return generate_docs(root, arguments[action_index + 1 :])
    if arguments[action_index : action_index + 1] in (["consumer"], ["consumer-setup"]):
        from forge_ci import consumer

        root = Path(arguments[1]).absolute() if action_index else Path.cwd()
        if arguments[action_index] == "consumer-setup":
            return consumer.setup_command(root, arguments[action_index + 1 :])
        return consumer.main(root, arguments[action_index + 1 :])
    if arguments[action_index : action_index + 1] == ["metrics"]:
        from forge_ci.metrics import main as metrics_main

        root = Path(arguments[1]).resolve() if action_index else Path.cwd()
        return metrics_main(root, arguments[action_index + 1 :])
    if arguments[action_index : action_index + 1] in (["repositories"], ["onboard"]):
        from forge_ci.onboarding import main as onboarding_main

        root = Path(arguments[1]).resolve() if action_index else Path.cwd()
        return onboarding_main(arguments[action_index:], root=root)
    if arguments[action_index : action_index + 1] == ["dependencies"]:
        from forge_ci.revisions import main as revisions_main

        root = Path(arguments[1]).resolve() if action_index else Path.cwd()
        return revisions_main(arguments[action_index + 1 :], root=root)
    if arguments[action_index : action_index + 1] == ["report"]:
        from forge_ci.run_report import main as report_main

        return report_main(arguments[action_index + 1 :])
    if arguments[action_index : action_index + 1] in (
        ["open-pr"],
        ["pr"],
        ["watch-ci"],
        ["ci-logs"],
    ):
        return github_main(arguments)
    from forge_ci import capabilities

    action = arguments[action_index] if len(arguments) > action_index else ""
    if action in capabilities.REPORTS or action in {"capabilities", "governance"}:
        root = Path(arguments[1]).resolve() if action_index else Path.cwd()
        options = arguments[action_index + 1 :]
        if "--repo" in options and action in capabilities.REPORTS and not action_index:
            index = options.index("--repo")
            if len(options) > index + 1:
                root = Path(options[index + 1]).resolve()
                options = options[:index] + options[index + 2 :]
        try:
            return capabilities.dispatch(root, action, options)
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
            print(f"Unable to read {action} inputs ({type(exc).__name__})", file=sys.stderr)
            return 2
    return None
