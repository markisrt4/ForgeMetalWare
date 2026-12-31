"""Read trusted repository activation policy."""

import re
import tomllib
from dataclasses import dataclass
from graphlib import TopologicalSorter
from pathlib import Path


def _repositories(path: Path) -> dict[str, object]:
    with path.open("rb") as stream:
        config = tomllib.load(stream)
    if type(config.get("schema_version")) is not int or config["schema_version"] != 1:
        raise ValueError("Unsupported repository registry schema")
    repositories = config.get("repositories")
    if not isinstance(repositories, dict):
        raise TypeError("Invalid repository registry")
    return repositories


def repository_entry(path: Path, repository: str) -> dict[str, object]:
    """Return an explicitly registered repository's trusted policy."""
    entry = _repositories(path).get(repository)
    if entry is None:
        raise ValueError("Unknown repository")
    if not isinstance(entry, dict):
        raise TypeError("Invalid repository registry entry")
    return entry


def execution_policy(registry: Path, repository: str) -> tuple[str, str]:
    """Read execution policy exclusively from the trusted engine registry."""
    entry = repository_entry(registry, repository)
    policy = entry.get("native_execution", {"runtime": "host"})
    if not isinstance(policy, dict):
        raise TypeError("Invalid native execution policy")
    runtime = policy.get("runtime")
    if runtime == "host" and policy.keys() == {"runtime"}:
        return "host", ""
    image = policy.get("image")
    if (
        runtime not in ("docker", "podman")
        or policy.keys() != {"runtime", "image"}
        or not isinstance(image, str)
        or not re.fullmatch(r"ghcr\.io/[a-z0-9][a-z0-9._/-]*@sha256:[a-f0-9]{64}", image)
        or ".." in image
        or "//" in image
    ):
        raise ValueError("Native execution requires an approved GHCR digest")
    return runtime, image


def permits(path: Path, repository: str, branch: str, *, agent: bool = False) -> bool:
    """Return whether a repository and explicitly enabled branch are enabled."""
    repositories = _repositories(path)
    entry = repositories.get(repository)
    if not isinstance(entry, dict):
        return False
    if agent:
        if entry.get("agent_dispatch", False) is not True:
            return False
        branches = entry.get("agent_branches", [])
        if not isinstance(branches, list) or not all(isinstance(item, str) for item in branches):
            raise ValueError("Agent validation requires explicit branches")
        return branch in branches
    if entry.get("enabled") is not True:
        return False
    branches = entry.get("branches")
    if not isinstance(branches, list) or not all(isinstance(item, str) for item in branches):
        raise ValueError("Enabled repository requires explicit branches")
    if "*" in branches:
        return branch not in {"main", "master"} and not branch.startswith("release/")
    return branch in branches or (
        "feature/*" in branches and branch.startswith("feature/") and len(branch) > 8
    )


def permits_validation(path: Path, repository: str) -> bool:
    """Allow manual validation of registered quality-workflow consumers."""
    try:
        entry = repository_entry(path, repository)
    except ValueError:
        return False
    return entry.get("adapter") == "python"


def permits_native_validation(path: Path, repository: str) -> bool:
    """Authorize native validation only through explicit trusted enrollment."""
    try:
        entry = repository_entry(path, repository)
    except ValueError:
        return False
    return entry.get("adapter") == "native" or entry.get("native_validation") is True


def valid_repository(repository: str) -> bool:
    """Check that a value can identify exactly one GitHub repository."""
    owner, separator, name = repository.partition("/")
    return (
        bool(separator)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}", owner) is not None
        and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name) is not None
        and name not in {".", ".."}
    )


def order(names: list[str], edges: dict[str, list[str]]) -> list[str]:
    """Require a closed, acyclic release graph rooted at the engine."""
    if set(edges) - set(names) or {"forge-ci", "ForgeMetalWare", "forge-devcore"}.intersection(
        names
    ):
        raise ValueError("Unknown release consumer")
    graph: TopologicalSorter[str] = TopologicalSorter()
    graph.add("forge-ci")
    for name in sorted(names):
        deps = edges.get(name, [])
        if not isinstance(deps, list) or not all(
            isinstance(dep, str) and dep in names for dep in deps
        ):
            raise ValueError("Unknown dependency")
        graph.add(name, "forge-ci", *sorted(deps))
    return list(graph.static_order())


def release_dependencies(path: Path) -> dict[str, list[str]]:
    """Read version-controlled consumer prerequisites shared by all release paths."""
    with path.open("rb") as stream:
        edges = tomllib.load(stream).get("release_dependencies", {})
    if not isinstance(edges, dict):
        raise TypeError("Invalid release dependencies")
    return {key: value for key, value in edges.items()}


def release_targets(path: Path, owner: str) -> list[tuple[str, str, str]]:
    """Return explicitly enrolled release targets and their pin layouts."""
    targets = []
    for repository, entry in _repositories(path).items():
        if not isinstance(entry, dict):
            raise TypeError("Invalid repository registry entry")
        if "release" not in entry:
            continue
        release = entry["release"]
        if not isinstance(release, dict) or release.keys() != {"branch", "pins"}:
            raise ValueError("Release enrollment requires branch and pins")
        branch, pins = release["branch"], release["pins"]
        if (
            not valid_repository(f"{owner}/{repository}")
            or not isinstance(branch, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]*", branch)
            or ".." in branch
            or "//" in branch
            or branch.endswith(("/", "."))
            or any(part.startswith(".") or part.endswith(".lock") for part in branch.split("/"))
            or pins not in ("installer", "application", "contract")
        ):
            raise ValueError("Invalid release enrollment")
        targets.append((repository, branch, pins))
    names = order([item[0] for item in targets], release_dependencies(path))
    return sorted(targets, key=lambda item: names.index(item[0]))


def release_impact(path: Path, producer: str, policies: dict[str, str]) -> list[dict[str, object]]:
    """Walk the validated registry in provider-first order, including ignored paths."""
    owner, _, product = producer.partition("/")
    targets = release_targets(path, owner)
    names = [key for key, _, _ in targets]
    if product not in names or len({key.casefold() for key in names}) != len(names):
        raise ValueError("Unknown or ambiguous release producer")
    edges = release_dependencies(path)
    reached = {product}
    result = []
    for key, branch, _ in targets:
        parents = edges.get(key, [])
        if len(set(parents)) != len(parents):
            raise ValueError("Duplicate release dependency")
        via = sorted(reached.intersection(parents))
        if not via:
            continue
        reached.add(key)
        mode = policies.get(key, "required")
        if mode not in ("required", "advisory", "deferred", "ignored"):
            raise ValueError(f"Invalid qualification policy for {key}")
        result.append(
            {
                "repository": f"{owner}/{key}",
                "branch": branch,
                "via": via,
                "direct": product in via,
                "policy": mode,
            }
        )
    if set(policies) - (reached - {product}):
        raise ValueError("Policy names an unaffected consumer")
    return result


def validate_roots(value: object, *, allow_dot: bool = False) -> list[str]:
    """Require distinct, canonical repository-relative paths."""
    if not isinstance(value, list) or not value:
        raise ValueError("Invalid source roots")
    for item in value:
        if not isinstance(item, str) or not (
            (allow_dot and item == ".")
            or re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_][A-Za-z0-9_.-]*)*", item)
        ):
            raise ValueError("Invalid source root")
    if len(set(value)) != len(value):
        raise ValueError("Duplicate source roots")
    return value


@dataclass(frozen=True)
class StaticRoots:
    """Trusted scopes for consumers with explicit language policy."""

    language: str
    modules: tuple[str, ...]
    native: tuple[str, ...]


def static_profile(path: Path, repository: str) -> tuple[str | StaticRoots, str, str]:
    """Keep the legacy single-root tuple and validate extended scopes strictly."""
    entry = _repositories(path).get(repository)
    if not isinstance(entry, dict):
        raise ValueError("Repository requires a trusted static profile")
    profile = entry.get("static")
    if not isinstance(profile, dict):
        raise ValueError("Repository requires a trusted static profile")
    docs = profile.get("docs")
    exceptions = profile.get("size_exceptions")
    keys = set(profile) - {"docs", "size_exceptions"}
    if docs not in ("docstrings", "interfaces", "none") or type(exceptions) is not bool:
        raise ValueError("Invalid static profile")
    if keys == {"root"} and entry.get("adapter") != "native":
        try:
            root = validate_roots([profile["root"]])[0]
        except ValueError as exc:
            raise ValueError("Invalid static profile") from exc
        return root, str(docs), "true" if exceptions else "false"
    language = profile.get("language")
    expected = {"language"}
    modules: tuple[str, ...] = ()
    native: tuple[str, ...] = ()
    if language in ("python", "mixed") and permits_validation(path, repository):
        expected.add("roots")
        modules = tuple(validate_roots(profile.get("roots")))
    elif language not in ("c", "cpp") or entry.get("adapter") != "native":
        raise ValueError("Invalid static profile adapter")
    elif docs != "none" or exceptions:
        raise ValueError("Native policy cannot require Python checks")
    if language != "python":
        if not permits_native_validation(path, repository):
            raise ValueError("Native validation is not authorized")
        expected.add("native_roots")
        native = tuple(validate_roots(profile.get("native_roots"), allow_dot=True))
    if keys != expected:
        raise ValueError("Invalid static profile")
    return StaticRoots(str(language), modules, native), str(docs), "true" if exceptions else "false"


def documentation_profile(path: Path, repository: str) -> tuple[bool, bool, bool, bool, str]:
    """Return independent trusted documentation gates, retaining legacy defaults."""
    entry = repository_entry(path, repository)
    _, legacy_docs, _ = static_profile(path, repository)
    policy = entry.get("documentation", {})
    if not isinstance(policy, dict) or policy.keys() - {
        "doxygen_docstrings",
        "interface_contracts",
        "markdown_links",
        "mermaid_legends",
        "mermaid_legend_class",
    }:
        raise ValueError("Invalid trusted documentation profile")
    defaults = {
        "doxygen_docstrings": legacy_docs == "docstrings",
        "interface_contracts": legacy_docs == "interfaces",
        "markdown_links": True,
        "mermaid_legends": True,
    }
    requirements: dict[str, bool] = {}
    for key, default in defaults.items():
        value = policy.get(key, default)
        if type(value) is not bool:
            raise ValueError(f"Invalid documentation requirement: {key}")
        requirements[key] = value
    legend = "forge-diagram-legend"
    if policy.get("mermaid_legend_class", legend) != legend:
        raise ValueError("Invalid trusted Mermaid legend class")
    return (
        requirements["doxygen_docstrings"],
        requirements["interface_contracts"],
        requirements["markdown_links"],
        requirements["mermaid_legends"],
        legend,
    )


def quality_extras(path: Path, repository: str) -> str:
    """Return trusted Python extras for hosted project provisioning."""
    entry = repository_entry(path, repository)
    extras = entry.get("quality_extras", ["dev", "quality"])
    if not isinstance(extras, list) or not all(
        isinstance(extra, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", extra)
        for extra in extras
    ):
        raise ValueError("Invalid quality extras")
    return ",".join(extras)


def quality_setup(path: Path, repository: str) -> str:
    """Return an approved legacy setup path or standard provisioning."""
    setup = repository_entry(path, repository).get("quality_setup", "standard")
    if setup not in (
        "standard",
        "ci/setup_quality_env.sh",
        "scripts/setup_quality_env.sh",
    ):
        raise ValueError("Invalid quality setup")
    return str(setup)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="List trusted repository release targets")
    parser.add_argument("registry", type=Path)
    parser.add_argument("owner", nargs="?")
    parser.add_argument("--static", metavar="REPOSITORY")
    parser.add_argument("--quality-extras", metavar="REPOSITORY")
    parser.add_argument("--quality-setup", metavar="REPOSITORY")
    parser.add_argument("--with-dependencies", action="store_true")
    args = parser.parse_args()
    if args.quality_setup is not None:
        print(quality_setup(args.registry, args.quality_setup))
    elif args.quality_extras is not None:
        print(quality_extras(args.registry, args.quality_extras))
    elif args.static is not None:
        scope, docs, exceptions = static_profile(args.registry, args.static)
        for source in (scope,) if isinstance(scope, str) else scope.modules:
            print("\t".join((source, docs, exceptions)))
    else:
        if args.owner is None:
            parser.error("release target listing requires an owner")
        dependencies = release_dependencies(args.registry)
        for target in release_targets(args.registry, args.owner):
            fields = list(target)
            if args.with_dependencies:
                fields.append(",".join(dependencies.get(target[0], [])))
            print("\t".join(fields))
