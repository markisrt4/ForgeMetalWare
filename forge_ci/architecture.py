"""Read native dependency evidence without running checkout commands."""

import json
import re
import shlex
from collections import defaultdict
from pathlib import Path
from typing import Any

from forge_ci.cpp_naming import TOKEN, declarations
from forge_ci.source_analysis import component

Graph = dict[str, set[str]]


def summarize(graph: Graph) -> dict[str, Any]:
    """Compute reachability and mutually reachable components."""
    incoming: Graph = defaultdict(set)
    reach: Graph = {}
    for start, edges in graph.items():
        for end in edges:
            incoming[end].add(start)
        pending = list(edges)
        seen: set[str] = set()
        while pending:
            node = pending.pop()
            if node not in seen:
                seen.add(node)
                pending.extend(graph.get(node, set()) - seen)
        reach[start] = seen
    cycles = {
        tuple(sorted(n for n in nodes if start in reach.get(n, set())))
        for start, nodes in reach.items()
        if start in nodes
    }
    return {
        "cycles": sorted(cycles),
        "nodes": {
            n: dict(
                direct=sorted(edges),
                transitive=sorted(reach[n] - {n}),
                fan_in=len(incoming[n]),
                fan_out=len(edges),
                coupling=len(edges | incoming[n]),
            )
            for n, edges in sorted(graph.items())
        },
    }


def build_evidence(
    root: Path, build: Path, targets: Graph, kinds: dict[str, str], issues: list[str]
) -> dict[Path, list[Path]]:
    """Prefer generated target edges and compilation include paths."""
    dirs: dict[Path, list[Path]] = {}
    if not build.resolve().is_relative_to(root):
        raise ValueError("Build directory outside repository")
    db = build / "compile_commands.json"
    if db.is_file() and not db.is_symlink():
        for entry in json.loads(db.read_bytes()):
            cwd = Path(entry["directory"])
            args = iter(entry.get("arguments") or shlex.split(entry["command"]))
            paths = []
            for arg in args:
                if arg in {"-I", "-isystem", "-iquote"}:
                    paths.append(cwd / next(args, ""))
                elif arg.startswith("-I"):
                    paths.append(cwd / arg[2:])
            dirs[(cwd / entry["file"]).resolve()] = paths
    else:
        issues.append("compile_commands.json unavailable")
    reply = build / ".cmake/api/v1/reply"
    if reply.resolve() != reply:
        raise ValueError("Unsafe File API path")
    indices = sorted(reply.glob("index-*.json"))
    if not indices:
        issues.append("CMake File API unavailable")
        return dirs

    def read(name: str) -> Any:
        if Path(name).name != name or (reply / name).is_symlink():
            raise ValueError("Unsafe File API object")
        return json.loads((reply / name).read_bytes())

    ref = read(indices[-1].name)["reply"].get("codemodel-v2")
    if not ref or "jsonFile" not in ref:
        issues.append("No codemodel-v2 response")
        return dirs
    for config in read(ref["jsonFile"])["configurations"]:
        for item in config["targets"]:
            data = read(item["jsonFile"])
            kinds[item["name"]] = data["type"]
            targets[item["name"]].update(
                dep["id"].split("::@")[0] for dep in data.get("dependencies", [])
            )
    return dirs


def compiler_dependencies(root: Path, build: Path, files: dict[str, bytes]) -> dict[str, list[str]]:
    """Read retained Make depfiles as independent transitive build evidence."""
    result: Graph = defaultdict(set)
    for path in build.rglob("*.d"):
        if not path.is_file() or path.resolve() != path:
            continue
        try:
            line = path.read_text().replace("\\\n", " ").splitlines()[0]
            names = shlex.split(line.partition(":")[2])
        except (ValueError, IndexError, OSError):
            continue
        project = []
        for name in names:
            resolved = (build / name).resolve()
            if resolved.is_relative_to(root) and str(resolved.relative_to(root)) in files:
                project.append(str(resolved.relative_to(root)))
        if project and Path(project[0]).suffix in {".cpp", ".c", ".cc", ".cxx"}:
            result[project[0]].update(project[1:])
    return {name: sorted(edges) for name, edges in result.items()}


def analyze(
    root: Path, files: dict[str, bytes], build: Path, forbidden: list[str]
) -> dict[str, Any]:
    """Combine build metadata with declared includes and link visibility."""
    graph: Graph = defaultdict(set)
    targets: Graph = defaultdict(set)
    components: Graph = defaultdict(set)
    issues = [
        "Static include and link analysis cannot evaluate conditional compilation or generator expressions"
    ]
    kinds: dict[str, str] = {}
    dirs = build_evidence(root, build, targets, kinds, issues)
    links = []
    upstream: set[str] = set()
    unresolved: dict[str, list[str]] = defaultdict(list)
    interfaces = {}
    for name, content in files.items():
        path = Path(name)
        source = content.decode(errors="replace")
        if path.name == "CMakeLists.txt" or path.suffix == ".cmake":
            clean = re.sub(r"(?m)#.*", "", source)
            for command, args in re.findall(
                r"(?is)\b(add_library|add_executable|target_link_libraries|find_package|FetchContent_Declare)\s*\(([^()]*)\)",
                clean,
            ):
                words = args.split()
                if not words:
                    continue
                target = words[0]
                command = command.lower()
                if command.startswith("add_"):
                    targets.setdefault(target, set())
                    kinds.setdefault(
                        target,
                        "EXECUTABLE"
                        if command == "add_executable"
                        else "INTERFACE_LIBRARY"
                        if "INTERFACE" in words
                        else "LIBRARY",
                    )
                elif command == "target_link_libraries":
                    scope = "UNSPECIFIED"
                    for dep in words[1:]:
                        if dep in {"PUBLIC", "PRIVATE", "INTERFACE"}:
                            scope = dep
                        elif dep not in {"debug", "optimized", "general"}:
                            targets[target].add(dep)
                            links.append(
                                dict(target=target, dependency=dep, scope=scope, file=name)
                            )
                else:
                    upstream.add(target)
            continue
        if path.suffix == ".py":
            continue
        graph.setdefault(name, set())
        owner = component(path)
        components.setdefault(owner, set())
        interfaces[name] = {
            "visibility": "internal"
            if set(path.parts) & {"internal", "detail", "private"}
            else "public"
            if "include" in path.parts
            else "unknown",
            "types": [vars(t) for t in declarations(source)],
        }
        clean = TOKEN.sub(
            lambda m: re.sub(r"[^\n]", " ", m.group()) if m.group().startswith("/") else m.group(),
            source,
        )
        for delim, header in re.findall(r'(?m)^\s*#\s*include\s*([<"])([^>"\n]+)', clean):
            search = [root / path.parent] if delim == '"' else []
            search.extend([*dirs.get(root / path, []), root / "include", root, root / "src"])
            for base in search:
                resolved = (base / header).resolve()
                if (
                    resolved.is_relative_to(root)
                    and (dest := str(resolved.relative_to(root))) in files
                ):
                    graph[name].add(dest)
                    other = component(Path(dest))
                    if owner != other:
                        components[owner].add(other)
                    break
            else:
                unresolved[name].append(header)
                if delim == "<":
                    upstream.add(header)
    dependencies = compiler_dependencies(root, build, files)
    if not dependencies:
        issues.append("No retained compiler dependency files")
    if not graph:
        issues.append("No native sources found")
    upstream.update(d for edges in targets.values() for d in edges if d not in kinds)
    violations = [
        f"{a}->{b}"
        for g in (graph, components, targets)
        for a, edges in g.items()
        for b in sorted(edges)
        if f"{a}->{b}" in forbidden
    ]
    return dict(
        files=summarize(graph),
        compiler_dependencies=dependencies,
        components=summarize(components),
        targets=summarize(targets),
        interfaces=interfaces,
        target_types=kinds,
        links=links,
        external=sorted(upstream),
        unresolved=unresolved,
        incomplete=issues,
        violations=violations,
    )


def diagram(report: dict[str, Any], format_name: str, level: str) -> str:
    """Render escaped labels using synthetic identifiers."""
    nodes = report[level]["nodes"]
    names = sorted(set(nodes) | {d for row in nodes.values() for d in row["direct"]})
    ids = {name: f"n{i}" for i, name in enumerate(names)}
    dot = format_name == "graphviz"
    lines = ["digraph G {" if dot else "flowchart LR"]
    for name, key in ids.items():
        label = json.dumps(name)
        lines.append(f"  {key} [label={label}];" if dot else f"  {key}[{label}]")
    for name, row in nodes.items():
        for dep in row["direct"]:
            lines.append(f"  {ids[name]} {'->' if dot else '-->'} {ids[dep]};")
    return "\n".join(lines + ["}" if dot else ""])
