param(
    [string]$Model = 'gpt-4.1-mini',
    [string]$BaseUrl = 'https://api.openai.com/v1',
    [switch]$Interactive
)
$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$pythonExecutable = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonExecutable)) { throw 'Python environment not found. See README.md.' }
if ($Interactive) {
    $Host.UI.RawUI.WindowTitle = 'GPT Setup - local key input'
    Write-Host 'For a compatible provider, use the base URL and model name from that provider.'
    $enteredUrl = Read-Host "Base URL [Enter for $BaseUrl]"
    if (-not [string]::IsNullOrWhiteSpace($enteredUrl)) { $BaseUrl = $enteredUrl.Trim() }
    $enteredModel = Read-Host "Model [Enter for $Model]"
    if (-not [string]::IsNullOrWhiteSpace($enteredModel)) { $Model = $enteredModel.Trim() }
}
$uri = [Uri]$BaseUrl
if ($uri.UserInfo -or $uri.Query -or $uri.Fragment) {
    throw 'Use a plain provider base URL without credentials, query parameters or fragments.'
}
if ($uri.Scheme -ne 'https' -and -not ($uri.Scheme -eq 'http' -and $uri.Host -in @('127.0.0.1','localhost'))) {
    throw 'Use HTTPS for a remote model provider.'
}
Write-Host "Provider: $BaseUrl"
Write-Host "Model: $Model"
Write-Host 'The connection check sends ONE fictional text to this provider and may incur API charges.'
Write-Host 'Your key will stay in process memory. It is not saved to disk.'
$keyPointer = [IntPtr]::Zero
$secureKey = Read-Host 'Enter API key (hidden)' -AsSecureString
try {
    $keyPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureKey)
    $env:PROCUREMENT_AI_KEY = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($keyPointer)
    $env:PROCUREMENT_AI_MODEL = $Model
    $env:PROCUREMENT_AI_URL = $BaseUrl
    & $pythonExecutable 'check_gpt.py'
    if ($LASTEXITCODE -ne 0) { throw 'Connection verification failed. The existing server was left running.' }
    $listeners = @(Get-NetTCPConnection -LocalPort 8016 -State Listen -ErrorAction SilentlyContinue)
    foreach ($listener in $listeners) {
        $existing = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
        if ($existing.ExecutablePath -ne $pythonExecutable -or $existing.CommandLine -notmatch 'uvicorn\s+app:app' -or $existing.CommandLine -notmatch '--port\s+8016') {
            throw 'Port 8016 belongs to another application. Stop it manually before continuing.'
        }
    }
    foreach ($processId in ($listeners | Select-Object -ExpandProperty OwningProcess -Unique)) {
        Stop-Process -Id $processId
    }
    Write-Host 'GPT enabled. Open http://127.0.0.1:8016 and refresh the page.'
    Write-Host 'Keep this window open. Ctrl+C stops the app. Re-run this setup after restarting.'
    & $pythonExecutable -m uvicorn app:app --host 127.0.0.1 --port 8016
} finally {
    Remove-Item Env:\PROCUREMENT_AI_KEY -ErrorAction SilentlyContinue
    if ($keyPointer -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($keyPointer) }
    $secureKey.Dispose()
}
