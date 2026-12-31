"""Load only the pinned tooling checkout under Python isolated mode."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from forge_release.hosted_artifacts import main

    main()
