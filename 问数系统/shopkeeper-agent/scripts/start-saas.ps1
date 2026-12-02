param([int]$Port = 8012)
$ErrorActionPreference = 'Stop'
$projectDirectory = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectDirectory
$pythonExecutable = Join-Path $projectDirectory '.venv-saas/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $pythonExecutable)) {
    python -m venv .venv-saas
    if ($LASTEXITCODE -ne 0) { throw 'Python virtual environment creation failed.' }
}
& $pythonExecutable -m pip install -r requirements-saas.txt --disable-pip-version-check
if ($LASTEXITCODE -ne 0) { throw 'SaaS dependencies could not be installed.' }
& $pythonExecutable scripts/saas_bootstrap.py
if ($LASTEXITCODE -ne 0) { throw 'Teaching fixtures could not be generated.' }
docker compose -f .saas-runtime/compose.yaml up -d
if ($LASTEXITCODE -ne 0) { throw 'Teaching MySQL could not be started.' }
Push-Location -LiteralPath (Join-Path $projectDirectory 'frontend')
try {
    pnpm install --frozen-lockfile
    if ($LASTEXITCODE -ne 0) { throw 'Frontend dependencies could not be installed.' }
    pnpm build
    if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed.' }
} finally { Pop-Location }
Write-Output "Open http://127.0.0.1:$Port and register your own account."
& $pythonExecutable -m uvicorn saas_main:app --host 127.0.0.1 --port $Port
