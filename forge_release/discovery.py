"""Read-only release discovery and exact binding to the current checkout."""

import argparse
import os
import re
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

from forge_core.ecosystem import Record, profile, profiles
from forge_core.platform import tool_version
from forge_release.contracts import FILENAME, branch, devcore, items, local_file, validate
from forge_release.evidence import fingerprint
from forge_release.registry import release_impact, valid_repository

BUILTIN = "builtin:devcore/v1"


def git(root: Path, *args: str, optional: bool = False) -> str:
    """Run a local Git query without optional index updates."""
    result = subprocess.run(
        ["git", "--no-optional-locks", *args],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if result.returncode:
        if optional:
            return ""
        raise ValueError(f"Cannot read Git {args[0]}; use a checkout with a GitHub origin")
    return result.stdout.strip()


def origin(root: Path) -> str:
    """Accept exact GitHub HTTPS and SSH remotes, never a lookalike host."""
    if Path(git(root, "rev-parse", "--show-toplevel")).resolve() != root.resolve():
        raise ValueError("Run release discovery at the repository root")
    url = git(root, "remote", "get-url", "origin")
    match = re.fullmatch(
        r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)(.+)", url
    )
    repository = match[1].removesuffix(".git") if match else ""
    if not valid_repository(repository):
        raise ValueError("Expected a GitHub owner/repository origin using HTTPS or SSH")
    return repository


def enrolled(policy: Record, repository: str) -> bool:
    """Match only explicit full destinations or named ecosystem entries."""
    if policy.get("provider") != "github":
        return False
    if policy.get("distribution") == repository:
        return True
    owner, _, product = repository.partition("/")
    return owner == policy.get("owner") and product in policy.get("repositories", {})


class AmbiguousProfile(ValueError):
    """Expose eligible names so each command can render its own retry syntax."""

    def __init__(self, repository: str, names: list[str]) -> None:
        self.names = names
        super().__init__(
            f"Ambiguous profiles for {repository}: {', '.join(names)}. Select --profile NAME."
        )


def onboarding_candidates(
    matches: dict[str, Record], repository: str, targets: tuple[str, ...]
) -> dict[str, Record]:
    """Prefer the engine's own registry over products using it as a distribution."""
    owners = {target.split("/")[0].casefold() for target in targets}
    eligible = {
        key: policy for key, policy in matches.items() if owners == {policy["owner"].casefold()}
    }
    if matches and not eligible:
        raise ValueError("No matching ecosystem profile owns all onboarding targets")
    registries = {
        key: policy
        for key, policy in eligible.items()
        if policy.get("distribution") == repository
        and policy.get("registry") == "repositories.toml"
    }
    if registries:
        return registries
    scoped = {
        key: policy
        for key, policy in eligible.items()
        if all(enrolled(policy, target) for target in targets)
    }
    return scoped or eligible


def enrolled_profiles(repository: str) -> dict[str, Record]:
    """Discover configured enrollments before applying operation-specific restrictions."""
    matches: dict[str, Record] = {}
    for key in sorted(profiles()):
        try:
            policy = profile(key)
        except (ValueError, KeyError, TypeError, AttributeError, OSError) as exc:
            raise ValueError(
                f"Cannot discover profile {key}; repair it or select --profile"
            ) from exc
        if enrolled(policy, repository):
            matches[key] = policy
    return matches


def select_profile(
    repository: str,
    explicit: str | None = None,
    *,
    interactive: bool = False,
    onboarding: tuple[str, ...] = (),
) -> tuple[str, Record]:
    """Honor CLI and environment overrides before considering automatic matches."""
    override = explicit or os.getenv("FORGE_PROFILE")
    if override:
        selected = profile(override)
        if onboarding and selected.get("provider") == "github":
            if not enrolled(selected, repository):
                raise ValueError(f"Profile {override} does not match engine {repository}")
            onboarding_candidates({override: selected}, repository, onboarding)
        return override, selected
    matches = enrolled_profiles(repository)
    if onboarding:
        matches = onboarding_candidates(matches, repository, onboarding)
    return choose_match(repository, matches, interactive=interactive, onboarding=bool(onboarding))


def choose_match(
    repository: str, matches: dict[str, Record], *, interactive: bool, onboarding: bool = False
) -> tuple[str, Record]:
    """Present only the profiles eligible for the requested operation."""
    if len(matches) > 1 and interactive:
        names = list(matches)
        for number, key in enumerate(names, 1):
            print(f"{number}. {key}")
        operation = "onboarding" if onboarding else "release"
        try:
            answer = input(f"Select {operation} profile by name or number: ").strip()
        except EOFError:
            raise AmbiguousProfile(repository, names) from None
        if answer not in matches and answer.isdecimal() and 1 <= int(answer) <= len(names):
            answer = names[int(answer) - 1]
        if answer not in matches:
            if onboarding:
                raise AmbiguousProfile(repository, names)
            raise ValueError("Choose a listed profile or pass --profile NAME")
        return answer, matches[answer]
    if len(matches) > 1:
        raise AmbiguousProfile(repository, list(matches))
    if matches:
        return next(iter(matches.items()))
    return "standalone", profile("standalone")


@dataclass(frozen=True)
class ReleaseContext:
    """A resolved product and ecosystem, with no implicit permission to publish."""

    profile_name: str
    override: str | None
    policy: Record
    contract: Record
    contract_source: str
    repository: str
    source: str
    revision: str
    version: str
    engine_version: str
    contract_digest: str
    policy_fingerprint: str

    @property
    def eligible(self) -> bool:
        """Check the exact branch after expanding the canonical version."""
        return self.contract_source == BUILTIN or self.source in {
            pattern.replace("{version}", self.version)
            for pattern in self.contract["source_branches"]
        }

    def describe(self) -> Record:
        """Return safe display fields without dumping user profile contents."""
        return {
            "profile": self.profile_name,
            "ecosystem": self.policy["name"],
            "distribution": self.policy.get("distribution"),
            "engine_version": self.engine_version,
            "repository": self.repository,
            "version": self.version,
            "tag": self.contract["tag"].replace("{version}", self.version),
            "source": self.source,
            "revision": self.revision,
            "target": self.contract["target"],
            "contract_source": self.contract_source,
            "contract_digest": self.contract_digest,
            "policy_fingerprint": self.policy_fingerprint,
            "source_eligible": self.eligible,
            "qualification": self.contract["qualification"],
            "version_metadata": self.contract["version"],
            "source_branches": self.contract["source_branches"],
            "publication": self.contract["publication"],
            "certification": self.contract["certification"],
            "recovery": self.contract["recovery"],
            "downstream": self.contract.get("downstream"),
            **(
                {"consumer_qualification": self.contract["consumer_qualification"]}
                if "consumer_qualification" in self.contract
                else {}
            ),
            "retirement": self.contract["retirement"],
            **(
                {"cleanup": self.contract.get("cleanup", {"local": True, "remote": True})}
                if self.contract["retirement"] == "after-certification"
                else {}
            ),
            "artifacts": [
                {**asset, "file": asset["file"].replace("{version}", self.version)}
                for asset in self.contract["artifacts"]
            ],
        }

    def require_enrollment(self) -> None:
        """Require explicit enrollment before contacting a hosted provider."""
        if not enrolled(self.policy, self.repository) or not self.policy.get("distribution"):
            raise ValueError(
                "Select a hosted --profile explicitly listing this product and distribution"
            )
        self.require_product_policy()

    def require_product_policy(self) -> None:
        """Never drop existing target or qualification constraints during enrollment."""
        product = self.policy.get("repositories", {}).get(self.repository.partition("/")[2], {})
        if self.contract_source != BUILTIN:
            if product.get("branch", self.contract["target"]) != self.contract["target"]:
                raise ValueError("Integration target differs from the configured product branch")
            if "qualification" in product:
                required = items(product["qualification"], "profile qualification")
                if not set(required).issubset(self.contract["qualification"]):
                    raise ValueError("Contract omits mandatory product qualification workflows")

    def require_eligible(self) -> None:
        """Check enrollment and the source of an existing candidate."""
        self.require_enrollment()
        if not self.eligible:
            raise ValueError(
                f"Source branch {self.source} is not eligible under {self.contract_source}"
            )
        if fingerprint(self.contract) != self.contract_digest:
            raise ValueError("Release contract changed; rediscover the candidate")

    def require_match(self, repository: str, source: str, revision: str, policy: Record) -> None:
        """Keep hosted observations scoped to the selected product and checkout."""
        if (self.repository, self.source, self.revision, self.policy) != (
            repository,
            source,
            revision,
            policy,
        ):
            raise ValueError("Release contract does not match the selected checkout and profile")
        self.require_eligible()

    def binding(self, target_revision: str) -> Record:
        """Only a complete, eligible plan can be submitted for exact approval."""
        self.require_eligible()
        if not re.fullmatch("[a-f0-9]{40}", target_revision):
            raise ValueError("A full target revision is required for approval")
        return dict(self.describe(), target_revision=target_revision)

    def verify_files(self, root: Path, *, include_quality: bool = False) -> None:
        """Reject ignored, untracked or locally substituted policy inputs."""
        paths = [self.contract["version"]["path"]]
        if include_quality:
            paths.append("forge-ci.toml")
        if self.contract_source != BUILTIN:
            paths.append(FILENAME)
        if "consumer_qualification" in self.contract:
            paths.append(self.contract["consumer_qualification"]["registry"])
        if "downstream" in self.contract:
            paths.append(self.contract["downstream"]["registry"])
        for path in paths:
            blob = subprocess.run(
                ["git", "--no-optional-locks", "cat-file", "blob", f"{self.revision}:{path}"],
                cwd=root,
                capture_output=True,
                timeout=10,
                check=False,
            )
            if blob.returncode or blob.stdout != local_file(root, path).read_bytes():
                raise ValueError(f"{path} must match the committed candidate revision")

    def recheck(self, root: Path, *, include_quality: bool = False) -> None:
        """Detect changes even when the selected profile lives outside Git."""
        current = resolve(root, self.override, self.repository)
        current.verify_files(root, include_quality=include_quality)
        if current != self:
            raise ValueError("Release policy or checkout changed; review a fresh plan")


def policy_identity(key: str, policy: Record, repository: str, digest: str, source: str) -> str:
    """Bind a profile to the release contract without depending on a live checkout."""
    return fingerprint(
        {
            "profile": key,
            "ecosystem": policy["name"],
            "provider": policy.get("provider", "local"),
            "owner": policy.get("owner"),
            "channels": policy.get("channels", {}),
            "distribution": policy.get("distribution"),
            "repository": repository,
            "enrolled": enrolled(policy, repository),
            "contract": digest,
            "source": source,
            "policy": policy.get("policy", {}),
            "product_policy": policy.get("repositories", {}).get(repository.partition("/")[2], {}),
            "platform": policy.get("platform", {}),
        }
    )


def resolve(root: Path, selected: str | None = None, expected: str = "") -> ReleaseContext:
    """Resolve local metadata without network calls, persistent state or approval."""
    repository = origin(root)
    if expected and repository != expected:
        raise ValueError(f"Requested repository {expected} differs from Git origin {repository}")
    key, policy = select_profile(repository, selected)
    path = root / FILENAME
    builtin = repository == policy.get("distribution") and enrolled(policy, repository)
    if path.exists() or path.is_symlink():
        if builtin:
            raise ValueError(f"{FILENAME} cannot override the built-in distribution safeguards")
        source = FILENAME
        try:
            contract = tomllib.loads(local_file(root, FILENAME).read_text(encoding="utf-8"))
        except ValueError as exc:
            raise ValueError(f"Cannot read {FILENAME}: {exc}") from exc
    elif builtin and policy.get("policy", {}).get("qualification"):
        source = BUILTIN
        contract = devcore(repository, policy)
    else:
        raise ValueError(
            f"No release contract for {repository}. Add {FILENAME} or select the distribution --profile."
        )
    try:
        version = validate(root, contract, repository, builtin=builtin)
    except ValueError as exc:
        raise ValueError(f"Invalid {source}: {exc}") from exc
    ref = git(root, "branch", "--show-current")
    if not ref:
        raise ValueError("Release discovery requires a named source branch")
    revision = git(root, "rev-parse", "--verify", "HEAD^{commit}")
    if not re.fullmatch("[a-f0-9]{40}", revision):
        raise ValueError("Expected a full source commit SHA")
    if "consumer_qualification" in contract:
        import hashlib

        spec = contract["consumer_qualification"]
        registry = local_file(root, spec["registry"])
        spec["registry_sha256"] = hashlib.sha256(registry.read_bytes()).hexdigest()
        spec["consumers"] = release_impact(registry, repository, spec["policies"])
    digest = fingerprint(contract)
    identity = policy_identity(key, policy, repository, digest, source)
    return ReleaseContext(
        key,
        selected,
        policy,
        contract,
        source,
        repository,
        branch(ref),
        revision,
        version,
        tool_version(),
        digest,
        identity,
    )


def diagnostics(root: Path, context: ReleaseContext) -> Record:
    """Report a cached origin ref as a hint only, never as hosted evidence."""
    target = context.contract["target"]
    cached = git(
        root, "rev-parse", "--verify", f"refs/remotes/origin/{target}^{{commit}}", optional=True
    )
    return dict(
        context.describe(),
        target_revision=cached or None,
        target_revision_source="local tracking ref" if cached else "unknown",
        enrolled=enrolled(context.policy, context.repository),
        execution="DevCore"
        if context.contract_source == BUILTIN
        else "contract-driven release"
        if "inputs" in context.contract["certification"]
        else "publication only",
    )


def command_policy(
    args: argparse.Namespace, root: Path, has_contract: bool
) -> tuple[ReleaseContext | None, Record]:
    """Resolve local product commands while preserving explicit remote administration."""
    if args.action in {"contract", "preflight", "prepare-release", "release"} or (
        has_contract and args.action == "candidate"
    ):
        context = resolve(root, args.profile, args.repository)
        if args.branch and args.branch != context.source:
            raise ValueError("Requested source branch differs from the checkout")
        if args.revision and args.revision != context.revision:
            raise ValueError("Requested revision differs from the checkout")
        if args.version and args.version != context.version:
            raise ValueError("Requested version differs from canonical product metadata")
        if context.contract_source != BUILTIN and (
            args.action == "prepare-release"
            or (args.action == "release" and "inputs" not in context.contract["certification"])
        ):
            raise ValueError(
                "Independent release requires mapped certification and the full release operation"
            )
        args.repository = context.repository
        args.branch = context.source
        args.revision = context.revision
        return context, context.policy

    local_actions = {"resume-certification", "resume", "watch", "status", "workflows", "releases"}
    discover = args.action in local_actions and (
        has_contract or not (args.profile or os.getenv("FORGE_PROFILE"))
    )
    if not args.repository and (discover or args.action == "validate" and has_contract):
        repository = origin(root)
        _, policy = select_profile(repository, args.profile)
        if discover and not enrolled(policy, repository):
            raise ValueError(
                "No matching hosted profile. Specify --repository or select --profile."
            )
        args.repository = repository
    else:
        policy = profile(args.profile)
    args.repository = args.repository or policy.get("distribution", "")
    return None, policy
