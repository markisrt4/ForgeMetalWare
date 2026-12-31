"""Versioned product release policy. No Git or hosted operations."""

import re
import tomllib
from pathlib import Path

from forge_core.ecosystem import Record
from forge_release.cli import version_tuple
from forge_release.registry import valid_repository

FILENAME = "forge-release.toml"

CERTIFICATION_INPUTS = "revision version publication_run release_id provenance_sha256 request_id"
_NAME = r"[A-Za-z0-9_][A-Za-z0-9_.-]*"


def table(value: object, label: str, required: str, optional: str = "") -> Record:
    """Reject omissions and typos instead of silently applying defaults."""
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a table")  # noqa: TRY004 - invalid contract
    missing = set(required.split()) - value.keys()
    unknown = value.keys() - set((required + " " + optional).split())
    if missing or unknown:
        raise ValueError(f"{label}: missing {sorted(missing)}, unsupported {sorted(unknown)}")
    return value


def name(value: object, label: str, pattern: str = _NAME) -> str:
    """Accept a single constrained identifier, never a path traversal."""
    if not isinstance(value, str) or not re.fullmatch(pattern, value) or ".." in value:
        raise ValueError(f"Invalid {label}: expected a safe, nonempty identifier")
    return value


def items(value: object, label: str) -> list[str]:
    """Require an explicit list without duplicates."""
    if not isinstance(value, list) or not value or not all(isinstance(v, str) for v in value):
        raise ValueError(f"{label} requires a nonempty string array")
    if len(set(value)) != len(value):
        raise ValueError(f"Duplicate {label}")
    return value


def branch(value: object) -> str:
    """Restrict refs to safe branch and tag components."""
    ref = name(value, "branch", r"[A-Za-z0-9_][A-Za-z0-9_./-]*")
    if ref == "HEAD" or any(
        not part or part.startswith(".") or part.endswith((".", ".lock")) for part in ref.split("/")
    ):
        raise ValueError(f"Unsafe branch {ref}")
    return ref


def local_file(root: Path, value: object) -> Path:
    """Accept only regular files beneath the root without traversing symlinks."""
    if not isinstance(value, str):
        raise ValueError("Expected a relative file path")  # noqa: TRY004 - invalid contract
    path = root
    for part in value.split("/"):
        name(part, "path component")
        path = path / part
        if path.is_symlink():
            raise ValueError(f"Unsafe symlink in {value}")
    if not path.is_file():
        raise ValueError(f"Missing repository file {value}")
    return path


def workflow(value: object) -> str:
    """Accept a workflow basename under .github/workflows."""
    return name(value, "workflow filename", r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.ya?ml")


def mapped_workflow(value: object, label: str, required: str, optional: str = "") -> str:
    """Require a one-to-one mapping from logical inputs to provider inputs."""
    spec = table(value, label, "workflow inputs")
    inputs = table(spec["inputs"], f"{label}.inputs", required, optional)
    names = [name(v, "workflow input", r"[A-Za-z_][A-Za-z0-9_-]*").lower() for v in inputs.values()]
    if len(names) != len(set(names)):
        raise ValueError(f"Ambiguous {label} input mappings")
    return workflow(spec["workflow"])


def product_version(root: Path, metadata: object) -> str:
    """Read one stable version from a text file or an explicit dotted TOML key."""
    spec = table(metadata, "version", "path", "key")
    path = local_file(root, spec["path"])
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".toml":
        key = name(spec.get("key"), "version.key", r"[\w-]+(?:\.[\w-]+)*")
        node: object = tomllib.loads(text)
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                raise ValueError(f"Missing version key {key} in {path.name}")
            node = node[part]
        if not isinstance(node, str):
            raise ValueError("Version metadata must be a string")
        text = node
    elif "key" in spec:
        raise ValueError("version.key requires a TOML file")
    else:
        text = text.strip()
    version_tuple(text)
    return text


def validate_artifacts(value: object, version: str) -> None:
    """Reject ambiguous names even after expansion or case folding."""
    if not isinstance(value, list) or not value:
        raise ValueError("At least one [[artifacts]] table is required")
    identities: set[str] = set()
    filenames: set[str] = set()
    for entry in value:
        asset = table(entry, "artifact", "id file verify")
        identity = name(asset["id"], "artifact id").casefold()
        pattern = asset["file"]
        if not isinstance(pattern, str):
            raise ValueError("Expected artifact filename")  # noqa: TRY004 - invalid contract
        filename = name(pattern.replace("{version}", version), "artifact filename").casefold()
        if identity in identities or filename in filenames:
            raise ValueError("Ambiguous artifact identity or filename")
        identities.add(identity)
        filenames.add(filename)
        checks = items(asset["verify"], "artifact verification")
        if set(checks) != {"sha256", "revision"}:
            raise ValueError("All artifacts require sha256 and revision verification")
        asset["verify"] = sorted(checks)


def validate(
    root: Path, data: Record, repository: str, *, builtin: bool = False, proposed: str | None = None
) -> str:
    """Validate the closed v1 vocabulary and resolve the candidate version."""
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        raise ValueError("Unsupported schema_version; expected integer 1")
    if isinstance(data.get("certification"), dict) and "inputs" in data["certification"]:
        data.setdefault("retirement", "after-certification")
    table(
        data,
        FILENAME,
        "schema_version repository version tag source_branches target "
        "qualification publication artifacts certification recovery retirement",
        "downstream cleanup consumer_qualification",
    )
    if not valid_repository(repository) or data["repository"] != repository:
        raise ValueError(f"Contract repository must match Git origin {repository}")
    version = product_version(root, data["version"])
    if proposed is not None:
        version_tuple(proposed)
        version = proposed
    tag = data["tag"]
    if not isinstance(tag, str) or tag.count("{version}") != 1:
        raise ValueError("tag must contain exactly one {version}")
    branch(tag.replace("{version}", version))
    branch(data["target"])
    sources = items(data["source_branches"], "source_branches")
    expanded: set[str] = set()
    for source in sources:
        if builtin and source == "*":
            continue
        rendered = branch(source.replace("{version}", version))
        if data["retirement"] == "after-certification" and rendered == data["target"]:
            raise ValueError("The integration target cannot be retired")
        if rendered in expanded:
            raise ValueError("Ambiguous source_branches after version expansion")
        expanded.add(rendered)
    data["source_branches"] = sorted(sources)
    gates = items(data["qualification"], "qualification")
    for gate in gates:
        workflow(gate)
    publish = mapped_workflow(
        data["publication"],
        "publication",
        "revision request_id",
        "version publish hosted_candidate"
        + (" candidate_run candidate_digest" if "consumer_qualification" in data else ""),
    )
    validate_artifacts(data["artifacts"], version)
    data["artifacts"].sort(key=lambda asset: asset["id"])
    cert = table(data["certification"], "certification", "workflow job", "inputs")
    certify = workflow(cert["workflow"])
    name(cert["job"], "independent certification job")
    if "inputs" in cert:
        if builtin:
            raise ValueError("DevCore certification uses the built-in publication strategy")
        mapped_workflow(
            {"workflow": certify, "inputs": cert["inputs"]},
            "certification",
            CERTIFICATION_INPUTS,
        )
    recover = mapped_workflow(
        data["recovery"],
        "recovery",
        "original_run version request_id",
        "retry_run revision certification_only",
    )
    if publish in gates or recover in gates or recover in {publish, certify}:
        raise ValueError("Publication and recovery must be separate from qualification")
    if not builtin and (publish == certify or certify in gates):
        raise ValueError("Independent certification requires a separate workflow")
    if "consumer_qualification" in data:
        if builtin or "downstream" in data:
            raise ValueError("Consumer qualification is independent of synchronization")
        spec = table(
            data["consumer_qualification"],
            "consumer qualification",
            "registry workflow artifact policies",
        )
        local_file(root, spec["registry"])
        name(spec["artifact"], "candidate archive")
        if workflow(spec["workflow"]) not in gates or not isinstance(spec["policies"], dict):
            raise ValueError("Expected candidate qualification gate and consumer policies")
        if not {"candidate_run", "candidate_digest"} <= data["publication"]["inputs"].keys():
            raise ValueError("Publication must accept the qualified candidate run and digest")
    if "downstream" in data:
        sync = table(data["downstream"], "downstream", "registry job")
        local_file(root, sync["registry"])
        name(sync["job"], "synchronization job")
    if "cleanup" in data:
        cleanup = table(data["cleanup"], "cleanup", "local remote")
        if (
            any(type(v) is not bool for v in cleanup.values())
            or data["retirement"] != "after-certification"
            or not any(cleanup.values())
        ):
            raise ValueError("Select local or remote cleanup after certification")
    if data["retirement"] not in ("keep", "after-certification"):
        raise ValueError("retirement must be keep or after-certification")
    return version


def devcore(repository: str, policy: Record) -> Record:
    """Describe the existing immutable package, pin synchronization and certification jobs."""
    rules = policy["policy"]
    return {
        "schema_version": 1,
        "repository": repository,
        "version": {"path": "pyproject.toml", "key": "project.version"},
        "tag": "v{version}",
        "source_branches": ["*"],
        "target": rules.get("branch"),
        "qualification": rules.get("qualification"),
        "publication": {
            "workflow": "package-release.yml",
            "inputs": {
                "revision": "expected_sha",
                "request_id": "request_id",
                "publish": "publish",
                "hosted_candidate": "hosted_candidate",
            },
        },
        "artifacts": [
            {"id": identity, "file": filename, "verify": ["sha256", "revision"]}
            for identity, filename in (
                ("wheel", "forge_ci-{version}-py3-none-any.whl"),
                ("bootstrap", "bootstrap_quality.sh"),
            )
        ],
        "certification": {"workflow": "package-release.yml", "job": "certify"},
        "recovery": {
            "workflow": "resume-release.yml",
            "inputs": {
                "version": "version",
                "original_run": "certification_run_id",
                "request_id": "request_id",
                "retry_run": "retry_run",
                "certification_only": "certification_only",
            },
        },
        "downstream": {"registry": "repositories.toml", "job": "publish"},
        "retirement": "keep",
    }
