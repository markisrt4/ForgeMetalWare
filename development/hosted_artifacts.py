"""Load only the pinned tooling checkout under Python isolated mode."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if sys.argv[1:] == ["candidate"]:
        import os
        import tomllib

        from forge_release.cli import verify_candidate

        version = tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]
        verify_candidate(Path("dist"), version, os.environ["GITHUB_SHA"])
        raise SystemExit(0)

    from forge_release.hosted_artifacts import main

    main()
