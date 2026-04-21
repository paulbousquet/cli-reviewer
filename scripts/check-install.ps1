$ErrorActionPreference = "Stop"

Write-Host "Checking overleaf-sync-now on PATH..."

$cmd = Get-Command overleaf-sync-now -ErrorAction SilentlyContinue
if (-not $cmd) {
  Write-Error "overleaf-sync-now is not on PATH."
}

Write-Host "Found:" $cmd.Source
Write-Host ""
Write-Host "Running: overleaf-sync-now status"
overleaf-sync-now status
