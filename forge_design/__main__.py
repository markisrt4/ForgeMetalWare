"""Generate deterministic standalone Forge Design archives."""

import argparse
import hashlib
import json
import re
from pathlib import Path
from zipfile import ZipFile, ZipInfo

from forge_design import VERSION


def encode(value: object) -> bytes:
    """Serialize the schema with stable ordering."""
    return (json.dumps(value, sort_keys=True, indent=2) + "\n").encode()


def build(output: Path) -> Path:
    """Resolve semantic references and emit JSON, CSS, Python and C assets."""
    root = Path(__file__).parent / "tokens"
    files = {}
    values: dict[str, str | int] = {}
    palette: dict[str, str] = {}
    for group in ("palette", "semantic", "spacing", "typography"):
        data = json.loads((root / f"{group}.json").read_bytes())
        if not isinstance(data, dict) or not data:
            raise ValueError(group)
        for key, item in sorted(data.items()):
            if not re.fullmatch("[a-z][a-z0-9_]*", key):
                raise ValueError(key)
            if group == "spacing":
                if type(item) is not int or not 0 <= item <= 1024:
                    raise ValueError(key)
            elif not isinstance(item, str):
                raise ValueError(key)
            elif group == "palette":
                if not re.fullmatch("#[a-fA-F0-9]{6}", item):
                    raise ValueError(key)
                palette[key] = item
            elif group == "semantic":
                if item not in palette:
                    raise ValueError(key)
                item = palette[item]
            elif not re.fullmatch("[A-Za-z][A-Za-z0-9-]*", item):
                raise ValueError(key)
            values[f"{group}_{key}"] = item
        files[f"tokens/{group}.json"] = encode(data)
    files["forge.json"] = encode(values)
    css = [":root {"]
    header = ["#ifndef FORGE_DESIGN_H", "#define FORGE_DESIGN_H"]
    python = []
    for name, value in sorted(values.items()):
        suffix = "px" if isinstance(value, int) else ""
        css.append(f"  --forge-{name.replace('_', '-')}: {value}{suffix};")
        header.append(f"#define FORGE_{name.upper()} {json.dumps(value)}")
        python.append(f"FORGE_{name.upper()} = {value!r}")
    files["forge.css"] = ("\n".join([*css, "}", ""])).encode()
    files["forge_design.h"] = ("\n".join([*header, "#endif", ""])).encode()
    files["forge_tokens.py"] = ("\n".join(python) + "\n").encode()
    files["manifest.json"] = encode(
        {
            "schema": 1,
            "version": VERSION,
            "sha256": {k: hashlib.sha256(v).hexdigest() for k, v in files.items()},
        }
    )
    output.mkdir(exist_ok=True, parents=True)
    target = output / f"forge-design-{VERSION}.zip"
    with ZipFile(target, "x") as archive:
        for name, content in sorted(files.items()):
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, content)
    with target.with_suffix(".zip.sha256").open("x") as checksum:
        checksum.write(
            f"{hashlib.sha256(target.read_bytes()).hexdigest()}  {target.name}\n"
        )
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    print(build(parser.parse_args().output))
