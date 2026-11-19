# Gera o executável do Windows em dist\MonitorInternet\MonitorInternet.exe
# Uso (na pasta do projeto):  powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
uv sync
uv run python packaging\make_icons.py
uv run pyinstaller packaging\monitor-internet.spec --noconfirm --distpath dist --workpath build
Write-Host ""
Write-Host "Pronto: dist\MonitorInternet\MonitorInternet.exe"
