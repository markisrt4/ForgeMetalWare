"""Read-only size, architecture and responsibility commands."""

import argparse
import json
import os
import re
import subprocess
import tomllib
from collections import defaultdict
from pathlib import Path

from forge_ci.architecture import analyze, diagram
from forge_ci.source_analysis import SUFFIXES, Row, measure, totals


def sources(root: Path) -> dict[str, bytes]:
    """Include tracked and nonignored working files, including dirty edits."""
    result = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "-z"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    paths = (
        (root / os.fsdecode(p) for p in result.stdout.split(b"\0") if p)
        if not result.returncode
        else root.rglob("*")
    )
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(set(paths))
        if (p.suffix in SUFFIXES | {".cmake"} or p.name == "CMakeLists.txt")
        and p.resolve() == p
        and p.is_file()
        and ".git" not in p.parts
    }


def size(rows: dict[str, Row], args: argparse.Namespace) -> Row:
    """Summarize files and compare saved reports from any prior revisions."""
    report: Row = {
        "files": rows,
        "repository": totals(list(rows.values())),
        "advisories": [],
        "incomplete": [],
        "history": [],
    }
    for field in ("language", "category", "component"):
        groups: dict[str, list[Row]] = defaultdict(list)
        for row in rows.values():
            groups[row[field]].append(row)
        report[field] = {key: totals(items) for key, items in groups.items()}
    for name, row in rows.items():
        if "incomplete" in row:
            report["incomplete"].append([name, row["incomplete"]])
        if row["lines"] > args.max_lines:
            report["advisories"].append([name, "lines", row["lines"]])
        for func in row["functions"]:
            for key, limit in (
                ("complexity", args.max_complexity),
                ("lines", args.max_function_lines),
                ("nesting", args.max_nesting),
                ("parameters", args.max_parameters),
                ("cognitive", args.max_cognitive),
            ):
                if limit is not None and func[key] > limit:
                    report["advisories"].append([name, func["line"], key, func[key]])
    for baseline in args.baseline:
        old = json.loads(baseline.read_bytes())
        report["history"].append(
            {
                "baseline": str(baseline),
                "delta": {
                    k: v - old["repository"][k]
                    for k, v in report["repository"].items()
                    if isinstance(v, int) and k in old["repository"]
                },
                "line_changes": {
                    name: rows.get(name, {}).get("lines", 0)
                    - old["files"].get(name, {}).get("lines", 0)
                    for name in sorted(rows.keys() | old["files"].keys())
                },
            }
        )
    return report


def responsibilities(rows: dict[str, Row], owners: dict[str, str]) -> Row:
    """Collect review candidates without proposing automatic changes."""
    groups: dict[tuple[str, str], list[Row]] = defaultdict(list)
    findings = []
    for path, row in rows.items():
        for api in row.get("api", []):
            groups["symbol", api["name"]].append(
                dict(
                    component=row["component"],
                    path=path,
                    line=api["line"],
                    symbol=api["name"],
                    category=row["category"],
                    classification="declaration",
                )
            )
        for f in row["functions"]:
            evidence = dict(
                component=row["component"],
                path=path,
                line=f["line"],
                symbol=f["name"],
                category=row["category"],
            )
            groups["symbol", f["name"]].append(evidence)
            if f["lines"] >= 3:
                groups["implementation", f["digest"]].append(evidence)
            if f["delegation"]:
                findings.append(
                    dict(
                        reason="single call wrapper",
                        confidence="low",
                        evidence=[evidence],
                        suggested_owner=owners.get(f["name"], row["component"]),
                    )
                )
        for record in row.get("types", []):
            groups["type", record["name"]].append(
                dict(
                    component=row["component"],
                    path=path,
                    line=record["line"],
                    symbol=record["name"],
                    category=row["category"],
                    classification=record["classification"],
                )
            )
    for (kind, key), items in groups.items():
        if len({i["component"] for i in items}) < 2:
            continue
        upstream = next(
            (item["component"] for item in items if item["category"] == "third_party"), None
        )
        findings.append(
            dict(
                reason=f"matching {kind}",
                match=key,
                confidence="high" if kind == "implementation" else "low",
                evidence=items,
                upstream=upstream,
                suggested_owner=owners.get(items[0]["symbol"], upstream or items[0]["component"]),
            )
        )
    return dict(
        dependencies={path: r["dependencies"] for path, r in rows.items() if r.get("dependencies")},
        advisory=True,
        human_review_required=True,
        findings=findings,
        incomplete={p: r["incomplete"] for p, r in rows.items() if "incomplete" in r},
    )


def run(root: Path, action: str, arguments: list[str]) -> int:
    """Parse analysis options separately from enforced quality profiles."""
    parser = argparse.ArgumentParser(prog=f"forge-ci {action}")
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--clipboard",
        action="store_true",
        help="Copy the rendered report using Forge clipboard delivery",
    )
    parser.add_argument(
        "--analysis", action="store_true", help="Report without running configured quality gates"
    )
    if action == "size":
        parser.add_argument("--baseline", type=Path, action="append", default=[])
        for metric in (
            "lines",
            "complexity",
            "function-lines",
            "nesting",
            "parameters",
            "cognitive",
        ):
            parser.add_argument(
                "--max-" + metric, type=int, default=500 if metric == "lines" else None
            )
        parser.add_argument("--enforce", action="store_true")
    elif action == "architecture":
        parser.add_argument("--build-dir", type=Path, default=Path("build/forge-ci"))
        parser.add_argument("--format", choices=["json", "graphviz", "mermaid"], default="json")
        parser.add_argument("--level", choices=["files", "components", "targets"], default="files")
        parser.add_argument("--forbid", action="append", default=[], metavar="FROM->TO")
    else:
        parser.add_argument("--ecosystem", action="store_true")
        parser.add_argument(
            "--owners", type=Path, help="TOML mapping symbols to responsible components"
        )
    args = parser.parse_args(arguments)

    def emit(text: str) -> None:
        print(text)
        if args.clipboard:
            from forge_ci.clipboard import copy

            copy(text.encode())

    roots = [root]
    if getattr(args, "ecosystem", False):
        registry = tomllib.loads((root / "repositories.toml").read_text())
        for name in registry["repositories"]:
            if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name):
                raise ValueError("Unsafe checkout name")
            checkout = root.parent / name
            if checkout != root:
                if checkout.is_symlink() or not checkout.is_dir():
                    raise ValueError(f"Unavailable checkout {name}")
                roots.append(checkout)
    rows: dict[str, Row] = {}
    status = 0
    report: Row = {}
    for repo in roots:
        files = sources(repo)
        if action == "architecture":
            report = analyze(root, files, root / args.build_dir, args.forbid)
            status = int(bool(report["violations"]))
            if args.format != "json":
                if args.json:
                    parser.error("--json conflicts with diagram format")
                emit(diagram(report, args.format, args.level))
                return status
            break
        config = repo / "forge-ci.toml"
        cpp = (
            config.is_file()
            and not config.is_symlink()
            and tomllib.loads(config.read_text()).get("language") in {"cpp", "mixed"}
        )
        for name, content in files.items():
            if Path(name).suffix in SUFFIXES:
                row = measure(Path(name), content, cpp)
                if len(roots) > 1:
                    row["component"] = repo.name + "/" + row["component"]
                    name = repo.name + "/" + name
                rows[name] = row
    if action == "size":
        report = size(rows, args)
        status = int(args.enforce and bool(report["advisories"] or report["incomplete"]))
    elif action == "responsibility":
        report = responsibilities(
            rows, tomllib.loads(args.owners.read_text()) if args.owners else {}
        )
    emit(json.dumps(report, indent=None if args.json else 2, sort_keys=True))
    return status
