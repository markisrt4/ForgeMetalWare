"""Read compilation context for native header analysis."""

import json
import shlex
from pathlib import Path
from typing import Any


Commands = dict[Path, list[dict[str, Any]]]


def command_index(entries: list[dict[str, Any]]) -> Commands:
    """Keep ambiguous commands visible to the conservative flag parser."""
    commands: Commands = {}
    for entry in entries:
        source = (Path(entry["directory"]) / entry["file"]).resolve()
        commands.setdefault(source, []).append(entry)
    return commands


def compilation_context(
    database: Path, source: Path, commands: Commands | None = None
) -> tuple[Path, list[str]]:
    """Return working directory and conservative flags for one translation unit."""
    if commands is None:
        commands = command_index(json.loads(database.read_text(encoding="utf-8")))
    matches = commands.get(source.resolve(), [])
    if len(matches) != 1:
        raise ValueError("Expected exactly one compilation command for selected source")
    entry = matches[0]
    directory = Path(entry["directory"]).resolve()
    arguments = entry.get("arguments")
    if arguments is None:
        arguments = shlex.split(entry["command"])
    if not arguments:
        raise ValueError("Empty compilation command")
    flags: list[str] = []
    paired = {
        "-I",
        "-isystem",
        "-iquote",
        "-D",
        "-U",
        "-include",
        "-imacros",
        "-isysroot",
        "--sysroot",
        "-target",
        "-x",
    }
    discard = {"-o", "-MF", "-MT", "-MQ", "-MJ"}
    index = 1
    while index < len(arguments):
        arg = arguments[index]
        index += 1
        if arg in paired | discard:
            if index >= len(arguments):
                raise ValueError(f"Missing argument for {arg}")
            value = arguments[index]
            index += 1
            if arg in paired and arg != "-x":
                flags.extend([arg, value])
        elif (
            arg in {"-c", "-MD", "-MMD", "-MP", "-MG", "-M", "-MM"}
            or not arg.startswith("-")
            and (directory / arg).resolve() == source.resolve()
        ):
            continue
        elif arg.startswith(
            (
                "-I",
                "-D",
                "-U",
                "-std=",
                "--target=",
                "--sysroot=",
                "-stdlib=",
                "-m",
                "-f",
                "-W",
                "-O",
                "-g",
            )
        ):
            if arg.startswith(("-fplugin", "-fpass-plugin", "-fprofile", "-ftime-trace")):
                raise ValueError(f"Unsupported compilation option: {arg}")
            flags.append(arg)
        elif arg in {"-pthread", "-nostdinc", "-nostdinc++", "-pipe"}:
            flags.append(arg)
        else:
            raise ValueError(f"Unsupported compilation option: {arg}")
    return directory, flags
