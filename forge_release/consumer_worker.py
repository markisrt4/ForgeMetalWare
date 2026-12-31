"""Run only inside the credential-free candidate qualification container."""

import hashlib
import inspect
import json
import os
import subprocess
import sys
import tarfile
from importlib import import_module
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

from forge_core.project_provision import provision
from forge_release.evidence import checkout, interpreter, validate


@runtime_checkable
class _GraphicsProbe(Protocol):
    def __call__(
        self,
        groups: tuple[Literal["runtime"], Literal["development"]],
        /,
        *,
        install: Literal[False],
    ) -> object: ...


def require_graphics() -> None:
    """Check the optional image API without authorizing package installation."""
    try:
        module = import_module("forge_platform.provisioning")
    except ImportError as exc:
        raise ValueError("Image lacks forge-platform graphics provisioning") from exc
    probe: object = getattr(module, "provision_graphics", None)
    if not isinstance(probe, _GraphicsProbe):
        raise ValueError("Image lacks provision_graphics")
    groups: tuple[Literal["runtime"], Literal["development"]] = ("runtime", "development")
    inspect.signature(probe).bind(groups, install=False)
    result = probe(groups, install=False)
    if (
        not isinstance(result, dict)
        or type(result.get("schema_version")) is not int
        or result["schema_version"] != 1
        or result.get("status") != "satisfied"
        or result.get("missing") != []
        or not isinstance(result.get("groups"), dict)
        or not all(result["groups"].get(group) for group in groups)
    ):
        raise ValueError("Incomplete forge-platform graphics environment")


def wheel_digest(python: Path, package: str) -> str:
    """Check the installed wheel origin, including after consumer provisioning and tests."""
    script = (
        "from importlib.metadata import distribution;import sys;"
        "print(distribution(sys.argv[1]).read_text('direct_url.json'))"
    )
    body = subprocess.check_output([str(python), "-I", "-c", script, package])
    return str(json.loads(body)["archive_info"]["hashes"]["sha256"])


def main(repository: str, revision: str, file: str, package: str, graphics: str) -> int:
    """Provision a private project and require evidence that the candidate was selected."""
    if graphics == "1":
        require_graphics()
    root = Path("/work/project")
    subprocess.run(
        ["git", "clone", "--no-local", "-b", "candidate", "/source", str(root)], check=True
    )
    if checkout(root) != revision:
        raise ValueError("Consumer checkout drift")
    os.chdir(root)
    artifact = Path("/assets") / file
    sdk = Path("/work/sdk")
    wheel = file.endswith(".whl")
    if not wheel:
        sdk.mkdir()
        with tarfile.open(artifact, "r:gz") as archive:
            for item in archive:
                if not (item.isfile() or item.isdir()):
                    raise ValueError("Unsafe SDK member")
                archive.extract(item, sdk, filter="data")
        os.environ.update(CMAKE_PREFIX_PATH=str(sdk), PKG_CONFIG_PATH=str(sdk / "lib/pkgconfig"))
    runtime = Path(sys.prefix)
    os.environ["FORGE_RUNTIME"] = str(runtime)
    provision(root, runtime)
    python = interpreter(root)
    if wheel:
        with artifact.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        subprocess.run(
            [
                str(python),
                "-I",
                "-m",
                "pip",
                "install",
                "--no-index",
                "--no-deps",
                "--force-reinstall",
                str(artifact),
            ],
            check=True,
        )
        if wheel_digest(python, package) != digest:
            raise ValueError("Candidate wheel was not installed")
    status = validate(root, repository, force=True, plain=True)
    if status or checkout(root) != revision:
        return 1
    if wheel:
        return int(wheel_digest(python, package) != digest)
    selected = [
        Path(line.partition("=")[2]).resolve(strict=True)
        for cache in root.rglob("CMakeCache.txt")
        for line in cache.read_text().splitlines()
        if line.startswith(f"{package}_DIR:PATH=")
    ]
    return int(not selected or any(not path.is_relative_to(sdk) for path in selected))


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
