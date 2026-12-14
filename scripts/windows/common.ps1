# Общие функции для install.ps1 и start-bot.ps1 (Windows PowerShell 5.1 и PowerShell 7).

$ErrorActionPreference = "Continue"
$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$VenvPy = Join-Path $Root ".venv\Scripts\python.exe"

# Русские буквы в окне: вывод Python и PowerShell в UTF-8
try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}
$OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

function Step([string]$Text) { Write-Host ""; Write-Host "==> $Text" -ForegroundColor Cyan }
function Ok([string]$Text) { Write-Host "    $Text" -ForegroundColor Green }
function Warn([string]$Text) { Write-Host "    $Text" -ForegroundColor Yellow }

function Test-Interactive {
    return [Environment]::UserInteractive -and -not [Console]::IsInputRedirected
}

function Wait-Close {
    if (Test-Interactive) { Read-Host "Нажмите Enter, чтобы закрыть окно" | Out-Null }
}

function Ask-Yes([string]$Question) {
    $reply = Read-Host "    $Question [Д/н]"
    return -not ($reply -match '^\s*[nNнН]')
}

# Подхватить PATH, который только что поменял winget, без перезапуска окна
function Update-SessionPath {
    $parts = @($env:Path -split ';')
    $parts += [Environment]::GetEnvironmentVariable("Path", "Machine") -split ';'
    $parts += [Environment]::GetEnvironmentVariable("Path", "User") -split ';'
    $parts += Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links"
    $seen = @{}
    $clean = foreach ($p in $parts) {
        $t = $p.Trim()
        if ($t -and -not $seen.ContainsKey($t.ToLower())) { $seen[$t.ToLower()] = $true; $t }
    }
    $env:Path = $clean -join ';'
}

# Аргументы для запуска CLI: & $VenvPy @YT doctor; результат — в $LASTEXITCODE.
# Вызывать прямо в скрипте, не из функции и не через конвейер, иначе PowerShell
# перехватит вывод и вопросы мастера настройки не будут видны.
$YT = @("-m", "youtubum.cli")
