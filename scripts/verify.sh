#!/usr/bin/env bash
# One-command local verification, same gates as CI. Usage: bash scripts/verify.sh [--fast]
#   --fast  skips integration/e2e (no Docker needed)
set -euo pipefail
cd "$(dirname "$0")/.."

echo "==> lint";   ruff check src tests
echo "==> types";  python scripts/mypy_ratchet.py
echo "==> unit + coverage"
python -m pytest -m "not integration and not e2e" --cov=src/perichain --cov-report=term-missing:skip-covered

if [[ "${1:-}" != "--fast" ]]; then
  echo "==> infrastructure"; docker compose up -d --wait postgres redis minio
  echo "==> integration + e2e"; python -m pytest -m "integration or e2e"
fi
echo "verify: OK"
