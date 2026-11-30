param(
    [string]$BindHost = '127.0.0.1',
    [int]$Port = 8765,
    [string]$DataDir = '',
    [string]$SkillDir = '',
    [switch]$Service
)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here

if ($SkillDir) { $env:TRIAGE_SKILL_DIR = $SkillDir }
if (-not $DataDir) { $DataDir = Join-Path $here 'data' }
$env:TRIAGE_DATA_DIR = $DataDir
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUNBUFFERED = '1'

$py = $env:TRIAGE_PYTHON
if (-not $py) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { $py = $cmd.Source }
}
if (-not $py) { $py = 'python' }

if ($Service) {
    $logDir = Join-Path $DataDir 'logs'
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
    $log = Join-Path $logDir 'app.log'
    if ((Test-Path $log) -and ((Get-Item $log).Length -gt 10MB)) {
        Move-Item $log "$log.1" -Force
    }
    Write-Host ("Triage console: http://{0}:{1}  (log: {2})" -f $BindHost, $Port, $log)
    # Windows PowerShell 5.1 treats native stderr as an error record; keep it non-terminating
    # so uvicorn's INFO lines are redirected to the log instead of aborting the script.
    $oldPref = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $py -m uvicorn app:app --host $BindHost --port $Port *>> $log
    } finally {
        $ErrorActionPreference = $oldPref
    }
} else {
    Write-Host ("Triage console: http://{0}:{1}" -f $BindHost, $Port)
    & $py -m uvicorn app:app --host $BindHost --port $Port
}
