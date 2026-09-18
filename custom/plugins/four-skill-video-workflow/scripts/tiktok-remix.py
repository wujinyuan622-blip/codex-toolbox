#!/usr/bin/env python3
"""Run the bundled workflow from any working directory."""

import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if sys.version_info < (3, 10):
    raise SystemExit("Python 3.10 or newer is required")
sys.path.insert(0, str(ROOT))

from tiktok_remix.__main__ import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
