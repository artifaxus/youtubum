# Установка YouTubum в Windows. Запускается из install-windows.bat двойным щелчком.
#
# Ставит Python 3.12+ (через winget, иначе прямо с python.org) и FFmpeg (находит уже
# установленный, например в C:\ffmpeg\bin; иначе качает с gyan.dev, а если тот медленный
# или недоступен — с зеркала на GitHub), создаёт окружение .venv и ставит туда
# YouTubum, по шагам спрашивает ключи и пишет их в .env, создаёт папки данных и ярлыки
# «YouTubum — бот» и «YouTubum — папка» на рабочем столе. Повторный запуск безопасен.
#
# Параметры: -Yes (ничего не спрашивать), -NoSystem (не ставить Python и FFmpeg),
#            -NoShortcuts (без ярлыков), -Prompts <папка> (загрузить промпты),
#            -FfmpegZip <архив> (поставить FFmpeg из уже скачанного zip),
#            -FfmpegUrl <адрес> (свой сервер для FFmpeg, пробуется первым).
param(
    [switch]$Yes,
    [switch]$NoSystem,
    [switch]$NoShortcuts,
    [string]$Prompts = "",
    [string]$FfmpegZip = "",
    [string[]]$FfmpegUrl = @()
)

. (Join-Path $PSScriptRoot "common.ps1")
. (Join-Path $PSScriptRoot "download.ps1")
Set-Location $Root
$Interactive = (Test-Interactive) -and -not $Yes
try { $Host.UI.RawUI.WindowTitle = "Установка YouTubum" } catch {}

function Stop-Install([string]$Text) {
    Write-Host ""
    Write-Host "Ошибка: $Text" -ForegroundColor Red
    if ($Interactive) { Wait-Close }
    exit 1
}

# Ничего не возвращает: вывод winget идёт прямо в окно, результат проверяет вызывающий
function Install-WithWinget([string]$Id, [string]$Name, [string[]]$Extra = @()) {
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Warn "Нет программы winget (она есть в Windows 11 и в «Установщике приложений» из Microsoft Store)."
        return
    }
    Write-Host "    Ставлю $Name через winget, это пара минут…"
    & winget install --exact --id $Id --source winget --silent `
        --accept-package-agreements --accept-source-agreements @Extra | Out-Host
    Update-SessionPath
}

# WScript.Shell сохраняет ярлык только под именем в кодировке ANSI («бот» → «???»),
# поэтому сохраняем под латинским именем и переименовываем средствами PowerShell
function Save-Shortcut($Shortcut, [string]$Path) {
    $Shortcut.Save()
    $target = $Path
    if (Test-Path -LiteralPath $target) { Remove-Item -LiteralPath $target -Force }
    Move-Item -LiteralPath $Shortcut.FullName -Destination $target
}

# Проверить кандидата: Python 3.12+ с venv → полный путь к python.exe
function Test-Python([string]$Exe, [string[]]$PyArgs = @()) {
    if (-not (Get-Command $Exe -ErrorAction SilentlyContinue)) { return $null }
    $code = "import sys, venv; print(sys.executable) if sys.version_info >= (3, 12) else None"
    try {
        $out = & $Exe @PyArgs -c $code 2>$null
        if ($LASTEXITCODE -eq 0 -and $out) { return ([string]($out | Select-Object -Last 1)).Trim() }
    } catch {}
    return $null
}

function Find-Python {
    $candidates = @(
        @("py", "-3.13"), @("py", "-3.12"), @("py", "-3"), @("python"), @("python3")
    )
    foreach ($c in $candidates) {
        $found = Test-Python $c[0] @($c | Select-Object -Skip 1)
        if ($found) { return $found }
    }
    foreach ($v in "313", "312", "314") {
        $exe = Join-Path $env:LOCALAPPDATA "Programs\Python\Python$v\python.exe"
        if (Test-Path $exe) { $found = Test-Python $exe; if ($found) { return $found } }
    }
    return $null
}

Write-Host "Установка YouTubum" -ForegroundColor White
Write-Host "Папка: $Root"

# Файлы из скачанного ZIP помечены как «из интернета» — снимаем пометку
Get-ChildItem -Path $Root -Recurse -File -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -notlike "*\.venv\*" } |
    Unblock-File -ErrorAction SilentlyContinue

# --- Python -----------------------------------------------------------------------------
Step "Python 3.12 или новее"
Update-SessionPath
$Python = Find-Python
if (-not $Python -and -not $NoSystem) {
    Warn "Подходящий Python не найден — ставлю Python 3.13."
    Install-WithWinget "Python.Python.3.13" "Python 3.13" @("--scope", "user")
    $Python = Find-Python
    if (-not $Python) {
        Warn "Через winget не вышло — ставлю Python $PythonFallbackVersion напрямую с python.org."
        Install-PythonDirect
        $Python = Find-Python
    }
}
if (-not $Python) {
    Stop-Install ("нужен Python 3.12 или новее. Скачайте его с https://www.python.org/downloads/windows/ " +
        "(в установщике отметьте «Add python.exe to PATH») и запустите установку YouTubum снова.")
}
Ok "$(& $Python --version) — $Python"

# --- FFmpeg ------------------------------------------------------------------------------
Step "FFmpeg (монтаж)"
$FfmpegDir = Find-FfmpegDir
if ($FfmpegDir) {
    # Нашёлся, но не в PATH (например, распакован вручную в C:\ffmpeg) — дописываем
    if (-not (Get-Command ffprobe.exe -CommandType Application -ErrorAction SilentlyContinue)) { Add-UserPath $FfmpegDir }
    Ok "уже установлен, скачивать не нужно: $FfmpegDir"
} elseif ($NoSystem) {
    Warn "FFmpeg не найден, пропускаю (-NoSystem). Без него не будет монтажа."
} else {
    $FfmpegDir = Install-Ffmpeg $FfmpegZip $FfmpegUrl
    if ($FfmpegDir) {
        Ok "установлен: $FfmpegDir"
    } else {
        Warn "FFmpeg поставить не удалось. Можно вручную, это 2 минуты:"
        Warn "  1) скачайте https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
        Warn "  2) распакуйте так, чтобы получилось C:\ffmpeg\bin\ffmpeg.exe"
        Warn "  3) запустите install-windows.bat снова — он найдёт FFmpeg сам."
        Warn "Или просто оставьте скачанный zip в папке «Загрузки» и запустите установку снова."
    }
}

# --- окружение и пакет -----------------------------------------------------------------------
Step "Окружение Python (.venv) и зависимости"
if ((Test-Path $VenvPy) -and -not (Test-Python $VenvPy)) {
    Warn "Старое окружение на неподходящем Python — пересоздаю."
    Remove-Item -Recurse -Force (Join-Path $Root ".venv")
}
if (-not (Test-Path $VenvPy)) {
    & $Python -m venv (Join-Path $Root ".venv")
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $VenvPy)) { Stop-Install "не удалось создать .venv" }
}
& $VenvPy -m pip install --quiet --disable-pip-version-check --upgrade pip
& $VenvPy -m pip install --quiet --disable-pip-version-check -e $Root
if ($LASTEXITCODE -ne 0) { Stop-Install "pip не смог установить зависимости (см. сообщения выше)" }
Ok "YouTubum установлен в $(Join-Path $Root '.venv')"

# --- ключи и папки --------------------------------------------------------------------------
Step "Ключи и папки"
if ($Interactive) { & $VenvPy @YT setup --only-missing }
else { & $VenvPy @YT setup --no-input }

$planCount = & $VenvPy -c "from youtubum.core.config import get_settings as g; from youtubum.core.prompts import PromptRegistry as R; print(len(R(g().prompts_dir).plans))"
if (-not $Prompts -and $Interactive -and "$planCount".Trim() -eq "0") {
    Step "Промпты"
    Write-Host "    Если у вас есть папка с промптами (prompts.toml или файлы chapter-*.md, plan-*.md),"
    Write-Host "    перетащите её в это окно и нажмите Enter. Enter без папки — пропустить."
    $Prompts = (Read-Host "    Папка").Trim().Trim('"').Trim("'")
}
if ($Prompts) {
    & $VenvPy @YT prompts import $Prompts
    if ($LASTEXITCODE -ne 0) {
        Warn "Промпты не загрузились (см. выше). Повторить: youtubum prompts import <папка>"
    }
}

# --- ярлыки ----------------------------------------------------------------------------------
if (-not $NoShortcuts) {
    Step "Ярлыки"
    $home_ = (& $VenvPy -c "from youtubum.core.config import get_settings; print(get_settings().home)" | Select-Object -Last 1)
    try {
        $shell = New-Object -ComObject WScript.Shell
        $ps = Join-Path $env:SystemRoot "System32\WindowsPowerShell\v1.0\powershell.exe"
        $startBot = Join-Path $PSScriptRoot "start-bot.ps1"
        $places = @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))
        foreach ($dir in $places) {
            if (-not $dir -or -not (Test-Path $dir)) { continue }
            $lnk = $shell.CreateShortcut((Join-Path $dir "youtubum-bot.tmp.lnk"))
            $lnk.TargetPath = $ps
            $lnk.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$startBot`""
            $lnk.WorkingDirectory = $Root
            $lnk.Description = "Запустить Telegram-бота YouTubum"
            $lnk.IconLocation = "$env:SystemRoot\System32\imageres.dll,18"
            Save-Shortcut $lnk (Join-Path $dir "YouTubum — бот.lnk")
        }
        Ok "«YouTubum — бот» на рабочем столе и в меню Пуск"
        $desktop = [Environment]::GetFolderPath("Desktop")
        if ($home_ -and (Test-Path $home_) -and $desktop) {
            $lnk = $shell.CreateShortcut((Join-Path $desktop "youtubum-folder.tmp.lnk"))
            $lnk.TargetPath = $home_
            $lnk.Description = "Ролики, музыка и промпты YouTubum"
            Save-Shortcut $lnk (Join-Path $desktop "YouTubum — папка.lnk")
            Ok "«YouTubum — папка» на рабочем столе (ролики, музыка, промпты): $home_"
        }
    } catch {
        Warn "Ярлыки создать не удалось: $($_.Exception.Message). Бота можно запускать файлом start-bot-windows.bat."
    }
}

# --- проверка ---------------------------------------------------------------------------------
Step "Проверка"
& $VenvPy @YT doctor --online
if ($LASTEXITCODE -eq 0) {
    Write-Host ""
    Write-Host "Готово! Запуск бота: ярлык «YouTubum — бот» на рабочем столе." -ForegroundColor Green
} else {
    Write-Host ""
    Write-Host "Установка закончена, но не всё настроено — см. пункты [ XX ] выше." -ForegroundColor Yellow
    Write-Host "Ярлык «YouTubum — бот» сам спросит недостающие ключи при запуске."
}
if ($Interactive) { Wait-Close }
exit 0
