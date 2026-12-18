"""Compatibility entry point for forge_ci_engine.stage_cache."""

import sys

from forge_ci_engine import stage_cache as _implementation
from forge_ci_engine.stage_cache import SESSION_FIELDS, StageCache, digest, fingerprint, snapshot

sys.modules[__name__] = _implementation

__all__ = ["SESSION_FIELDS", "StageCache", "digest", "fingerprint", "snapshot"]
