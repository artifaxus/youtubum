# Скачивание больших файлов для install.ps1: запасные серверы, контроль скорости,
# проверка контрольных сумм и подписей. Подключается после common.ps1.

# Windows PowerShell 5.1 по умолчанию не умеет TLS 1.2, без него GitHub и gyan.dev не открываются
try {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor
        [Net.SecurityProtocolType]::Tls12
} catch {}

# Своя папка программ YouTubum: сюда ставится FFmpeg, если его нет на компьютере
$ToolsDir = Join-Path $env:LOCALAPPDATA "YouTubum"
$FfmpegHome = Join-Path $ToolsDir "ffmpeg"
$UserAgent = "YouTubum-installer"

# Версия Python для прямой установки, если winget нет или он не справился.
# У 3.13 больше не выходят установщики для Windows, поэтому берём 3.14.
$PythonFallbackVersion = "3.14.11"

function Get-WebText([string]$Url) {
    try {
        return Invoke-RestMethod -Uri $Url -UseBasicParsing -TimeoutSec 20 -Headers @{ "User-Agent" = $UserAgent }
    } catch { return $null }
}

function Get-Sha256Text($Text) {
    if ($Text -is [byte[]]) { $Text = [Text.Encoding]::ASCII.GetString($Text) }
    if ("$Text" -match '([0-9a-fA-F]{64})') { return $Matches[1].ToUpper() }
    return ""
}

# Скачать файл с первого сервера, который отдаёт его достаточно быстро.
# $Sources — список @{ Name = "…"; Url = "…"; Sha256 = "…" } (Sha256 можно не указывать).
# Первый круг: если сервер 30 секунд подряд отдаёт медленнее $MinKBps КБ/с, бросаем его
# и идём к следующему. Если медленные или недоступны все, второй круг принимает любую
# скорость и бросает только зависший сервер. Возвращает $true, если файл скачан.
function Save-FromMirrors($Sources, [string]$OutFile, [int]$MinKBps = 300) {
    $curl = Join-Path $env:SystemRoot "System32\curl.exe"
    $rounds = @(
        @{ Limit = $MinKBps * 1024; Seconds = 30 },
        @{ Limit = 10 * 1024; Seconds = 60 }
    )
    for ($r = 0; $r -lt $rounds.Count; $r++) {
        if ($r -gt 0) {
            Warn "Все серверы медленные или недоступны. Пробую ещё раз и жду при любой скорости."
            Warn "Прервать: Ctrl+C (как поставить вручную — написано в конце установки)."
        }
        foreach ($src in $Sources) {
            if (-not $src.Url) { continue }
            Remove-Item -LiteralPath $OutFile -Force -ErrorAction SilentlyContinue
            Write-Host "    Скачиваю с $($src.Name): $($src.Url)"
            if (Test-Path $curl) {
                & $curl --location --fail --progress-bar --connect-timeout 20 `
                    --speed-limit $rounds[$r].Limit --speed-time $rounds[$r].Seconds `
                    --user-agent $UserAgent --output $OutFile $src.Url
                $code = $LASTEXITCODE
                if ($code -eq 28) {
                    Warn "$($src.Name): слишком медленно (меньше $([int]($rounds[$r].Limit / 1024)) КБ/с) — беру другой сервер."
                    continue
                }
                if ($code -ne 0) { Warn "$($src.Name): не скачалось (код curl $code) — беру другой сервер."; continue }
            } else {
                # curl.exe есть в Windows 10 1803+ и 11; без него — без контроля скорости
                try {
                    $wc = New-Object Net.WebClient
                    $wc.Headers["User-Agent"] = $UserAgent
                    $wc.DownloadFile($src.Url, $OutFile)
                } catch { Warn "$($src.Name): не скачалось: $($_.Exception.Message)"; continue }
            }
            if ($src.Sha256) {
                $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $OutFile).Hash
                if ($hash -ne $src.Sha256.ToUpper()) {
                    Warn "$($src.Name): файл пришёл повреждённым (не совпала контрольная сумма) — беру другой сервер."
                    continue
                }
                Ok "контрольная сумма совпала"
            }
            return $true
        }
    }
    Remove-Item -LiteralPath $OutFile -Force -ErrorAction SilentlyContinue
    return $false
}

# --- PATH пользователя ------------------------------------------------------------------------

# Дописать папку в PATH пользователя (навсегда) и этого окна. Пишем в реестр сами, а не через
# SetEnvironmentVariable: та превращает записи вида %USERPROFILE%\… в обычный текст.
function Add-UserPath([string]$Dir) {
    $norm = $Dir.TrimEnd('\')
    try {
        $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey("Environment")
        $raw = [string]$key.GetValue("Path", "", [Microsoft.Win32.RegistryValueOptions]::DoNotExpandEnvironmentNames)
        $parts = @($raw -split ';' | Where-Object { $_ })
        if (-not ($parts | Where-Object { $_.TrimEnd('\') -ieq $norm })) {
            $key.SetValue("Path", ((@($parts) + $norm) -join ';'), [Microsoft.Win32.RegistryValueKind]::ExpandString)
            # Сообщить Windows, что переменные поменялись: новые окна увидят PATH без перезагрузки
            [Environment]::SetEnvironmentVariable("YOUTUBUM_PATH_REFRESH", "1", "User")
            [Environment]::SetEnvironmentVariable("YOUTUBUM_PATH_REFRESH", $null, "User")
        }
        $key.Close()
    } catch {
        Warn "Не удалось дописать $norm в PATH: $($_.Exception.Message). YouTubum всё равно его найдёт."
    }
    if (-not (($env:Path -split ';') | Where-Object { $_.TrimEnd('\') -ieq $norm })) {
        $env:Path = "$norm;$env:Path"
    }
}

# --- FFmpeg ------------------------------------------------------------------------------------

# Папка, где лежат рабочие ffmpeg.exe и ffprobe.exe
function Test-FfmpegDir([string]$Dir) {
    if (-not $Dir) { return $false }
    $ff = Join-Path $Dir "ffmpeg.exe"
    if (-not ((Test-Path -LiteralPath $ff) -and (Test-Path -LiteralPath (Join-Path $Dir "ffprobe.exe")))) {
        return $false
    }
    try { & $ff -hide_banner -version 2>$null | Out-Null; return ($LASTEXITCODE -eq 0) } catch { return $false }
}

# Уже установленный FFmpeg: в PATH или в обычных местах, где его оставляют вручную
# (C:\ffmpeg\bin, C:\ffmpeg\<папка из архива>\bin, Program Files, winget, scoop, choco).
function Find-FfmpegDir {
    $cmd = Get-Command ffmpeg.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($cmd) {
        $dir = Split-Path -Parent $cmd.Source
        if (Test-FfmpegDir $dir) { return $dir }
    }
    $drive = if ($env:SystemDrive) { $env:SystemDrive } else { "C:" }
    $patterns = @(
        $env:YOUTUBUM_FFMPEG_DIR,
        (Join-Path $FfmpegHome "bin"),
        "$drive\ffmpeg\bin", "$drive\ffmpeg", "$drive\ffmpeg\*\bin",
        "$env:ProgramFiles\ffmpeg\bin", "$env:ProgramFiles\ffmpeg\*\bin",
        "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\Gyan.FFmpeg*\*\bin",
        "$env:USERPROFILE\scoop\apps\ffmpeg\current\bin",
        "$env:ProgramData\chocolatey\lib\ffmpeg*\tools\ffmpeg\bin"
    )
    foreach ($p in $patterns) {
        if (-not $p) { continue }
        foreach ($d in @(Resolve-Path -Path $p -ErrorAction SilentlyContinue)) {
            if (Test-FfmpegDir $d.ProviderPath) { return $d.ProviderPath }
        }
    }
    return $null
}

# Откуда качать сборку FFmpeg (essentials: есть libx264 и aac, ~100 МБ).
# Свои адреса из -FfmpegUrl идут первыми, затем gyan.dev, затем зеркало на GitHub.
function Get-FfmpegSources([string[]]$Extra = @()) {
    $list = @()
    foreach ($u in $Extra) { if ($u) { $list += @{ Name = "свой адрес"; Url = $u } } }
    $gyan = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
    $list += @{ Name = "gyan.dev"; Url = $gyan; Sha256 = (Get-Sha256Text (Get-WebText "$gyan.sha256")) }
    $release = Get-WebText "https://api.github.com/repos/GyanD/codexffmpeg/releases/latest"
    $asset = $null
    if ($release) {
        $asset = @($release.assets) | Where-Object { $_.name -match '^ffmpeg-[\d.]+-essentials_build\.zip$' } |
            Select-Object -First 1
    }
    if ($asset) {
        $list += @{ Name = "GitHub"; Url = $asset.browser_download_url; Sha256 = (Get-Sha256Text $asset.digest) }
    } else {
        # API GitHub недоступен (или лимит запросов) — номер версии подскажет gyan.dev
        $ver = "$(Get-WebText 'https://www.gyan.dev/ffmpeg/builds/release-version')".Trim()
        if ($ver -match '^[\d.]+$') {
            $list += @{ Name = "GitHub"; Url = "https://github.com/GyanD/codexffmpeg/releases/download/$ver/ffmpeg-$ver-essentials_build.zip" }
        }
    }
    return ,$list
}

# Архив FFmpeg, скачанный вручную в «Загрузки» (самый свежий)
function Find-DownloadedFfmpegZip {
    $dl = Join-Path $env:USERPROFILE "Downloads"
    if (-not (Test-Path -LiteralPath $dl)) { return $null }
    $zip = Get-ChildItem -LiteralPath $dl -Filter "ffmpeg*.zip" -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($zip) { return $zip.FullName }
    return $null
}

# Распаковать архив сборки в %LOCALAPPDATA%\YouTubum\ffmpeg → путь к папке bin или $null
function Expand-Ffmpeg([string]$Zip) {
    New-Item -ItemType Directory -Force -Path $ToolsDir | Out-Null
    $tmp = Join-Path $ToolsDir "ffmpeg.new"
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    try {
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [IO.Compression.ZipFile]::ExtractToDirectory($Zip, $tmp)
    } catch {
        Warn "Архив $Zip не распаковался: $($_.Exception.Message)"
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
        return $null
    }
    $exe = Get-ChildItem -LiteralPath $tmp -Recurse -Filter "ffmpeg.exe" -File |
        Where-Object { Test-Path -LiteralPath (Join-Path $_.DirectoryName "ffprobe.exe") } |
        Select-Object -First 1
    if (-not $exe) {
        Warn "В архиве $Zip нет ffmpeg.exe и ffprobe.exe."
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
        return $null
    }
    # ffmpeg-9.1-essentials_build\bin\ffmpeg.exe → переносим ffmpeg-9.1-essentials_build целиком
    $build = Split-Path -Parent $exe.DirectoryName
    if (Test-Path -LiteralPath $FfmpegHome) {
        Remove-Item -LiteralPath $FfmpegHome -Recurse -Force -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $FfmpegHome) {
            Warn "Не могу заменить $FfmpegHome — закройте бота и программы, которые используют FFmpeg."
            Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
            return $null
        }
    }
    Move-Item -LiteralPath $build -Destination $FfmpegHome
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    $bin = Join-Path $FfmpegHome "bin"
    if (Test-FfmpegDir $bin) { return $bin }
    Warn "FFmpeg из $Zip не запускается."
    return $null
}

# Поставить FFmpeg: архив из -FfmpegZip или из «Загрузок», иначе скачать → папка bin или $null
function Install-Ffmpeg([string]$LocalZip, [string[]]$ExtraUrls = @()) {
    $zips = @()
    if ($LocalZip) { $zips += $LocalZip } else { $found = Find-DownloadedFfmpegZip; if ($found) { $zips += $found } }
    foreach ($zip in $zips) {
        if (-not (Test-Path -LiteralPath $zip)) { Warn "Нет файла $zip"; continue }
        Write-Host "    Беру скачанный архив: $zip"
        $bin = Expand-Ffmpeg $zip
        if ($bin) { Add-UserPath $bin; return $bin }
    }
    $zip = Join-Path $env:TEMP "youtubum-ffmpeg.zip"
    Write-Host "    Скачиваю FFmpeg (~100 МБ). Если сервер окажется медленным, перейду на запасной."
    if (-not (Save-FromMirrors (Get-FfmpegSources $ExtraUrls) $zip 300)) { return $null }
    $bin = Expand-Ffmpeg $zip
    Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue
    if ($bin) { Add-UserPath $bin }
    return $bin
}

# --- Python ------------------------------------------------------------------------------------

# Поставить Python с python.org (или его зеркал) без winget. Установщик проверяется по
# цифровой подписи Python Software Foundation, поэтому зеркалу не нужно доверять.
function Install-PythonDirect {
    $v = $PythonFallbackVersion
    $arch = if ($env:PROCESSOR_ARCHITECTURE -eq "ARM64") { "arm64" } else { "amd64" }
    $file = "python-$v-$arch.exe"
    $sources = @(
        @{ Name = "python.org"; Url = "https://www.python.org/ftp/python/$v/$file" },
        @{ Name = "зеркало npmmirror"; Url = "https://registry.npmmirror.com/-/binary/python/$v/$file" },
        @{ Name = "зеркало Huawei Cloud"; Url = "https://mirrors.huaweicloud.com/python/$v/$file" }
    )
    $exe = Join-Path $env:TEMP $file
    Write-Host "    Скачиваю Python $v (~30 МБ)…"
    if (-not (Save-FromMirrors $sources $exe 200)) { return }
    $sig = Get-AuthenticodeSignature -LiteralPath $exe
    if ($sig.Status -ne "Valid" -or "$($sig.SignerCertificate.Subject)" -notmatch "Python Software Foundation") {
        Warn "У скачанного установщика Python неверная подпись ($($sig.Status)) — не запускаю."
        Remove-Item -LiteralPath $exe -Force -ErrorAction SilentlyContinue
        return
    }
    Write-Host "    Ставлю Python $v для текущего пользователя, это минута-другая…"
    $p = Start-Process -FilePath $exe -Wait -PassThru `
        -ArgumentList "/quiet", "InstallAllUsers=0", "PrependPath=1", "Include_test=0"
    Remove-Item -LiteralPath $exe -Force -ErrorAction SilentlyContinue
    if ($p.ExitCode -ne 0) { Warn "Установщик Python завершился с кодом $($p.ExitCode)." }
    Update-SessionPath
}
