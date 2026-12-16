"""Compatibility entry point for the trusted release checkout."""

import sys
from pathlib import Path

if __name__ == "__main__":
    # The workflow runs this file under python -I before installing the wheel.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from forge_release.certification import main

    raise SystemExit(main())

from forge_release import certification

sys.modules[__name__] = certification
