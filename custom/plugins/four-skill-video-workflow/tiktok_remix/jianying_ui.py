"""Compatibility entrypoint for the Skill-owned Smart Remixer JianYing UI runtime."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path as _Path


_RUNTIME_PATH = (
    _Path(__file__).resolve().parents[1]
    / "skills"
    / "tiktok-smart-remixer"
    / "code"
    / "jianying_ui.py"
)
_SPEC = importlib.util.spec_from_file_location(__name__, _RUNTIME_PATH)
if _SPEC is None or _SPEC.loader is None:
    raise ImportError(f"cannot load Smart Remixer JianYing UI runtime from {_RUNTIME_PATH}")

_RUNTIME = importlib.util.module_from_spec(_SPEC)
sys.modules[__name__] = _RUNTIME
_SPEC.loader.exec_module(_RUNTIME)
globals().update(_RUNTIME.__dict__)
