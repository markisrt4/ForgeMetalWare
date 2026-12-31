"""Persist release observations, reservations and immutable local validation records."""

import hashlib
import hmac
import json
import os
import platform
import re
import sqlite3
import subprocess
import sys
import time
import tomllib
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from forge_core.ecosystem import Record, location
from forge_core.platform import tool_version


def database() -> sqlite3.Connection:
    """Share durable execution storage across checkouts and restarts."""
    base = location()
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = base / "release.sqlite3"
    if path.is_symlink():
        raise ValueError("Unsafe release state")
    db = sqlite3.connect(path, timeout=10)
    os.chmod(path, 0o600)
    db.execute("CREATE TABLE IF NOT EXISTS operations (token TEXT PRIMARY KEY)")
    db.execute("CREATE TABLE IF NOT EXISTS observations (kind TEXT, scope TEXT, body TEXT)")
    return db


def reserve(token: str) -> None:
    """Prevent repeated non-idempotent control actions across concurrent sessions."""
    with closing(database()) as db, db:
        if not db.execute("INSERT OR IGNORE INTO operations VALUES(?)", (token,)).rowcount:
            raise ValueError("Operation already requested. Inspect current status")


_RECEIPTS = {
    "maintenance-retained",
    "validation-tree",
    "validation-attempt",
    "release-session",
    "candidate-publication",
    "release-progress",
    "release-downstream",
    "release-certification",
    "publication",
    "product-approval",
    "product-publication",
    "product-verified",
    "certification-request",
}


def receipt_signature(kind: str, scope: str, body: Record, key: bytes) -> str:
    """Prevent replay across repositories, versions or observation kinds."""
    return signature({"kind": kind, "scope": scope, "body": body}, key)


def record(kind: str, scope: str, data: Record) -> None:
    """Append observations without overwriting failures."""
    body = dict(data, observed=time.time())
    if kind in _RECEIPTS:
        body["_authenticated"] = True
    with closing(database()) as db, db:
        db.execute("INSERT INTO observations VALUES(?,?,?)", (kind, scope, json.dumps(body)))
        if kind in _RECEIPTS:
            db.execute(
                "CREATE TABLE IF NOT EXISTS receipt_heads "
                "(kind TEXT, scope TEXT, seal TEXT NOT NULL, PRIMARY KEY(kind, scope))"
            )
            db.execute(
                "INSERT OR REPLACE INTO receipt_heads VALUES(?,?,?)",
                (kind, scope, receipt_signature(kind, scope, body, secret())),
            )


def existing_database() -> sqlite3.Connection | None:
    """Inspect durable receipts without creating a store during planning."""
    path = location() / "release.sqlite3"
    if path.is_symlink():
        raise ValueError("Unsafe release state")
    if not path.exists():
        return None
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)


def latest(kind: str, scope: str, *, authenticated_only: bool = False) -> Record:
    """Retrieve the most recent observation for one exact scope."""
    connection = existing_database()
    if connection is None:
        return {}
    with closing(connection) as db:
        db.execute("BEGIN")
        row = db.execute(
            "SELECT body FROM observations WHERE kind=? AND scope=? ORDER BY rowid DESC LIMIT 1",
            (kind, scope),
        ).fetchone()
        body = dict(json.loads(row[0])) if row else {}
        authenticated = False
        if (
            kind in _RECEIPTS
            and db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='receipt_heads'"
            ).fetchone()
        ):
            head = db.execute(
                "SELECT seal FROM receipt_heads WHERE kind=? AND scope=?", (kind, scope)
            ).fetchone()
            if head:
                key = secret(location() / "qualification.key")
                if not hmac.compare_digest(head[0], receipt_signature(kind, scope, body, key)):
                    raise ValueError("Release receipt authentication failed")
                authenticated = True
        if kind == "certification-request" and row and not authenticated:
            raise ValueError("Unauthenticated certification request")
        if kind in _RECEIPTS and body.pop("_authenticated", False) and not authenticated:
            raise ValueError("Missing authenticated release receipt")
        return body if authenticated or not authenticated_only else {}


def fingerprint(data: Record) -> str:
    """Bind approvals to canonical, non-secret request digests."""
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def tooling() -> Record:
    """Record the resolved package and its trusted distribution manifest."""
    return {
        "version": tool_version(),
        "manifest": os.getenv("FORGE_PLATFORM_DIGEST", ""),
        "engine": hashlib.sha256(Path(__file__).with_name("cli.py").read_bytes()).hexdigest(),
    }


def checkout(root: Path) -> str:
    """Require a clean tracked, staged and untracked release checkout."""

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", "--no-replace-objects", "--no-optional-locks", *args], cwd=root, text=True
        ).strip()

    if git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("Release evidence requires a clean checkout")
    return git("rev-parse", "HEAD")


def environment_receipt(root: Path, python: Path) -> Record:
    """Observe the exact interpreter and executable versions used for validation."""
    output = subprocess.check_output(
        [
            str(python),
            "-I",
            "-c",
            (
                "import json; from pathlib import Path; "
                "from forge_core.toolchain import tool_versions; "
                "from forge_ci_engine.environment import fingerprint; "
                "from forge_core.qualification import provisioned_extras; "
                "from forge_ci.revisions import declarations, inspect, selected_extras; "
                "selection = provisioned_extras(Path.cwd()); "
                "extras = selected_extras(Path.cwd()) if selection is None else selection; "
                "from forge_ci.native_tools import probe; "
                "from forge_core.quality_environment import repository_language; "
                "tools = tool_versions(); "
                "native = ('clang-format','clang-tidy','cmake','ctest','clang','clang++','gcc','g++',"
                "'cc','c++') "
                "if repository_language(Path.cwd())!='python' else (); "
                "deps = [inspect(dep) for dep in declarations(Path.cwd(), extras).values()]; "
                "tools.update({name:probe(name).version for name in (*native,'doxygen')}); "
                "tools.update({'dependency:'+d.name:[d.version,d.revision,d.result] for d in deps}); "
                "print(json.dumps(dict(tools=tools, fingerprint=fingerprint(Path.cwd(), tools=tools, portable=True, selection=selection))))"
            ),
        ],
        cwd=root,
        text=True,
        timeout=60,
    )
    observed = dict(json.loads(output))
    if not observed.get("fingerprint") or not isinstance(observed.get("tools"), dict):
        raise ValueError("Incomplete qualification environment")
    return observed


def interpreter(root: Path) -> Path:
    """Resolve locally, never execute paths supplied by a receipt."""
    from forge_core.platform import project_environment
    from forge_core.quality_environment import selected_python

    runtime = Path(os.environ.get("FORGE_RUNTIME", sys.prefix))
    python = project_environment(root, runtime) / "bin/python"
    return python if python.exists() else selected_python(root) or Path(sys.executable)


def commit_tree(root: Path, revision: str) -> str:
    """Resolve an exact commit without accepting replacement objects or ref syntax."""
    if not re.fullmatch("[a-f0-9]{40}", revision):
        raise ValueError("Expected a full commit revision")
    tree = subprocess.check_output(
        ["git", "--no-replace-objects", "show", "-s", "--format=%H:%T", revision, "--"],
        cwd=root,
        text=True,
        timeout=15,
    ).strip()
    if not re.fullmatch(revision + ":[a-f0-9]{40}", tree):
        raise ValueError("Invalid commit tree identity")
    return tree.split(":")[1]


def release_severity(root: Path) -> Record:
    """Bind effective defaults as well as repository overrides and tool requirements."""
    from forge_core.documentation import DOCUMENTATION_WARNING
    from forge_core.quality_policy import (
        MANDATORY_RUFF_RULES,
        TOOL_VERSIONS,
        effective_severity,
        module_policy,
        warning_codes,
    )

    path = root / "forge-ci.toml"
    config = tomllib.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    levels = effective_severity(config, "release")
    mode, limit = module_policy(config.get("quality", {}))
    warnings = warning_codes(levels)
    native = {name: warnings.pop(name) for name in ("Native formatting", "C++ naming")}
    if mode == "advisory":
        warnings["Module size"] = 3
    if "warning" in (levels["documentation"], levels["annotations"]):
        for name in ("Doxygen contracts", "Interface contracts", "Doxygen generation"):
            warnings[name] = DOCUMENTATION_WARNING
        native["Native documentation"] = DOCUMENTATION_WARNING
    return {
        "version": 1,
        "levels": levels,
        "module_size": mode,
        "module_limit": limit,
        "mandatory_ruff": MANDATORY_RUFF_RULES,
        "tools": dict(TOOL_VERSIONS),
        "warnings": {"python": warnings, "native": native},
    }


def binding(root: Path, repository: str, sha: str) -> Record:
    """Bind a release gate to current local policy, runtime and dependency provenance."""
    from forge_core.quality_environment import repository_language
    from forge_release.registry import valid_repository

    if not valid_repository(repository) or checkout(root) != sha:
        raise ValueError("Repository or checkout revision changed")
    paths = ["forge-ci.toml", "forge-maintenance.toml", "repositories.toml", "pyproject.toml"]
    policy = {
        p: hashlib.sha256((root / p).read_bytes()).hexdigest()
        for p in paths
        if (root / p).is_file()
    }
    language = repository_language(root)
    environment = environment_receipt(root, interpreter(root))
    if "native" in adapters(language):
        from forge_core.quality_policy import BUILD_INPUTS

        names = (*BUILD_INPUTS, "CPPFLAGS", "CPATH", "LIBRARY_PATH", "PKG_CONFIG_PATH")
        environment = dict(
            environment, native_inputs=fingerprint({name: os.getenv(name) for name in names})
        )
    return {
        "repository": repository,
        "revision": sha,
        "tree": commit_tree(root, sha),
        "profile": "release",
        "clean": True,
        "language": language,
        "tooling": tooling(),
        "platform": [
            sys.platform,
            platform.machine(),
            platform.system(),
            os.environ.get("TERMUX_VERSION", ""),
        ],
        "policy": fingerprint(policy),
        "severity": release_severity(root),
        "environment": environment,
    }


def successful_stage(adapter: str, row: list[object], severity: Record | None = None) -> bool:
    """Accept only recognized advisory outcomes from the bound release execution."""
    name, outcome, code = row
    if type(code) is not int:
        return False
    if outcome == "PASS" and code == 0:
        return True
    if severity is not None:
        allowed = severity["warnings"][adapter]
        return (
            outcome == "WARN"
            and isinstance(name, str)
            and isinstance(allowed, dict)
            and allowed.get(name) == code
        )
    # Historical engines supported only these two advisory outcomes.
    return (
        adapter == "python"
        and outcome == "WARN"
        and ((name == "Ruff advisory lint" and code == 1) or (name == "Module size" and code == 3))
    )


def adapters(language: str) -> set[str]:
    """Return the mandatory local qualification adapters."""
    return {
        "python": {"python"},
        "cpp": {"native"},
        "c": {"native"},
        "mixed": {"python", "native"},
    }[language]


def check_stages(data: Record) -> None:
    stages = data.get("stages")
    expected = adapters(data["language"])
    if (
        not isinstance(stages, dict)
        or set(stages) != expected
        or data.get("stage_digest") != fingerprint(stages)
    ):
        raise ValueError("Missing qualification adapter")
    severity = data.get("severity")
    for adapter, rows in stages.items():
        required = (
            {"pytest", "Dependency revisions", "Tool preflight", "Environment preflight", "mypy"}
            if adapter == "python"
            else {"Native matrix", "Native formatting", "Native tests"}
        )
        if severity is not None and adapter == "python" and isinstance(rows, list):
            if any(
                isinstance(row, list) and row and str(row[0]).startswith("Ruff ") for row in rows
            ):
                required.update({"Ruff mandatory lint", "Ruff advisory lint", "Ruff formatting"})
        if (
            not isinstance(rows, list)
            or any(
                not isinstance(row, list)
                or len(row) != 3
                or not isinstance(row[0], str)
                or not successful_stage(adapter, row, severity)
                for row in rows
            )
            or not required.issubset(row[0] for row in rows)
        ):
            raise ValueError(f"Incomplete or unsuccessful {adapter} qualification")


def signature(data: Record, key: bytes) -> str:
    return hmac.digest(key, fingerprint(data).encode(), "sha256").hex()


def secret(path: Path | None = None) -> bytes:
    if path is None:
        path = location() / "qualification.key"
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            with os.fdopen(
                os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
            ) as stream:
                stream.write(os.urandom(32))
        except FileExistsError:
            pass
    if (
        path.is_symlink()
        or not path.is_file()
        or path.stat().st_mode & 0o077
        or path.stat().st_uid != os.getuid()
        or path.stat().st_size != 32
    ):
        raise ValueError("Expected a private 32-byte qualification key")
    return path.read_bytes()


def save(data: Record) -> None:
    record(
        "validation",
        f"{data['repository']}@{data['revision']}",
        dict(data, seal=signature(data, secret())),
    )


def verify(data: Record, expected: Record) -> None:
    if (
        data.get("state") != "verified"
        or type(data.get("issued")) not in (int, float)
        or not 0 <= time.time() - data["issued"] <= 86400
    ):
        raise ValueError("Missing, failed or expired qualification")
    for key, value in expected.items():
        if (
            key == "tree"
            and "tree" not in data
            and "derived_from" not in data
            and "severity" not in expected
        ):
            # Pre-tree receipts remain usable only for their original exact revision.
            if data.get("revision") == expected.get("revision"):
                continue
        if key == "severity" and (
            not isinstance(data.get(key), dict) or fingerprint(data[key]) != fingerprint(value)
        ):
            raise ValueError("Qualification severity changed")
        if data.get(key) != value:
            raise ValueError(f"Qualification {key} changed")
    check_stages(data)


def _authenticated(repository: str, sha: str) -> Record:
    """Authenticate before interpreting any claim about equivalent content."""
    data = latest("validation", f"{repository}@{sha}")
    data.pop("observed", None)
    seal = data.pop("seal", None)
    if not isinstance(seal, str) or not hmac.compare_digest(
        signature(data, secret(location() / "qualification.key")).encode(), seal.encode()
    ):
        raise ValueError("Missing or untrusted release validation")
    attempt = latest("validation-attempt", f"{repository}@{sha}", authenticated_only=True)
    if attempt and attempt.get("state") != "verified":
        raise ValueError("Qualification interrupted or failed")
    return data


def _original(root: Path, expected: Record, source: str) -> Record:
    """Verify the original against today's inputs without extending its lifetime."""
    if not isinstance(source, str) or source == expected["revision"]:
        raise ValueError("Invalid qualification provenance")
    original = _authenticated(expected["repository"], source)
    if (
        "derived_from" in original
        or original.get("tree") != expected["tree"]
        or commit_tree(root, source) != expected["tree"]
    ):
        raise ValueError("Incompatible qualification provenance")
    verify(original, dict(expected, revision=source))
    require_reusable(original)
    return original


def require_local(repository: str, sha: str, *, root: Path | None = None) -> Record:
    """Only consume authenticated records for the current clean checkout."""
    data = _authenticated(repository, sha)
    root = root or Path.cwd()
    try:
        expected = binding(root, repository, sha)
        verify(data, expected)
        if "derived_from" in data:
            source = data["derived_from"]
            original = _original(root, expected, source)
            if data != dict(original, revision=sha, derived_from=source):
                raise ValueError("Derived qualification differs from its original")
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Cannot verify qualification: {exc}") from exc
    return data


def require_reusable(data: Record) -> None:
    """Apply extra provenance requirements only when skipping fresh execution."""
    if data.get("language") not in {"mixed", "cpp", "c"}:
        return
    environment = data["environment"]
    versions = environment.get("tools", {})
    required: tuple[str, ...] = (
        "clang-format",
        "clang-tidy",
        "cmake",
        "ctest",
        "cc",
        "gcc",
        "clang",
    )
    if data["language"] != "c":
        required += ("c++", "g++", "clang++")
    if (
        not environment.get("native_inputs")
        or not isinstance(versions, dict)
        or not all(isinstance(versions.get(key), str) and versions[key] for key in required)
    ):
        raise ValueError("Incomplete native toolchain provenance")
    # A path alone cannot authenticate the mutable contents of an external SDK.
    if any(
        os.getenv(key)
        for key in (
            "CC",
            "CXX",
            "CMAKE_PREFIX_PATH",
            "CMAKE_TOOLCHAIN_FILE",
            "SDKROOT",
            "PKG_CONFIG_PATH",
            "CPATH",
            "LIBRARY_PATH",
        )
    ):
        raise ValueError("Native toolchain or SDK overrides require fresh qualification")


def _reuse(root: Path, repository: str, sha: str) -> Record:
    """Derive only for a new revision, never over a failed or untrusted result."""
    scope = f"{repository}@{sha}"
    if latest("validation", scope) or latest("validation-attempt", scope):
        data = require_local(repository, sha, root=root)
        require_reusable(data)
        return data
    try:
        expected = binding(root, repository, sha)
        index = latest(
            "validation-tree", f"{repository}@{expected['tree']}", authenticated_only=True
        )
        source = index.get("revision")
        if not isinstance(source, str):
            raise ValueError("No equivalent qualification")
        original = _original(root, expected, source)
        if fingerprint(original) != index.get("digest"):
            raise ValueError("Original qualification changed")
        derived = dict(original, revision=sha, derived_from=source)
        verify(derived, binding(root, repository, sha))
        save(derived)
        return require_local(repository, sha, root=root)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Cannot verify equivalent qualification") from exc


def require_historical_local(repository: str, sha: str, version: str) -> Record:
    """Verify a supported predecessor using the candidate's existing interpreter."""
    root = Path.cwd()
    if (version, tool_version()) != ("0.12.11", "0.12.12"):
        raise ValueError("Unsupported historical qualification engine")
    python = interpreter(root)
    try:
        output = subprocess.check_output(
            [
                str(python),
                "-I",
                "-c",
                "import json,sys; from forge_release.evidence import require_local, tooling; "
                "assert tooling()['version'] == sys.argv[3]; "
                "print(json.dumps(require_local(sys.argv[1], sys.argv[2])))",
                repository,
                sha,
                version,
            ],
            cwd=root,
            text=True,
            timeout=120,
        )
        observed = json.loads(output)
        data = latest("validation", f"{repository}@{sha}")
        data.pop("observed", None)
        seal = data.pop("seal", None)
        if not isinstance(seal, str) or not hmac.compare_digest(
            signature(data, secret(location() / "qualification.key")), seal
        ):
            raise ValueError("Untrusted historical qualification")
        if observed != data or data["tooling"]["version"] != version:
            raise ValueError("Historical qualification identity mismatch")
        expected = binding(root, repository, sha)
        expected["tooling"] = data["tooling"]
        expected.pop("severity", None)  # The supported predecessor predates this policy.
        verify(data, expected)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"Cannot verify historical qualification: {exc}") from exc
    return data


def qualify(
    root: Path,
    repository: str,
    run: Callable[[], int],
    *,
    force: bool = False,
    plain: bool = False,
) -> int:
    """Collect the actual adapter results only during an unrestricted release run."""
    from forge_core.executions import Stage, qualification_stages
    from forge_core.live_report import LiveReport, StageEvent, active_report

    owner = active_report.get()

    def announce(message: str) -> None:
        if owner is None:
            print(message, flush=True)
        else:
            owner.maintenance(message)

    sha = checkout(root)
    if not force:
        try:
            receipt = _reuse(root, repository, sha)
        except ValueError as exc:
            announce(f"Revalidating | {exc}")
        else:
            report = owner or LiveReport(title="Release qualification", plain=plain)
            try:
                report.stage(StageEvent("Local qualification", "CACHED PASS"))
            finally:
                if owner is None:
                    report.close()
            source = receipt.get("derived_from")
            reason = f"equivalent tree from {source}" if source else "exact revision"
            announce(f"CACHED PASS | release qualification {sha} | {reason}")
            return 0
    else:
        announce("Revalidating | forced")
    announce(f"FRESH | release qualification {sha}")
    scope = f"{repository}@{sha}"
    attempt = {"started": time.time(), "forced": force}
    record("validation-attempt", scope, dict(attempt, state="running"))
    initial = binding(root, repository, sha)
    stages: dict[str, list[Stage]] = {}
    token = qualification_stages.set(stages)
    try:
        status = run()
        record("validation-attempt", scope, dict(attempt, state="failed" if status else "checking"))
    finally:
        qualification_stages.reset(token)
    if status:
        return status
    data: Record = dict(
        initial,
        state="verified",
        issued=time.time(),
        stages={k: [[n, o, c] for n, o, _, c in v] for k, v in stages.items()},
    )
    data["stage_digest"] = fingerprint(data["stages"])
    verify(data, binding(root, repository, sha))
    save(data)
    record("validation-attempt", scope, dict(attempt, state="verified"))
    record(
        "validation-tree",
        f"{repository}@{data['tree']}",
        {"revision": sha, "digest": fingerprint(data)},
    )
    return 0


def validate(
    root: Path,
    repository: str,
    *,
    force: bool = False,
    workers: str | None = None,
    plain: bool = False,
) -> int:
    """Share qualification with the project quality interpreter."""
    revision = checkout(root)
    python = interpreter(root)
    command = [
        str(python),
        "-I",
        "-m",
        "forge_ci",
        "validate",
        "--profile",
        "release",
        "--evidence-repository",
        repository,
    ]
    if plain:
        command.append("--plain")
    if force:
        command.extend(["--force", "--no-cache-results"])
    if workers is not None:
        command.extend(["--workers", workers])
    status = subprocess.call(
        command, cwd=root, stdout=sys.stderr, env=dict(os.environ, FORGE_CI_PYTHON=str(python))
    )
    if not status:
        if checkout(root) != revision:
            raise ValueError("Checkout changed during release qualification")
        require_local(repository, revision, root=root)
    return status


def transfer(root: Path, repository: str, path: Path, key_file: Path, *, receive: bool) -> None:
    """Transfer an authenticated, time-limited receipt without importing runtime paths."""
    sha = checkout(root)
    if key_file.resolve().is_relative_to(root.resolve()):
        raise ValueError("Keep qualification keys outside the checkout")
    key = secret(key_file)
    if not receive:
        data = require_local(repository, sha, root=root)
        with path.open("x") as stream:
            json.dump([data, signature(data, key)], stream)
        return
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 1048576:
        raise ValueError("Unsafe receipt")
    envelope = json.loads(path.read_bytes())
    if (
        not isinstance(envelope, list)
        or len(envelope) != 2
        or not isinstance(envelope[0], dict)
        or not isinstance(envelope[1], str)
        or not hmac.compare_digest(signature(envelope[0], key).encode(), envelope[1].encode())
    ):
        raise ValueError("Untrusted qualification import")
    data = envelope[0]
    if "derived_from" in data:
        raise ValueError("Transfer the original qualification instead of derived evidence")
    verify(data, binding(root, repository, sha))
    previous = latest("validation", f"{repository}@{sha}")
    if previous.get("observed", 0) > data["issued"]:
        raise ValueError("Newer local qualification exists")
    save(data)
