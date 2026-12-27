[CmdletBinding()]
param(
    # install.ps1 uses the same ownership check before updating the package.
    [Parameter(DontShow)]
    [switch] $PrepareUpdate
)

$ErrorActionPreference = 'Stop'
$venv = Join-Path $PSScriptRoot '.venv'
$scripts = Join-Path $venv 'Scripts'
$exe = Join-Path $scripts 'python.exe'
$cx = Join-Path $scripts 'cx.exe'
if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) {
    if ($PrepareUpdate) { return $false }
    Write-Host 'No local Windows installation found. Nothing was removed.'
    return
}

# Never let uv fall back to a global interpreter or follow a shared venv junction.
foreach ($directory in @($venv, $scripts)) {
    if ((Get-Item -LiteralPath $directory -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'Expected a local .venv and Scripts directory, not a link.'
    }
}
if (-not (Test-Path -LiteralPath (Join-Path $venv 'pyvenv.cfg') -PathType Leaf)) {
    throw 'Missing .venv\pyvenv.cfg. Cannot verify the local installation.'
}
foreach ($launcher in @($cx, (Join-Path $scripts 'cx-gui.exe'))) {
    if (-not (Test-Path -LiteralPath $launcher -PathType Leaf)) { continue }
    # A running dashboard or capture can block uv from replacing the launcher.
    # Opening for write detects a mapped executable even if Windows permits reads.
    try {
        [IO.File]::Open($launcher, 'Open', 'ReadWrite', 'None').Dispose()
    }
    catch {
        throw "Cannot replace $launcher. Close cx.exe windows, quit the dashboard from the system tray and check file permissions, then retry."
    }
}
$uv = Get-Command uv -CommandType Application -ErrorAction Stop
$probe = @'
from importlib.util import find_spec
import os
import sys
if sys.prefix == sys.base_prefix or not os.path.samefile(sys.prefix, sys.argv[1]):
    raise SystemExit('Unexpected Python environment')
if find_spec('cost_xray') is None:
    print('absent')
elif find_spec('cost_xray.background') is None:
    print('legacy')
else:
    print('current')
'@
$package = & $exe -I -c $probe $venv
if ($LASTEXITCODE -ne 0 -or $package -isnot [string] -or $package -notin @('absent', 'legacy', 'current')) {
    throw 'Cannot inspect the installed cost-xray package.'
}
if ($package -eq 'absent') {
    if ($PrepareUpdate) { return $false }
    Write-Host 'The local package is already absent. Reports are unchanged.'
    return
}

$restart = $false
if ($package -eq 'current') {
    $prefix = @()
    if (-not (Test-Path -LiteralPath $cx -PathType Leaf)) {
        # A partial installation may have lost its launcher. Stay in this venv.
        $cx = $exe
        $prefix = @('-I', '-m', 'cost_xray.cli')
    }
    $json = & $cx @prefix service status --json
    if ($LASTEXITCODE -ne 0) { throw 'Cannot determine background process ownership.' }
    $status = ConvertFrom-Json -InputObject ($json -join [Environment]::NewLine)
    # Versions before the dashboard only report the worker's startup setting.
    $guiStartup = 'unsupported'
    if ($status.PSObject.Properties['gui_autostart']) { $guiStartup = $status.gui_autostart }
    $states = @('enabled', 'disabled', 'other', 'unsupported')
    if ($status.running -isnot [bool] -or $status.owned -isnot [bool] -or
        $status.autostart -isnot [string] -or $status.autostart -cnotin $states -or
        $guiStartup -isnot [string] -or $guiStartup -cnotin $states) {
        throw 'Unexpected background status. Package is unchanged.'
    }
    if ($status.running -and $status.owned) {
        $null = & $cx @prefix stop
        if ($LASTEXITCODE -ne 0) { throw 'Cannot stop the local background process.' }
        $restart = $true
    }
    if (-not $PrepareUpdate -and $status.autostart -eq 'enabled') {
        & $cx @prefix autostart off
        if ($LASTEXITCODE -ne 0) { throw 'Cannot disable local autostart.' }
    }
    if (-not $PrepareUpdate -and $guiStartup -eq 'enabled') {
        & $cx @prefix gui-startup off
        if ($LASTEXITCODE -ne 0) { throw 'Cannot disable local dashboard autostart.' }
    }
}
if ($PrepareUpdate) { return $restart }

& $uv pip uninstall --python $exe cost-xray
if ($LASTEXITCODE -ne 0) { throw 'Failed to uninstall cost-xray.' }
Write-Host 'Removed cost-xray. Reports, configuration, dependencies and the repository are preserved.'
