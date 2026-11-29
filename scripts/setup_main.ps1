# One-time setup of the MAIN laptop (n8n + Gemma + dispatcher). Run from the Frankenstein folder:
#   .\scripts\setup_main.ps1                 first time: checks, imports keys + workflows into n8n, activates them
#   .\scripts\setup_main.ps1 -WorkflowsOnly  after device addresses change (new n8n\*.json from tools\build_n8n.py)
# Stop n8n (Ctrl+C in its window) before running this; start it again afterwards.
param([switch]$WorkflowsOnly)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
$ok = $true
function Check($name, $cond, $fix) { if ($cond) { Write-Host "  OK   $name" -ForegroundColor Green } else { Write-Host "  MISSING  $name  ->  $fix" -ForegroundColor Yellow; $script:ok = $false } }

Write-Host "Checking the main laptop..."
$nodeV = try { (node --version) } catch { "" }
$nodeMajor = if ($nodeV -match "^v(\d+)") { [int]$Matches[1] } else { 0 }
Check "Node 20-24 ($nodeV)" ($nodeMajor -ge 20 -and $nodeMajor -le 24) "nvm install 22; nvm use 22 (admin PowerShell)"
Check "n8n" ([bool](Get-Command n8n -ErrorAction SilentlyContinue)) "npm install -g n8n"
Check "Python (py)" ([bool](Get-Command py -ErrorAction SilentlyContinue)) "install Python 3.9+ from python.org"
Check "config\devices.json" (Test-Path config\devices.json) "get it from the shared zip"
Check "n8n\ workflows" ((Get-ChildItem n8n\frankenstein-*.json -ErrorAction SilentlyContinue).Count -eq 3) "py tools\build_n8n.py"
if (-not $WorkflowsOnly) {
    Check "secrets\main.key (Gemma)" (Test-Path secrets\main.key) "unzip the keys zip into the Frankenstein folder"
    Check "secrets\dispatcher-webhook.key" (Test-Path secrets\dispatcher-webhook.key) "unzip the keys zip into the Frankenstein folder"
    Check "secrets\n8n-credentials.json" (Test-Path secrets\n8n-credentials.json) "unzip the keys zip (or it was already imported and deleted: use -WorkflowsOnly)"
}
if (-not $ok) { Write-Host "`nFix the items above, then run this script again." -ForegroundColor Yellow; exit 1 }
if (Get-NetTCPConnection -LocalPort 5678 -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "`nn8n is running. Stop it first (Ctrl+C in its window), then run this script again." -ForegroundColor Yellow; exit 1
}

if (-not $WorkflowsOnly) {
    Write-Host "`nImporting the device keys into n8n's encrypted credential store..."
    n8n import:credentials --input=secrets\n8n-credentials.json
    if ($LASTEXITCODE -ne 0) { Write-Error "credential import failed" }
    Remove-Item secrets\n8n-credentials.json -Confirm:$false
    Write-Host "  imported; deleted secrets\n8n-credentials.json (n8n keeps the keys encrypted)"
}

Write-Host "`nImporting the three Frankenstein workflows..."
$tmp = Join-Path $env:TEMP "frankenstein-n8n-import"
if (Test-Path $tmp) { Remove-Item -Recurse -Force $tmp -Confirm:$false }
New-Item -ItemType Directory $tmp | Out-Null
Copy-Item n8n\frankenstein-*.json $tmp
n8n import:workflow --separate --input=$tmp
if ($LASTEXITCODE -ne 0) { Write-Error "workflow import failed" }
foreach ($f in Get-ChildItem n8n\frankenstein-*.json) {
    $id = (Get-Content $f.FullName -Raw | ConvertFrom-Json).id
    n8n update:workflow --id=$id --active=true | Out-Null
    Write-Host "  activated $($f.BaseName) ($id)"
}

Write-Host "`nDone. Next:" -ForegroundColor Green
Write-Host "  1. Start Gemma:        .\scripts\start_gemma.ps1 -Model <path to gemma-4-E2B-it-Q4_K_M.gguf>"
Write-Host "  2. Start n8n:          `$env:EXECUTIONS_DATA_SAVE_ON_SUCCESS='none'; n8n start"
Write-Host "     Open http://localhost:5678 and check the three 'Frankenstein' workflows are Active."
Write-Host "  3. Start the board:    .\scripts\start_main.ps1"
Write-Host "  4. Smoke test:         `$env:FRANK_N8N_WEBHOOK_KEY=(Get-Content secrets\dispatcher-webhook.key -Raw).Trim(); py tools\smoke_test.py"
