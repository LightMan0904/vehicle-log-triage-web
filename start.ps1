$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here

# 可选：用环境变量指定 Python 和 skill 目录
$py = $env:TRIAGE_PYTHON
if (-not $py) { $py = (Get-Command python -ErrorAction SilentlyContinue).Source }
if (-not $py) { $py = 'python' }
if (-not $env:TRIAGE_SKILL_DIR) {
    Write-Host "提示：未设置 TRIAGE_SKILL_DIR，登录后到「设置」里填写 skill 目录（含 scripts/）。"
}

$env:PYTHONIOENCODING = 'utf-8'
Write-Host "启动 http://127.0.0.1:8765"
& $py -m uvicorn app:app --host 127.0.0.1 --port 8765
