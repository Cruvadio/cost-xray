[CmdletBinding()]
param(
    [string] $Python = '3.12',
    [switch] $Dev
)

$ErrorActionPreference = 'Stop'
$uv = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue
if (-not $uv) {
    throw 'Install uv first (winget install --id astral-sh.uv -e), then open a new terminal.'
}

Push-Location -LiteralPath $PSScriptRoot
try {
    $exe = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    $cx = Join-Path $PSScriptRoot '.venv\Scripts\cx.exe'
    $existing = Test-Path -LiteralPath $exe -PathType Leaf
    if (-not $existing) {
        if (Test-Path -LiteralPath '.venv') {
            throw 'Existing .venv does not contain a Windows Python interpreter.'
        }
        & $uv venv --python $Python .venv
        if ($LASTEXITCODE -ne 0) { throw 'Cannot create .venv.' }
    }
    & $exe -I -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))"
    if ($LASTEXITCODE -ne 0) { throw 'This Windows build requires Python 3.12.' }
    $restart = $false
    if ($existing) {
        $restart = & (Join-Path $PSScriptRoot 'uninstall.ps1') -PrepareUpdate
    }
    $target = if ($Dev) { '.[windows,dev]' } else { '.[windows]' }
    & $uv pip install --python $exe -e $target
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
    & $exe -I -c "import backports.zstd, cost_xray.adapters, cost_xray.background, cost_xray.desktop, mitmproxy.tools.dump, portalocker, textual, tiktoken, win32api"
    if ($LASTEXITCODE -ne 0) { throw 'Import check failed.' }
    if (-not (Test-Path -LiteralPath $cx -PathType Leaf)) {
        throw 'Installation did not create .venv\Scripts\cx.exe.'
    }
    if ($restart -is [bool] -and $restart) {
        & $cx start
        if ($LASTEXITCODE -ne 0) { throw 'Updated, but the background process failed to restart.' }
    }
    Write-Host 'Run .\.venv\Scripts\cx.exe claude to capture a new Claude Code session.'
    Write-Host 'Run .\.venv\Scripts\cx.exe codex for ChatGPT login or cx.exe codex --api for API keys.'
    Write-Host 'Run .\.venv\Scripts\cx.exe desktop to view local Codex Desktop usage.'
    Write-Host 'Use .\.venv\Scripts\cx.exe start or stop for optional background processing.'
    Write-Host 'Manage sign-in startup with .\.venv\Scripts\cx.exe autostart on or off.'
    Write-Host 'Run .\uninstall.ps1 to remove the package and keep your reports.'
    Write-Host 'Open .\.venv\Scripts\cx.exe in a second terminal to view costs.'
}
finally {
    Pop-Location
}
