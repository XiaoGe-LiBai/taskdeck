# TaskDeck v2 pre-release verification script (Windows PowerShell)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

Write-Host "[1/6] Checking Alembic single head + upgrade + schema drift..." -ForegroundColor Cyan
Push-Location "$root\backend"
$heads = @(python -m alembic heads 2>$null | Where-Object { $_.Trim() -ne "" })
if ($LASTEXITCODE -ne 0 -or $heads.Count -ne 1) {
    Write-Host "ERROR: Expected exactly 1 Alembic head, got: $($heads -join ', ')" -ForegroundColor Red
    Pop-Location; exit 1
}
Write-Host "  Alembic head: $($heads[0])" -ForegroundColor Gray

$tmpDb = Join-Path $env:TEMP ("td_alembic_check_" + [Guid]::NewGuid().ToString("N") + ".db")
$prevDbUrl = $env:TASKDECK_DATABASE_URL
try {
    $env:TASKDECK_DATABASE_URL = "sqlite:///$($tmpDb.Replace('\', '/'))"
    python -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) { throw "alembic upgrade head failed" }
    python -m alembic check
    if ($LASTEXITCODE -ne 0) { throw "alembic check detected unmigrated model drift" }
} finally {
    $env:TASKDECK_DATABASE_URL = $prevDbUrl
    Remove-Item -Force -ErrorAction SilentlyContinue $tmpDb, "$tmpDb-wal", "$tmpDb-shm"
}

Write-Host "[2/6] Exporting OpenAPI schema..." -ForegroundColor Cyan
python export_openapi.py
if ($LASTEXITCODE -ne 0) { Pop-Location; exit 1 }

Write-Host "[3/6] Running backend pytest suite..." -ForegroundColor Cyan
python -m pytest -v
if ($LASTEXITCODE -ne 0) { Pop-Location; exit 1 }
Pop-Location

Write-Host "[4/6] Regenerating frontend TypeScript SDK..." -ForegroundColor Cyan
Push-Location "$root\frontend"
npm.cmd run gen:api
if ($LASTEXITCODE -ne 0) { Pop-Location; exit 1 }

Write-Host "[5/6] Building frontend (tsc + vite build)..." -ForegroundColor Cyan
npm.cmd run build
if ($LASTEXITCODE -ne 0) { Pop-Location; exit 1 }

Write-Host "[6/6] Running npm production dependency audit (high+)..." -ForegroundColor Cyan
npm.cmd audit --omit=dev --audit-level=high
if ($LASTEXITCODE -ne 0) { Pop-Location; exit 1 }
Pop-Location

Write-Host "ALL 6 RELEASE GATES PASSED." -ForegroundColor Green
