[CmdletBinding()]
param(
    [string] $Python = '3.12',
    [switch] $Dev
)

$ErrorActionPreference = 'Stop'
if (-not (Get-Command uv -CommandType Application -ErrorAction SilentlyContinue)) {
    throw 'Install uv first (winget install --id astral-sh.uv -e), then open a new terminal.'
}

Push-Location -LiteralPath $PSScriptRoot
try {
    $exe = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $exe)) {
        if (Test-Path -LiteralPath '.venv') {
            throw 'Existing .venv does not contain a Windows Python interpreter.'
        }
        uv venv --python $Python .venv
        if ($LASTEXITCODE -ne 0) { throw 'Cannot create .venv.' }
    }
    & $exe -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))"
    if ($LASTEXITCODE -ne 0) { throw 'This Windows build requires Python 3.12.' }
    $target = if ($Dev) { '.[windows,dev]' } else { '.[windows]' }
    uv pip install --python $exe -e $target
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
    & $exe -c "import backports.zstd, cost_xray.adapters, mitmproxy.tools.dump, portalocker, textual, tiktoken"
    if ($LASTEXITCODE -ne 0) { throw 'Import check failed.' }
    Write-Host 'Run .\.venv\Scripts\cx.exe claude to capture a new Claude Code session.'
    Write-Host 'Run .\.venv\Scripts\cx.exe codex for ChatGPT login or cx.exe codex --api for API keys.'
    Write-Host 'Run .\.venv\Scripts\cx.exe desktop to view local Codex Desktop usage.'
    Write-Host 'Open .\.venv\Scripts\cx.exe in a second terminal to view costs.'
}
finally {
    Pop-Location
}
