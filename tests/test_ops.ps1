# Ops test (Windows): start.ps1 -Service, log rotation, check.ps1 exit codes.
# Usage: powershell -NoProfile -File tests/test_ops.ps1 [-Python <path>] [-Port 8777]
param(
    [string]$Python = '',
    [int]$Port = 8777
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$data = Join-Path $root 'tests\_ops_data'
if (-not $Python) {
    if ($env:TRIAGE_PYTHON) { $Python = $env:TRIAGE_PYTHON }
    else {
        $cmd = Get-Command python -ErrorAction SilentlyContinue
        if ($cmd) { $Python = $cmd.Source }
    }
}
if (-not $Python) { throw 'python not found; set TRIAGE_PYTHON or pass -Python' }
$pwshExe = (Get-Command pwsh -ErrorAction SilentlyContinue).Source
if (-not $pwshExe) { $pwshExe = (Get-Command powershell -ErrorAction Stop).Source }

function Invoke-Check([int]$p) {
    $proc = Start-Process -FilePath $pwshExe -ArgumentList @('-NoProfile', '-File', (Join-Path $root 'check.ps1'), '-Port', $p) -Wait -PassThru -NoNewWindow
    return $proc.ExitCode
}

Write-Output '=== ops: start.ps1 -Service / log rotation / check.ps1 ==='
Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue
$logDir = Join-Path $data 'logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$bytes = New-Object byte[] (11MB)
[System.Random]::new(7).NextBytes($bytes)
[IO.File]::WriteAllBytes((Join-Path $logDir 'app.log'), $bytes)

$job = Start-Job -ScriptBlock {
    param($root, $data, $python, $port)
    $env:TRIAGE_PYTHON = $python
    & (Join-Path $root 'start.ps1') -Port $port -DataDir $data -Service
} -ArgumentList $root, $data, $Python, $Port

try {
    $healthy = $false
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 500
        if ((Invoke-Check $Port) -eq 0) { $healthy = $true; break }
    }
    if (-not $healthy) {
        Receive-Job $job | Select-Object -Last 20 | Write-Output
        throw 'server did not become healthy via start.ps1 -Service'
    }
    Write-Output 'OK  start.ps1 -Service started; check.ps1 reports healthy'

    $rotated = Join-Path $logDir 'app.log.1'
    $current = Join-Path $logDir 'app.log'
    if (-not (Test-Path $rotated)) { throw 'log rotation did not happen (app.log.1 missing)' }
    $written = $false
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 500
        if ((Test-Path $current) -and ((Get-Item $current).Length -gt 0)) { $written = $true; break }
    }
    if (-not $written) { throw 'app.log has no content after 10s' }
    Write-Output 'OK  old 11MB log rotated to app.log.1; new log keeps growing'

    if ((Invoke-Check $Port) -ne 0) { throw 'check.ps1 exited non-zero for healthy server' }
    if ((Invoke-Check 8799) -eq 0) { throw 'check.ps1 should fail for a closed port' }
    Write-Output 'OK  check.ps1: healthy=0 / unreachable=non-zero'
} finally {
    $conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($conn) { Stop-Process -Id $conn.OwningProcess -Force -ErrorAction SilentlyContinue }
    Stop-Job $job -ErrorAction SilentlyContinue
    Remove-Job $job -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 500
    Remove-Item $data -Recurse -Force -ErrorAction SilentlyContinue
}
Write-Output 'ALL PASSED'
