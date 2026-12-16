"""Fail if mypy --strict reports more errors than the recorded baseline.

The baseline may only go down. Lower MAX_ERRORS in the same PR that fixes errors.
Run: python scripts/mypy_ratchet.py
"""

from __future__ import annotations

import re
import subprocess
import sys

MAX_ERRORS = 29  # measured 2026-12-04 (M0); target 0


def main() -> int:
    out = subprocess.run(
        [sys.executable, "-m", "mypy", "src"], capture_output=True, text=True, check=False
    ).stdout
    match = re.search(r"Found (\d+) errors?", out)
    found = int(match.group(1)) if match else 0
    print(f"mypy --strict: {found} errors (baseline {MAX_ERRORS})")
    if found > MAX_ERRORS:
        print(out)
        return 1
    if found < MAX_ERRORS:
        print(f"Improved: lower MAX_ERRORS to {found} in scripts/mypy_ratchet.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
