$ErrorActionPreference = "Stop"

Set-Location $PSScriptRoot

$env:DRAFT_SAVE_PATH = "C:/Users/86151/AppData/Local/JianyingPro/User Data/Projects/com.lveditor.draft"
$python = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    throw "Virtual environment not found. Run: python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -e `".[windows]`""
}

& $python main.py
