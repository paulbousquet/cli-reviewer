$ErrorActionPreference = "Stop"

Write-Host "Launching the local review server..."
Write-Host "URL: http://127.0.0.1:8765"
Write-Host ""
Write-Host "If this fails with missing FastAPI/Uvicorn, reinstall overleaf-sync-now from the repo you want to use."

overleaf-sync-now review-server
