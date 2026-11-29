# Worker for Windows laptops.
#   .\scripts\start_worker.ps1 -Dispatcher http://<dispatcher-ip>:8700 [-Name w1] [-Label "..."] [-Caps text] [-Ocr] [-Extra "..."]
# Needs: Python 3.9+ (py launcher) and Ollama running locally. The text model is pulled once if missing.
# -Ocr: this laptop also OCRs scanned pages (PP-OCRv6 tiny). Run .\scripts\setup_ocr.ps1 once first; the worker then runs
#       in that environment and offers "ocr" only if the model loads and reads a test page at start-up.
# 4 GB laptops: keep the default -Caps text (qwen2.5:1.5b-instruct, about 1 GB).
# Start the Ollama server with OLLAMA_NUM_PARALLEL=1 and OLLAMA_MAX_LOADED_MODELS=1 (the dispatcher already sends
# each laptop one job at a time).
# Optional illustration worker, e.g.:  -Extra '--illustrate-backend cmd --illustrate-cmd "sd -m model.gguf -p {prompt} -o {out} -W 256 -H 256"'
param([Parameter(Mandatory = $true)][string]$Dispatcher, [string]$Name = "w1", [string]$Label = "", [string]$Caps = "text",
      [switch]$Ocr, [string]$Extra = "")
Set-Location (Split-Path $PSScriptRoot -Parent)
try { Invoke-RestMethod http://127.0.0.1:11434/api/version | Out-Null } catch { Write-Error "Ollama is not running. Start the Ollama app first."; exit 1 }
$extraArgs = if ($Extra) { [System.Management.Automation.PSParser]::Tokenize($Extra, [ref]$null) | ForEach-Object { $_.Content } } else { @() }
if ($Ocr) {
    $py = Join-Path $env:LOCALAPPDATA "frankenstein-ocr\venv\Scripts\python.exe"
    if (-not (Test-Path $py)) { Write-Error "OCR environment missing: run .\scripts\setup_ocr.ps1 first."; exit 1 }
    if ($Caps -notmatch "ocr") { $Caps = "$Caps,ocr" }
    & $py -m frankenstein.worker --dispatcher $Dispatcher --name $Name --pull-models --label $Label --caps $Caps @extraArgs
} else {
    py -m frankenstein.worker --dispatcher $Dispatcher --name $Name --pull-models --label $Label --caps $Caps @extraArgs
}
