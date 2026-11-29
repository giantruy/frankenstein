# Main laptop: start the Frankenstein dispatcher + job board for the n8n + Gemma cluster.
#   .\scripts\start_main.ps1
# Before this: Gemma's llama-server and n8n are running, the Frankenstein workflow is imported and active (docs/DEVICES.md).
# The dispatcher never holds device keys: every model call goes through n8n. It only needs the webhook key, which it
# reads from secrets\dispatcher-webhook.key into this process's environment (never printed).
Set-Location (Split-Path $PSScriptRoot -Parent)
if (-not (Test-Path config\devices.json)) { Write-Error "config\devices.json missing: copy config\devices.example.json and set the hosts."; exit 1 }
if (-not (Test-Path secrets\dispatcher-webhook.key)) { Write-Error "secrets\dispatcher-webhook.key missing: run py tools\make_keys.py"; exit 1 }
$env:FRANK_CONFIG = "config\frankenstein.cluster.json"
$env:FRANK_DEVICES = "config\devices.json"
$env:FRANK_N8N_WEBHOOK_KEY = (Get-Content secrets\dispatcher-webhook.key -Raw).Trim()
try { Invoke-RestMethod http://127.0.0.1:5678/healthz | Out-Null } catch { Write-Warning "n8n does not answer on :5678 yet" }
try { Invoke-RestMethod http://127.0.0.1:8090/health | Out-Null } catch { Write-Warning "Gemma llama-server does not answer on :8090 yet" }
Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.IPAddress -notlike '127.*' -and $_.IPAddress -notlike '169.254*' } |
  ForEach-Object { Write-Host "Job board on the LAN: http://$($_.IPAddress):8700/   ($($_.InterfaceAlias))" }
py -m frankenstein.dispatcher
