$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (-not (Test-Path -LiteralPath '.venv/Scripts/python.exe')) {
    throw 'Run uv venv .venv, then uv pip install --python .venv/Scripts/python.exe -r requirements.lock.txt first.'
}
if (-not (Test-Path -LiteralPath 'frontend/dist/index.html')) {
    throw 'Build the frontend first: cd frontend; pnpm install; pnpm build'
}
Write-Host 'Local teaching MVP: http://127.0.0.1:8016'
Write-Host 'Demo accounts: lin / wang / zhou. Password: demo1234. Ctrl+C stops the server.'
& '.venv/Scripts/python.exe' -m uvicorn app:app --host 127.0.0.1 --port 8016
