param([ValidateSet('local','lan','both')][string]$Mode='both')
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$servicePath = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'serve_trial.py')).Path
$pythonPath = (Resolve-Path -LiteralPath (Join-Path $root '.venv/Scripts/python.exe')).Path
$modes = if ($Mode -eq 'both') { @('lan','local') } else { @($Mode) }
foreach($target in $modes) {
    $pidFile = Join-Path $root ".trial/$target.pid"
    if (-not (Test-Path -LiteralPath $pidFile)) { continue }
    $portalId = [int](Get-Content -LiteralPath $pidFile -TotalCount 1)
    if ($portalId -le 0) { continue }
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$portalId"
    if (-not $proc) { continue }
    # Only stop our own verified service. A reused PID must never identify a different process.
    $command = $proc.CommandLine
    if ($proc.ExecutablePath -ne $pythonPath -or -not $command.Contains($servicePath) -or
        -not $command.Contains("--mode $target ")) {
        throw "PID $portalId does not belong to this portal. No stop attempted."
    }
    $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$portalId" |
        Where-Object { $_.Name -eq 'python.exe' -and $_.CommandLine.Contains($servicePath) -and
                       $_.CommandLine.Contains("--mode $target ") })
    foreach ($child in $children) {
        Stop-Process -Id $child.ProcessId -ErrorAction Stop
    }
    if ($children.Count -eq 0) { Stop-Process -Id $portalId -ErrorAction Stop }
    Wait-Process -Id $portalId -Timeout 8 -ErrorAction SilentlyContinue
    if (Get-Process -Id $portalId -ErrorAction SilentlyContinue) { throw "Portal $target is still running." }
    Set-Content -LiteralPath $pidFile -Value 0 -Encoding ASCII
    Write-Output "Stopped verified $target web service. Database retained."
}
