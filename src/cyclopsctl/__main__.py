"""``python -m cyclopsctl`` entrypoint (same as the ``cyclopsctl`` console script)."""

from __future__ import annotations

import sys

from cyclopsctl.cli import main

if __name__ == "__main__":  # pragma: no cover - thin wrapper
    sys.exit(main())
