# Запуск Telegram-бота YouTubum в Windows (ярлык «YouTubum — бот» или start-bot-windows.bat).
# Сначала проверяет настройки; если не хватает ключей — спрашивает их.
# Бот работает, пока открыто это окно. Остановить — Ctrl+C или закрыть окно.

. (Join-Path $PSScriptRoot "common.ps1")
Set-Location $Root
try { $Host.UI.RawUI.WindowTitle = "YouTubum — бот" } catch {}
Update-SessionPath

if (-not (Test-Path $VenvPy)) {
    Write-Host "YouTubum ещё не установлен: запустите install-windows.bat в папке $Root" -ForegroundColor Yellow
    Wait-Close
    exit 1
}

Write-Host "Проверяю настройки…"
& $VenvPy @YT doctor
if ($LASTEXITCODE -ne 0) {
    if (-not (Test-Interactive)) { exit 1 }
    Write-Host ""
    if (-not (Ask-Yes "Ввести недостающие ключи сейчас?")) { Wait-Close; exit 1 }
    & $VenvPy @YT setup --only-missing
    Write-Host ""
    & $VenvPy @YT doctor
    if ($LASTEXITCODE -ne 0) {
        Write-Host ""
        Write-Host "Бот не запущен: исправьте пункты [ XX ] выше." -ForegroundColor Red
        Wait-Close
        exit 1
    }
}

Write-Host ""
Write-Host "Запускаю бота. Он работает, пока открыто это окно; остановить — Ctrl+C." -ForegroundColor Green
$code = 1
try {
    & $VenvPy @YT bot
    $code = $LASTEXITCODE
} finally {
    Write-Host ""
    Write-Host "Бот остановлен."
    Wait-Close
}
exit $code
