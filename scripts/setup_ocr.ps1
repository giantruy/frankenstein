# One-time setup for the OCR laptop: PP-OCRv6 tiny on ONNX Runtime (no PaddlePaddle, no paddleocr package).
#   .\scripts\setup_ocr.ps1
# Creates a virtual environment at a SHORT path (%LOCALAPPDATA%\frankenstein-ocr\venv): onnxruntime's DLLs fail to load
# from long Windows paths ("The filename or extension is too long").
# Installs prebuilt wheels only (works on Windows ARM64): onnxruntime numpy opencv-python-headless shapely pyyaml.
# Downloads the official ONNX weights from Hugging Face (Apache-2.0, about 6 MB) into models\ocr\.
Set-Location (Split-Path $PSScriptRoot -Parent)
$venv = Join-Path $env:LOCALAPPDATA "frankenstein-ocr\venv"
$py = Join-Path $venv "Scripts\python.exe"
if (-not (Test-Path $py)) {
    if (Get-Command uv -ErrorAction SilentlyContinue) { uv venv $venv } else { py -m venv $venv }
}
if (Get-Command uv -ErrorAction SilentlyContinue) {
    uv pip install --only-binary :all: --python $py onnxruntime numpy opencv-python-headless shapely pyyaml
} else {
    & $py -m pip install --only-binary :all: onnxruntime numpy opencv-python-headless shapely pyyaml
}
foreach ($m in @("det", "rec")) {
    $dir = "models\ocr\PP-OCRv6_tiny_$m"
    New-Item -ItemType Directory -Force $dir | Out-Null
    foreach ($f in @("inference.onnx", "inference.yml")) {
        if (-not (Test-Path "$dir\$f")) {
            Invoke-WebRequest "https://huggingface.co/PaddlePaddle/PP-OCRv6_tiny_${m}_onnx/resolve/main/$f" -OutFile "$dir\$f"
        }
    }
}
& $py -c "from frankenstein.ocr_ppocr import PPOCR; o = PPOCR('models/ocr'); print('PP-OCRv6 ready:', o.names, 'loaded in', o.load_s, 's')"
Write-Host "Start this laptop's worker with:  .\scripts\start_worker.ps1 -Dispatcher http://<dispatcher-ip>:8700 -Ocr"
