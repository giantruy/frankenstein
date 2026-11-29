# Start Gemma 4 E2B (llama.cpp) on the MAIN laptop, for the coordinator. Either a local file or a Hugging Face model:
#   .\scripts\start_gemma.ps1 -Model C:\models\gemma-4-E2B-it-Q4_K_M.gguf [-Server C:\llama.cpp\llama-server.exe]
#   .\scripts\start_gemma.ps1 -Hf ggml-org/gemma-4-E2B-it-GGUF:Q4_0      [-Server ...]
# Always bound to 127.0.0.1 (only n8n on this laptop calls it) and ALWAYS with the key from secrets\main.key
# (n8n credential "Frankenstein main"): without --api-key-file, llama-server answers anyone.
# The laptop has about 6 GB free: E2B at Q4 is about 3.2-3.4 GB. If RAM gets tight with n8n running, use -Ctx 8192.
# CPU only by default (-ngl 0 --device none): on the main laptop, llama-server exits silently while loading the model
# if it tries a GPU backend. Pass -Gpu to let llama.cpp pick a device instead.
param([string]$Model = "", [string]$Hf = "", [string]$Server = "", [int]$Ctx = 12288, [int]$Port = 8090, [switch]$Gpu)
Set-Location (Split-Path $PSScriptRoot -Parent)
if (-not $Model -and -not $Hf) { Write-Error "give -Model <path to .gguf> or -Hf <repo:quant>, e.g. -Hf ggml-org/gemma-4-E2B-it-GGUF:Q4_0"; exit 1 }
if ($Model -and -not (Test-Path $Model)) { Write-Error "model file not found: $Model"; exit 1 }
if (-not (Test-Path secrets\main.key)) { Write-Error "secrets\main.key missing: unzip the keys zip into the Frankenstein folder"; exit 1 }
if (-not $Server) {
    $cmd = Get-Command llama-server -ErrorAction SilentlyContinue
    if (-not $cmd) { Write-Error "llama-server not found: pass -Server <path to llama-server.exe> or add llama.cpp to PATH"; exit 1 }
    $Server = $cmd.Source
}
$src = if ($Model) { @("-m", $Model) } else { @("-hf", $Hf) }
$dev = if ($Gpu) { @() } else { @("-ngl", "0", "--device", "none") }
$mode = if ($Gpu) { "GPU allowed" } else { "CPU only" }
Write-Host "Gemma on http://127.0.0.1:$Port  (key REQUIRED, from secrets\main.key; context $Ctx; $mode)"
& $Server @src --host 127.0.0.1 --port $Port --api-key-file secrets\main.key -c $Ctx --jinja @dev
