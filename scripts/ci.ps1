#!/usr/bin/env pwsh
# Offline CI checks (no model calls, no server, no real data).
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = if ($env:PYTHON) { $env:PYTHON } else { 'python' }

Write-Host '== Python compile =='
& $py -m compileall -q triage app.py

Write-Host '== JavaScript syntax =='
node --check static/app.js
node --check static/ui.js

Write-Host '== Offline unit tests =='
& $py tests/run_all.py --unit-only
