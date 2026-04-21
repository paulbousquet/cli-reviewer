#!/usr/bin/env bash
set -euo pipefail

echo "Launching the local review server..."
echo "URL: http://127.0.0.1:8765"
echo
echo "If this fails with missing FastAPI/Uvicorn, reinstall overleaf-sync-now from the repo you want to use."

overleaf-sync-now review-server
