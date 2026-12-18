"""Advisory source inventory of Git working trees. Never clone or change branches."""

import argparse
import contextlib
import hashlib
import io
import json
import os
import re
import subprocess
import tomllib
from collections import Counter, defaultdict
from datetime import UTC, datetime
from importlib import import_module, metadata
from pathlib import Path
from typing import Any

from forge_ci.metrics_analysis import analyze, coverage, ratio
from forge_ci.source_policy import FIRST, category, source_name
from forge_design import VERSION


def git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.DEVNULL)


def measure(
    root: Path,
    groups: dict[str, list[str]],
    unique: dict[str, int],
    identity_name: str | None = None,
) -> dict[str, Any]:
    """Measure regular Git-visible files without following symlinks."""
    if root.is_symlink():
        return {"status": "unavailable", "reason": "symlink checkout"}
    if not (root / ".git").exists():
        return {
            "status": "missing",
            "reason": "not a Git checkout" if root.exists() else "checkout absent",
        }
    label = identity_name or root.name
    revision = git(root, "rev-parse", "HEAD").decode().strip()
    branch = git(root, "rev-parse", "--abbrev-ref", "HEAD").decode().strip()
    names = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
    analyzer = import_module("pygount.analysis")
    fingerprint = hashlib.sha256()
    categories: Counter[str] = Counter()
    totals: Counter[str] = Counter()
    dimensions: dict[str, dict[str, Counter[str]]] = {
        key: defaultdict(Counter) for key in ("language", "category", "component")
    }
    exclusions: dict[str, str] = {}
    unknown: list[str] = []
    unknown_types: Counter[str] = Counter()
    links: dict[str, str] = {}
    aliases: dict[str, str] = {}
    regular: set[str] = set()
    hygiene = []
    oversized: dict[str, int] = {}
    structures: dict[str, Any] = {}
    tracked = set(git(root, "ls-files", "-z", "--cached").split(b"\0"))
    for raw in sorted(set(names.split(b"\0")) - {b""}):
        relative = Path(os.fsdecode(raw))
        file = root / relative
        relative_name = relative.as_posix()
        try:
            if file.parent.resolve() != file.parent:
                exclusions[relative_name] = "indirect parent"
                continue
            if file.is_symlink():
                target = os.readlink(file)
                fingerprint.update(raw + b"\0link\0" + hashlib.sha256(os.fsencode(target)).digest())
                if Path(target).is_absolute() or ".." in Path(target).parts:
                    exclusions[relative_name] = "unverified link destination"
                else:
                    links[relative_name] = (relative.parent / target).as_posix()
                continue
            if file.resolve() != file:
                exclusions[relative_name] = "indirect path"
                continue
            if not file.is_file():
                exclusions[relative_name] = "absent or nonregular"
                continue
            if file.stat().st_size > 8 * 1024**2:
                if raw in tracked:
                    hygiene.append(relative_name)
                exclusions[relative_name] = "over 8 MiB"
                continue
            if relative.name.lower().endswith((".keystore.b64", ".keystore", ".jks")):
                categories["signing-material"] += 1
                fingerprint.update(raw + b"\0signing-material\0")
                hygiene.append(relative_name)
                continue
            content = file.read_bytes()
            regular.add(relative_name)
        except (OSError, RuntimeError):
            exclusions[relative_name] = "unreadable"
            continue
        digest = hashlib.sha256(content).hexdigest()
        fingerprint.update(raw + b"\0" + digest.encode())
        kind = category(relative, content[:1024])
        categories[kind] += 1
        if kind == "unclassified":
            unknown.append(relative_name)
            unknown_types[relative.suffix.lower() or "(no extension)"] += 1
        if raw in tracked and (
            kind in {"build", "runtime", "generated", "vendored"} or len(content) > 2 * 1024**2
        ):
            hygiene.append(str(relative))
        if kind not in FIRST or not content:
            continue
        if b"\0" in content[:4096]:
            exclusions[relative_name] = "binary source candidate"
            continue
        try:
            content.decode("utf-8")
        except UnicodeDecodeError:
            exclusions[relative_name] = "non-UTF-8"
            continue
        lexer_path = file.with_name(source_name(relative, content[:1024]))
        if not analyzer.has_lexer(str(lexer_path)):
            exclusions[relative_name] = "unsupported language"
            continue
        record = analyzer.SourceAnalysis.from_file(
            str(lexer_path), label, encoding="utf-8", file_handle=io.BytesIO(content)
        )
        if not record.is_countable:
            if record.state.name == "generated":
                categories[kind] -= 1
                categories["generated"] += 1
            else:
                exclusions[relative_name] = "pygount " + record.state.name
            continue
        counts = {
            "source": record.source_count,
            "comments": record.documentation_count,
            "blank": record.empty_count,
            "files": 1,
        }
        totals.update(counts)
        for field, value in [
            ("language", record.language),
            ("category", kind),
            ("component", relative.parts[0] if len(relative.parts) > 1 else "(root)"),
        ]:
            dimensions[field][value].update(counts)
        identity = f"{label}/{relative}"
        unique.setdefault(digest, record.source_count)
        if record.source_count >= 5:
            groups["sha256:" + digest].append(identity)
        lines = len(content.splitlines())
        if lines > 500:
            oversized[relative_name] = lines
        if relative.suffix == ".py":
            details = analyze(content, digest)
            for key, line in details.pop("blocks", []):
                groups["python-body:" + key].append(f"{identity}:{line}")
            structures[relative_name] = details
    for link, destination in links.items():
        if destination in regular and destination not in exclusions:
            aliases[link] = destination
            categories["alias"] += 1
        else:
            exclusions[link] = "target not independently inventoried"
    reasons = []
    if exclusions:
        reasons.append(f"{len(exclusions)} omitted")
    if unknown:
        reasons.append(f"{len(unknown)} unclassified")
    if not totals["files"]:
        reasons.append("no measurable first-party source")
    return {
        "status": "partial" if reasons else "measured",
        "reason": ", ".join(reasons),
        "aliases": aliases,
        "unclassified": unknown,
        "unknown_extensions": unknown_types,
        "omission_reasons": exclusions,
        "revision": revision,
        "branch": branch,
        "dirty": bool(git(root, "status", "--porcelain")),
        "fingerprint": fingerprint.hexdigest(),
        "categories": categories,
        "totals": totals,
        "breakdown": dimensions,
        "omitted": list(exclusions),
        "hygiene": hygiene,
        "oversized": oversized,
        "python_structure": structures,
        "test_to_production": ratio(dimensions["category"]),
        "existing_coverage_percent_unverified": coverage(root),
    }


def main(root: Path, arguments: list[str]) -> int:
    """Render a local snapshot or a sibling checkout inventory."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--explain",
        action="store_true",
        help="List unresolved files and omission reasons",
    )
    parser.add_argument(
        "--checkout",
        action="append",
        default=[],
        metavar="NAME=PATH",
        help="Use an existing local checkout for a registered sibling",
    )
    parser.add_argument("--ecosystem", action="store_true")
    parser.add_argument("--registry", type=Path, default=root / "repositories.toml")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true")
    output.add_argument("--markdown", action="store_true")
    parser.add_argument("--clipboard", action="store_true")
    parser.add_argument("--duplicates", action="store_true")
    parser.add_argument("--compare", type=Path)
    args = parser.parse_args(arguments)
    try:
        tool = metadata.version("pygount")
    except metadata.PackageNotFoundError:
        parser.error("Install the metrics extra")
    if tool != "3.1.0":
        parser.error("Install pygount==3.1.0")
    names = {root.name}
    if args.ecosystem:
        for name in tomllib.loads(args.registry.read_text())["repositories"]:
            if not re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]*", name):
                parser.error("Invalid registry name")
            names.add(name)
    locations: dict[str, Path] = {}
    for mapping in args.checkout:
        repo_name, separator, location = mapping.partition("=")
        if (
            not separator
            or not location
            or repo_name not in names
            or repo_name == root.name
            or repo_name in locations
        ):
            parser.error(
                "--checkout requires a distinct registered sibling NAME=PATH with --ecosystem"
            )
        locations[repo_name] = Path(location).expanduser().absolute()
    directories = {name: locations.get(name, root.parent / name) for name in names}
    if len({directory.resolve() for directory in directories.values()}) != len(names):
        parser.error("A checkout cannot represent multiple repositories")
    groups: dict[str, list[str]] = defaultdict(list)
    unique: dict[str, int] = {}
    repos: dict[str, Any] = {}
    for name in sorted(names):
        local: dict[str, list[str]] = defaultdict(list)
        hashes: dict[str, int] = {}
        try:
            repos[name] = measure(directories[name], local, hashes, name)
        except (OSError, ValueError, subprocess.CalledProcessError):
            repos[name] = {
                "status": "unavailable",
                "reason": "Git or measurement error",
            }
            continue
        unique.update(hashes)
        for key, paths in local.items():
            groups[key].extend(paths)
    totals: Counter[str] = Counter()
    for repo in repos.values():
        totals.update(repo.get("totals", {}))
    report: dict[str, Any] = {
        "schema": 1,
        "classification": 4,
        "timestamp": datetime.now(UTC).isoformat(),
        "forge": metadata.version("forge-ci"),
        "design": VERSION,
        "pygount": tool,
        "repositories": repos,
        "totals": totals,
        "exact_unique_source": sum(unique.values()),
        "complete": all(item["status"] == "measured" for item in repos.values()),
    }
    if args.duplicates:
        report["duplicates"] = {key: paths for key, paths in groups.items() if len(paths) > 1}
    if args.compare:
        old = json.loads(args.compare.read_text())
        if any(old.get(k) != report[k] for k in ("schema", "classification", "pygount")):
            parser.error("Incompatible measurement policy")
        report["delta"] = {
            name: repo["totals"].get("source", 0) - previous["totals"].get("source", 0)
            for name, repo in repos.items()
            if "totals" in repo and "totals" in (previous := old["repositories"].get(name, {}))
        }
        report["coverage_changes"] = sorted(
            name
            for name in names | set(old["repositories"])
            if old["repositories"].get(name, {}).get("status") != repos.get(name, {}).get("status")
        )
    stream = io.StringIO()
    with contextlib.redirect_stdout(stream):
        render(report, args)
    text = stream.getvalue()
    print(text, end="")
    if args.clipboard:
        from forge_ci.clipboard import copy

        copy(text.encode())
    return 0


def render(report: dict[str, Any], args: argparse.Namespace) -> None:
    repos = report["repositories"]
    totals = report["totals"]
    if args.json:
        print(json.dumps(report, sort_keys=True, indent=2))
    else:
        print(
            "| Repository | Status | Source | Comments | Blank | Files |\n|---|---|---:|---:|---:|---:|"
        )
        for name, repo in repos.items():
            print(
                "|",
                name,
                "|",
                repo["status"],
                "|",
                " | ".join(
                    str(repo.get("totals", {}).get(k, "—"))
                    for k in ("source", "comments", "blank", "files")
                ),
                "|",
            )
        print(
            f"\nPhysical source {totals['source']}, exact unique source {report['exact_unique_source']}"
        )
        for name, repo in repos.items():
            if repo.get("reason"):
                print(f"{name}: {repo['reason']}")
            if args.explain:
                for field in (
                    "oversized",
                    "hygiene",
                    "test_to_production",
                    "existing_coverage_percent_unverified",
                ):
                    print(f"{name} {field}: {repo.get(field)!a}")
                if repo.get("aliases"):
                    print(f"{name}: {len(repo['aliases'])} local aliases counted at their targets")
                for item in repo.get("unclassified", []):
                    print(f"  unclassified {item!a}")
                for item, reason in repo.get("omission_reasons", {}).items():
                    print(f"  {reason} {item!a}")
        for key in ("delta", "coverage_changes", "duplicates"):
            if key in report:
                print(json.dumps(report[key], indent=2))
