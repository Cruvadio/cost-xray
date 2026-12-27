# Windows 11 x64. Keep wheels, temporary output and release binaries out of Git.
[CmdletBinding()]
param(
    [string] $ISCC
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (-not [Environment]::Is64BitProcess -or $env:PROCESSOR_ARCHITECTURE -ne 'AMD64') {
    throw 'Build from x64 Windows PowerShell or PowerShell 7.'
}

$root = Split-Path -Parent $PSScriptRoot
$work = Join-Path $root 'build\windows'
$release = Join-Path $root 'dist\windows'
$python = Join-Path $work 'venv\Scripts\python.exe'
$uv = (Get-Command uv -CommandType Application -ErrorAction Stop).Source
$tools = Join-Path $work 'tools'
$assets = Join-Path $work 'assets'
$frozen = Join-Path $work 'frozen'
$app = Join-Path $frozen 'CostXray'

function Get-InnoCompiler {
    # Use the pinned NuGet payload without adding tools to PATH or installing them globally.
    $archive = Join-Path $tools 'inno.zip'
    $digest = 'F780898E402FF80612CC8D9FCB8C6E02932BD1CB4C900FFDAA31F9341CFB49F4'
    if (-not (Test-Path -LiteralPath $archive -PathType Leaf)) {
        Invoke-WebRequest -UseBasicParsing -Uri 'https://api.nuget.org/v3-flatcontainer/tools.innosetup/6.7.3/tools.innosetup.6.7.3.nupkg' -OutFile $archive
    }
    if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $digest) {
        throw 'Unexpected Inno Setup archive. Verify build\windows\tools\inno.zip.'
    }
    $folder = Join-Path $tools 'inno'
    Expand-Archive -LiteralPath $archive -DestinationPath $folder -Force
    return (Get-Item -LiteralPath (Join-Path $folder 'tools\ISCC.exe')).FullName
}

Push-Location -LiteralPath $root
try {
    New-Item -ItemType Directory -Force $tools,$release | Out-Null
    if ($ISCC) {
        $ISCC = (Get-Item -LiteralPath $ISCC).FullName
    } else {
        $ISCC = Get-InnoCompiler
    }
    if (-not (Test-Path -LiteralPath $python)) {
        & $uv venv --python 3.12.16 (Join-Path $work 'venv')
        if ($LASTEXITCODE) { throw 'Could not create the build venv.' }
    }
    # This is a private build environment, separate from the checkout's .venv.
    & $python -I -c "import sys; assert sys.prefix != sys.base_prefix and sys.version_info[:3] == (3,12,16)"
    if ($LASTEXITCODE) { throw 'Expected a private CPython 3.12.16 build environment.' }
    & $uv pip sync --python $python --only-binary :all: windows/requirements-build.txt
    if ($LASTEXITCODE) { throw 'Could not install pinned build dependencies.' }
    $version = & $python -I windows/prepare_assets.py
    if ($LASTEXITCODE -or $version -isnot [string] -or $version -notmatch '^\d+\.\d+\.\d+$') {
        throw 'Resource or version check failed.'
    }
    $stem = "CostXray-$version-windows-x64"
    $portable = Join-Path $frozen "$stem.exe"
    & $python -I -m PyInstaller --noconfirm --distpath $frozen --workpath (Join-Path $work 'work') windows/CostXray.spec
    if ($LASTEXITCODE) { throw 'PyInstaller failed.' }

    & (Join-Path $PSScriptRoot 'smoke.ps1') -Portable $portable -AppDir $app
    if (-not $?) { throw 'Executable smoke test failed.' }
    & $ISCC '/Qp' "/DAppVersion=$version" "/DSourceDir=$app" "/DAppIcon=$assets\CostXray.ico" "/DOutputDir=$frozen" windows/CostXray.iss
    if ($LASTEXITCODE) { throw 'Inno Setup failed.' }

    $sums = foreach ($name in @("$stem.exe", "$stem-setup.exe")) {
        $target = Join-Path $release $name
        Copy-Item -LiteralPath (Join-Path $frozen $name) -Destination $target -Force
        (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash.ToLowerInvariant() + '  ' + $name
    }
    Set-Content -LiteralPath (Join-Path $release 'SHA256SUMS.txt') -Encoding ascii -Value $sums
    Write-Host "Release files in $release"
    $sums
}
finally {
    Pop-Location
}
