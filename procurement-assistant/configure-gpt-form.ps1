Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()
$ErrorActionPreference = 'Stop'
$projectDirectory = $PSScriptRoot
$pythonExecutable = Join-Path $projectDirectory '.venv\Scripts\python.exe'
$form = New-Object System.Windows.Forms.Form
$form.Text = 'GPT API Configuration'
$form.Size = New-Object System.Drawing.Size(600,420)
$form.StartPosition = 'CenterScreen'
$form.FormBorderStyle = 'FixedDialog'
$form.MaximizeBox = $false
$form.Font = New-Object System.Drawing.Font('Microsoft YaHei UI',10)

function Add-Label([string]$text,[int]$top) {
    $label = New-Object System.Windows.Forms.Label
    $label.Text = $text
    $label.Location = New-Object System.Drawing.Point(25,$top)
    $label.Size = New-Object System.Drawing.Size(530,25)
    $form.Controls.Add($label)
}
function Add-Field([string]$text,[int]$top) {
    $box = New-Object System.Windows.Forms.TextBox
    $box.Text = $text
    $box.Location = New-Object System.Drawing.Point(25,$top)
    $box.Size = New-Object System.Drawing.Size(530,28)
    $form.Controls.Add($box)
    return $box
}

Add-Label 'Base URL (use your API provider address)' 20
$urlBox = Add-Field 'https://api.openai.com/v1' 47
Add-Label 'Model (use the model name from your provider)' 88
$modelBox = Add-Field 'gpt-4.1-mini' 115
Add-Label 'API Key (paste here; hidden; not saved to disk)' 156
$keyBox = Add-Field '' 183
$keyBox.UseSystemPasswordChar = $true
$button = New-Object System.Windows.Forms.Button
$button.Text = 'Connect and start'
$button.Location = New-Object System.Drawing.Point(25,230)
$button.Size = New-Object System.Drawing.Size(530,38)
$form.Controls.Add($button)
$status = New-Object System.Windows.Forms.Label
$status.Text = 'One fictional test request will be sent to this provider (API charges may apply).'
$status.Location = New-Object System.Drawing.Point(25,282)
$status.Size = New-Object System.Drawing.Size(530,75)
$form.Controls.Add($status)
$form.AcceptButton = $button

$button.Add_Click({
    if ([string]::IsNullOrWhiteSpace($keyBox.Text)) {
        $status.Text = 'Paste your API Key into the third box first.'
        $keyBox.Focus()
        return
    }
    $button.Enabled = $false
    $keyBox.Enabled = $false
    $urlBox.Enabled = $false
    $modelBox.Enabled = $false
    $status.Text = 'Checking connection. Please wait...'
    [System.Windows.Forms.Application]::DoEvents()
    try {
        $uri = [Uri]$urlBox.Text.Trim()
        if (-not $uri.IsAbsoluteUri -or $uri.UserInfo -or $uri.Query -or $uri.Fragment -or ($uri.Scheme -ne 'https' -and -not ($uri.Scheme -eq 'http' -and $uri.Host -in @('127.0.0.1','localhost')))) {
            throw 'Enter a valid HTTPS base URL without passwords or query parameters.'
        }
        if ([string]::IsNullOrWhiteSpace($modelBox.Text)) { throw 'Enter the provider model name.' }
        $env:PROCUREMENT_AI_KEY = $keyBox.Text.Trim()
        $env:PROCUREMENT_AI_MODEL = $modelBox.Text.Trim()
        $env:PROCUREMENT_AI_URL = $urlBox.Text.Trim()
        $startInfo = New-Object System.Diagnostics.ProcessStartInfo
        $startInfo.FileName = $pythonExecutable
        $startInfo.Arguments = 'check_gpt.py'
        $startInfo.WorkingDirectory = $projectDirectory
        $startInfo.UseShellExecute = $false
        $startInfo.CreateNoWindow = $true
        $startInfo.RedirectStandardOutput = $true
        $startInfo.RedirectStandardError = $true
        $check = New-Object System.Diagnostics.Process
        $check.StartInfo = $startInfo
        $null = $check.Start()
        $outputTask = $check.StandardOutput.ReadToEndAsync()
        $errorTask = $check.StandardError.ReadToEndAsync()
        while (-not $check.WaitForExit(100)) { [System.Windows.Forms.Application]::DoEvents() }
        $output = $outputTask.GetAwaiter().GetResult()
        $null = $errorTask.GetAwaiter().GetResult()
        if ($check.ExitCode -ne 0) {
            $status.Text = 'Connection failed. Check the API key, address, model and provider balance. Existing app was not stopped.'
            return
        }
        $listeners = @(Get-NetTCPConnection -LocalPort 8016 -State Listen -ErrorAction SilentlyContinue)
        foreach ($listener in $listeners) {
            $existing = Get-CimInstance Win32_Process -Filter "ProcessId=$($listener.OwningProcess)"
            if ($existing.ExecutablePath -ne $pythonExecutable -or $existing.CommandLine -notmatch 'uvicorn\s+app:app' -or $existing.CommandLine -notmatch '--port\s+8016') {
                throw 'Port 8016 belongs to another application. Stop that application first.'
            }
        }
        foreach ($processId in ($listeners | Select-Object -ExpandProperty OwningProcess -Unique)) { Stop-Process -Id $processId }
        $stdoutPath = Join-Path $projectDirectory 'data\gpt-server.stdout.log'
        $stderrPath = Join-Path $projectDirectory 'data\gpt-server.stderr.log'
        $server = Start-Process -FilePath $pythonExecutable -ArgumentList @('-m','uvicorn','app:app','--host','127.0.0.1','--port','8016') -WorkingDirectory $projectDirectory -WindowStyle Hidden -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath -PassThru
        $keyBox.Clear()
        $status.Text = 'Connection verified. App is starting at http://127.0.0.1:8016. Refresh your browser. The key was not saved to disk.'
    } catch {
        $status.Text = 'Could not start. Check the base URL and model. If port 8016 is occupied by another app, stop it first.'
    } finally {
        Remove-Item Env:\PROCUREMENT_AI_KEY -ErrorAction SilentlyContinue
        $startInfo = $null
        $button.Enabled = $true
        $keyBox.Enabled = $true
        $urlBox.Enabled = $true
        $modelBox.Enabled = $true
    }
})
$form.Add_Shown({$keyBox.Focus()})
$form.Add_FormClosing({$keyBox.Clear()})
$null = $form.ShowDialog()
$keyBox.Clear()
$form.Dispose()
