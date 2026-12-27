# Windows PowerShell 5.1 / PowerShell 7. No installation or logon registration.
[CmdletBinding()]
param(
    [string] $Portable,
    [string] $AppDir
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (-not $Portable -and -not $AppDir) { throw 'Specify -Portable and/or -AppDir.' }
if ($Portable) {
    if ($Portable -notmatch '^(?:[A-Za-z]:[\\/]|\\\\)' -or
        $Portable -notmatch '\.exe$' -or -not (Test-Path -LiteralPath $Portable -PathType Leaf)) {
        throw '-Portable requires an absolute path to the single GUI executable.'
    }
}
if ($AppDir) {
    $AppDir = (Get-Item -LiteralPath $AppDir).FullName
    $cli = Join-Path $AppDir 'cx.exe'
    $gui = Join-Path $AppDir 'CostXray.exe'
    if (-not (Test-Path -LiteralPath $cli -PathType Leaf) -or
        -not (Test-Path -LiteralPath $gui -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $AppDir '_internal') -PathType Container)) {
        throw '-AppDir must contain cx.exe, CostXray.exe and _internal.'
    }
}

$utf8 = [Text.UTF8Encoding]::new($false, $true)
$tempBase = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
$name = 'cx-smoke-' + [guid]::NewGuid().ToString('N')
$sandbox = Join-Path $tempBase $name
$testHome = Join-Path $sandbox 'profile'
$store = Join-Path $testHome '.cost-xray'
$service = Join-Path $store 'service.json'
$thread = [guid]::NewGuid().ToString()
$saved = @{}

function Write-SmokeSession {
    $now = [DateTime]::UtcNow
    $calendar = [Globalization.CultureInfo]::InvariantCulture
    $folder = Join-Path $env:CODEX_HOME ('sessions\' + $now.ToString('yyyy\\MM\\dd', $calendar))
    [void][IO.Directory]::CreateDirectory($folder)
    $path = Join-Path $folder ('rollout-' + $now.ToString('yyyy-MM-ddTHH-mm-ss', $calendar) + "-$thread.jsonl")
    $items = @(
        @{ type = 'session_meta'; payload = @{
            id = $thread; originator = 'Codex Desktop'; cwd = $testHome
            base_instructions = 'Use the synthetic test data.'
        }}
        @{ type = 'turn_context'; payload = @{ turn_id = 't1'; model = 'gpt-4o' }}
        @{ type = 'response_item'; payload = @{ type = 'additional_tools'; tools = @(
            @{ type = 'function'; name = 'exec_command' }
            @{ type = 'function'; name = 'mcp__smoke__search' }
        )}}
        @{ type = 'response_item'; payload = @{
            type = 'message'; role = 'user'; content = 'SMOKE_PRIVATE_PROMPT'
        }}
        @{ type = 'response_item'; payload = @{
            type = 'function_call'; name = 'mcp__smoke__search'; call_id = 'tool1'
            arguments = '{"q":"SMOKE_PRIVATE_ARGUMENT"}'
        }}
        @{ type = 'token_usage_record'; payload = @{
            thread_id = $thread; turn_id = 't1'; response_id = 'r1'
            usage = @{ input_tokens = 512; cached_input_tokens = 64
                       output_tokens = 24; reasoning_output_tokens = 6 }
        }}
    )
    $lines = foreach ($item in $items) {
        # Match Desktop's record header. The streaming reader checks the first
        # 256 bytes before parsing the payload, which can span many megabytes.
        $record = [ordered]@{ timestamp = $now.ToString('o'); type = $item.type; payload = $item.payload }
        ConvertTo-Json -InputObject $record -Compress -Depth 10
    }
    [IO.File]::WriteAllLines($path, [string[]]$lines, $utf8)
}

function Set-SmokeEnvironment([string] $Key, $Value) {
    # On modern .NET an empty string sets a variable, even when passed as PS $null.
    if ($null -eq $Value) { $Value = [NullString]::Value }
    [Environment]::SetEnvironmentVariable($Key, $Value, 'Process')
}

function Invoke-SmokeProcess([string] $Exe, [string] $Arguments, [switch] $Console) {
    $options = @{
        FilePath = $Exe; ArgumentList = $Arguments; WorkingDirectory = $testHome
    }
    if ($Console) {
        $options.RedirectStandardOutput = Join-Path $sandbox 'stdout.txt'
        $options.RedirectStandardError = Join-Path $sandbox 'stderr.txt'
    }
    $process = Start-Process -WindowStyle Hidden -PassThru @options
    try {
        $null = $process.Handle
        if (-not $process.WaitForExit(90000)) {
            # Only terminate this exact test process. Never kill a PID from a state file.
            $process.Kill()
            $null = $process.WaitForExit(5000)
            throw "Timeout for $Exe $Arguments"
        }
        $process.WaitForExit()
        if ($process.ExitCode -ne 0) { throw "$Exe $Arguments failed ($($process.ExitCode))." }
        if ($Console) { return [IO.File]::ReadAllText($options.RedirectStandardOutput).Trim() }
    }
    finally { $process.Dispose() }
}

function Invoke-SmokeCli([string] $Arguments) {
    Invoke-SmokeProcess $cli $Arguments -Console
}

function Test-SmokeGui([string] $Exe, [string] $Label) {
    $result = Join-Path $sandbox "$Label result.json"
    Invoke-SmokeProcess $Exe ('--smoke-test "' + $result + '"')
    $report = ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($result, $utf8))
    if ($report.ok -ne $true -or $report.frozen -ne $true -or
        $report.tokenizer -ne 'o200k_base' -or $report.calls -ne 1 -or
        $report.categories -notcontains 'mcp' -or $report.categories -notcontains 'conversation' -or
        $report.version -notmatch '^\d+\.\d+\.\d+') {
        throw "$Label GUI did not return the expected frozen Desktop report."
    }
    Write-Host "$Label GUI $($report.version) passed."
    return $report.version
}

function Test-SmokeWorker {
    $state = ConvertFrom-Json -InputObject (Invoke-SmokeCli 'service status --json')
    $local = ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($service, $utf8))
    if (-not $state.running -or -not $state.owned -or $state.restarts -ne 0 -or
        $state.worker_pid -le 0 -or $state.worker_pid -ne $local.worker_pid -or
        $state.pid -ne $local.pid -or -not $local.instance) {
        throw 'Expected a running supervisor and reader in the test profile.'
    }
    return $local.instance
}

function Test-SmokeCli([string] $Version) {
    if ((Invoke-SmokeCli '--version') -ne $Version) { throw 'CLI and GUI versions differ.' }
    $json = Invoke-SmokeCli 'desktop --json --details'
    $data = ConvertFrom-Json -InputObject $json
    if ($data.attribution.tokenizer -ne 'o200k_base' -or $data.sessions.Count -ne 1 -or
        $data.sessions[0].id -ne $thread -or $data.sessions[0].calls.Count -ne 1 -or
        $json.Contains('SMOKE_PRIVATE_')) { throw 'Unexpected Desktop CLI report.' }
    $call = $data.sessions[0].calls[0]
    if ($call.fresh -ne 448 -or $call.cached -ne 64 -or $call.output -ne 24 -or
        $call.reasoning -ne 6 -or $call.usd -le 0 -or
        $call.breakdown.name -notcontains 'mcp__smoke__search') {
        throw 'Wrong Desktop usage, price or attribution.'
    }
    foreach ($metric in 'fresh', 'cached', 'output', 'reasoning') {
        $sum = ($call.breakdown | Measure-Object -Property $metric -Sum).Sum
        if ($sum -ne $call.$metric) { throw "Desktop breakdown mismatch for $metric." }
    }

    # Confirm the actual binary uses the new home before issuing any worker commands.
    $suffix = "$name\profile\.cost-xray\sessions"
    if (-not (Invoke-SmokeCli 'status').Contains($suffix)) { throw 'Wrong CLI profile.' }
    $before = ConvertFrom-Json -InputObject (Invoke-SmokeCli 'service status --json')
    if ($before.running -or (Test-Path -LiteralPath $service)) { throw 'Unexpected active worker.' }
    $folder = Join-Path $store 'sessions\claude\worker-test'
    [void][IO.Directory]::CreateDirectory($folder)
    $sample = @{
        ts = 1700000000; status = 200
        request = @{ model = 'claude-opus-4-8'; messages = @(@{role = 'user'; content = 'hi'}) }
        response = @{ streaming = $false; body = @{content = @(@{type = 'text'; text = 'ok'})} }
        usage = @{ input_tokens = 20; output_tokens = 10 }
    }
    $record = (ConvertTo-Json -InputObject $sample -Depth 10 -Compress) + [Environment]::NewLine
    [IO.File]::WriteAllText((Join-Path $folder 'raw.jsonl'), $record, $utf8)
    try {
        $null = Invoke-SmokeCli 'start'
        $first = Test-SmokeWorker
        $summary = Join-Path $folder 'summary.json'
        $deadline = [DateTime]::UtcNow.AddSeconds(35)
        while (-not (Test-Path -LiteralPath $summary)) {
            if ([DateTime]::UtcNow -gt $deadline) { throw 'The worker did not process the test capture.' }
            Start-Sleep -Milliseconds 100
        }
        # A category in the report can have an empty key. PSCustomObject cannot
        # represent it, including on Windows PowerShell 5.1.
        $text = [IO.File]::ReadAllText($summary, $utf8)
        if ($PSVersionTable.PSVersion.Major -ge 6) {
            $report = ConvertFrom-Json -InputObject $text -AsHashtable
        } else {
            Add-Type -AssemblyName System.Web.Extensions
            $report = [System.Web.Script.Serialization.JavaScriptSerializer]::new().DeserializeObject($text)
        }
        if ($report.n_turns -ne 1 -or $report.columns.fresh -ne 20 -or $report.columns.output -ne 10) {
            throw 'Wrong worker report totals.'
        }
        $null = Invoke-SmokeCli 'restart'
        # Allow a heartbeat so an immediately crashing reader cannot look healthy.
        Start-Sleep -Seconds 6
        if ((Test-SmokeWorker) -eq $first) { throw 'Worker did not restart.' }
    }
    finally {
        if (Test-Path -LiteralPath $service -PathType Leaf) { $null = Invoke-SmokeCli 'stop' }
    }
    $after = ConvertFrom-Json -InputObject (Invoke-SmokeCli 'service status --json')
    if ($after.running -or (Test-Path -LiteralPath $service) -or
        $after.autostart -ne $before.autostart -or $after.gui_autostart -ne $before.gui_autostart) {
        throw 'Worker still running or logon settings changed.'
    }
    Write-Host 'CLI, Desktop attribution and isolated worker lifecycle passed.'
}

function Assert-SmokeTree([IO.DirectoryInfo] $Directory) {
    # Older Windows PowerShell can follow junctions during recursive removal.
    foreach ($entry in $Directory.EnumerateFileSystemInfos()) {
        if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            throw "Unexpected link in the test profile. Inspect $sandbox."
        }
        if ($entry -is [IO.DirectoryInfo]) { Assert-SmokeTree $entry }
    }
}

$null = New-Item -ItemType Directory -Path $sandbox
try {
    $settings = @{
        USERPROFILE = $testHome; HOME = $testHome; CODEX_HOME = Join-Path $testHome '.codex'
        HOMEDRIVE = [IO.Path]::GetPathRoot($testHome).TrimEnd('\')
        HOMEPATH = $testHome.Substring([IO.Path]::GetPathRoot($testHome).Length - 1)
        APPDATA = Join-Path $testHome 'Roaming'; LOCALAPPDATA = Join-Path $testHome 'Local'
        TEMP = Join-Path $sandbox 'tmp'; TMP = Join-Path $sandbox 'tmp'; TMPDIR = Join-Path $sandbox 'tmp'
        PATH = Join-Path $sandbox 'empty-bin'; QT_QPA_PLATFORM = 'offscreen'
        COST_XRAY_LOCAL_COUNTS = '1'; DATA_GYM_CACHE_DIR = $null
        VIRTUAL_ENV = $null; _MEIPASS2 = $null; __PYVENV_LAUNCHER__ = $null
        HTTP_PROXY = 'http://127.0.0.1:1'; HTTPS_PROXY = 'http://127.0.0.1:1'
        ALL_PROXY = 'http://127.0.0.1:1'; NO_PROXY = 'localhost,127.0.0.1'
    }
    foreach ($key in [Environment]::GetEnvironmentVariables().Keys) {
        if ($key -match '^(PYTHON|PYINSTALLER|_PYI_|UV_|CONDA_|TIKTOKEN_|QT_|QML|CODEX_|OPENAI_|ANTHROPIC_|CLAUDE_|COST_XRAY_)' -and
            -not $settings.ContainsKey($key)) { $settings[$key] = $null }
    }
    foreach ($key in $settings.Keys) {
        $saved[$key] = [Environment]::GetEnvironmentVariable($key, 'Process')
        Set-SmokeEnvironment $key $settings[$key]
    }
    foreach ($directory in @($env:PATH, $env:TEMP, $env:APPDATA, $env:LOCALAPPDATA, $store)) {
        [void][IO.Directory]::CreateDirectory($directory)
    }
    Write-SmokeSession
    if ($Portable) {
        # Construct Cyrillic characters explicitly for Windows PowerShell's ANSI script decoder.
        $folder = Join-Path $sandbox ('Portable ' + (-join [char[]](0x422, 0x435, 0x441, 0x442)))
        [void][IO.Directory]::CreateDirectory($folder)
        $single = Join-Path $folder 'CostXray.exe'
        Copy-Item -LiteralPath $Portable -Destination $single
        $null = Test-SmokeGui $single 'Portable'
    }
    if ($AppDir) {
        $version = Test-SmokeGui $gui 'Installed'
        Test-SmokeCli $version
    }
}
finally {
    foreach ($key in $saved.Keys) {
        Set-SmokeEnvironment $key $saved[$key]
    }
    $tree = Get-Item -LiteralPath $sandbox -Force
    if ($tree.Parent.FullName.TrimEnd('\') -ne $tempBase.TrimEnd('\') -or $tree.Name -ne $name -or
        ($tree.Attributes -band [IO.FileAttributes]::ReparsePoint) -or (Test-Path -LiteralPath $service)) {
        throw "Unsafe to remove the test profile. Inspect $sandbox."
    }
    Assert-SmokeTree $tree
    Remove-Item -LiteralPath $tree.FullName -Recurse -Force
}
