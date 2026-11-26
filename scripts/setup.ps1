# Jarvis setup for Windows: virtual environment, dependencies, .env, wake-word model, microphone list.
# Run from anywhere:  powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    throw "Python launcher 'py' not found. Install Python 3.12 from https://www.python.org/downloads/ (tick 'Add to PATH')."
}

if (-not (Test-Path ".venv")) {
    Write-Host "Creating virtual environment (.venv)..." -ForegroundColor Cyan
    py -3.12 -m venv .venv
}

Write-Host "Installing dependencies..." -ForegroundColor Cyan
& .\.venv\Scripts\python.exe -m pip install --quiet --upgrade pip
& .\.venv\Scripts\python.exe -m pip install --quiet -r requirements.txt

Write-Host "Downloading the 'hey jarvis' wake-word model..." -ForegroundColor Cyan
& .\.venv\Scripts\python.exe -c "from openwakeword.utils import download_models; download_models(model_names=['hey_jarvis'])"

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env - open it and paste SPEKO_API_KEY and ANTHROPIC_API_KEY." -ForegroundColor Yellow
}

Write-Host "`nMicrophones (set JARVIS_MIC in .env to pick one):" -ForegroundColor Cyan
& .\.venv\Scripts\python.exe -m jarvis --mics

Write-Host "`nDone. Next:" -ForegroundColor Green
Write-Host "  .\.venv\Scripts\python -m jarvis --selftest   # check Speko STT / TTS / LLM"
Write-Host "  .\.venv\Scripts\python -m jarvis              # start Jarvis, HUD at http://127.0.0.1:8765"
