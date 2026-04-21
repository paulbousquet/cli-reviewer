#!/usr/bin/env bash
set -euo pipefail

echo "Checking overleaf-sync-now on PATH..."
if ! command -v overleaf-sync-now >/dev/null 2>&1; then
  echo "overleaf-sync-now is not on PATH." >&2
  exit 1
fi

echo "Found: $(command -v overleaf-sync-now)"
echo
echo "Running: overleaf-sync-now status"
overleaf-sync-now status
