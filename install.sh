#!/usr/bin/env bash
# Установка YouTubum на macOS и Linux. Запуск в Терминале из папки YouTubum:
#
#   bash install.sh
#
# Что делает: ставит Python 3.12+ (Homebrew / apt / dnf / pacman / zypper; на Mac без
# Homebrew — установщик с python.org) и FFmpeg (на Mac — готовая сборка, в Linux — пакет,
# а если не вышло — готовая сборка; медленный сервер меняется на запасной),
# создаёт окружение .venv и ставит туда YouTubum, по шагам спрашивает ключи и пишет их
# в .env, создаёт папки данных и ярлык «YouTubum — бот». Повторный запуск безопасен:
# обновит зависимости и спросит только то, что ещё не заполнено.
#
# Параметры:
#   --yes            ничего не спрашивать (ключи потом: bash start-bot.sh или youtubum setup)
#   --no-system      не ставить Python и FFmpeg через менеджер пакетов
#   --no-shortcuts   не создавать ярлыки
#   --prompts ПАПКА  загрузить промпты из папки (prompts.toml или chapter-*/plan-* файлы)
set -euo pipefail

cd "$(dirname "$0")"
ROOT="$(pwd)"
VENV="$ROOT/.venv"
ASSUME_YES=0
NO_SYSTEM=0
NO_SHORTCUTS=0
PROMPTS_DIR=""

while [ $# -gt 0 ]; do
  case "$1" in
    --yes|-y) ASSUME_YES=1 ;;
    --no-system) NO_SYSTEM=1 ;;
    --no-shortcuts) NO_SHORTCUTS=1 ;;
    --prompts) shift; PROMPTS_DIR="${1:-}" ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) echo "Неизвестный параметр: $1" >&2; exit 2 ;;
  esac
  shift
done

if [ -t 1 ]; then B=$'\033[1m'; G=$'\033[32m'; Y=$'\033[33m'; R=$'\033[31m'; N=$'\033[0m'
else B=""; G=""; Y=""; R=""; N=""; fi
step() { printf '\n%s==> %s%s\n' "$B" "$*" "$N"; }
ok()   { printf '%s    %s%s\n' "$G" "$*" "$N"; }
warn() { printf '%s    %s%s\n' "$Y" "$*" "$N"; }
die()  { printf '\n%sОшибка: %s%s\n' "$R" "$*" "$N" >&2; exit 1; }
ask_yes() {  # ask_yes "Вопрос" → 0, если да (с --yes — всегда да)
  [ "$ASSUME_YES" = 1 ] && return 0
  local reply; read -r -p "    $1 [Д/н] " reply || reply=""
  case "$reply" in [nNнН]*) return 1 ;; *) return 0 ;; esac
}

# --- скачивание с запасными серверами ---------------------------------------------------
PY_FALLBACK_VERSION="3.14.11"  # для установщика с python.org (у 3.13 их больше не выпускают)
FFMPEG_HOME="${XDG_DATA_HOME:-$HOME/.local/share}/youtubum/ffmpeg"
[ -x "$FFMPEG_HOME/bin/ffmpeg" ] && export PATH="$FFMPEG_HOME/bin:$PATH"

sha256_of() {
  if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1" | cut -d' ' -f1
  else shasum -a 256 "$1" | cut -d' ' -f1; fi
}

# fetch ФАЙЛ МИН_КБ/с АДРЕС... — скачать с первого сервера, который отдаёт файл достаточно
# быстро. Сервер, который 30 секунд подряд медленнее МИН_КБ/с, бросаем и берём следующий;
# если медленные все — второй круг с любой скоростью (бросаем только зависший).
fetch() {
  local out="$1" min="$2" url limit secs code
  shift 2
  for limit in "$min:30" "10:60"; do
    secs="${limit#*:}"; limit="${limit%%:*}"
    [ "$limit" = 10 ] && warn "Все серверы медленные или недоступны — пробую ещё раз при любой скорости (прервать: Ctrl+C)."
    for url in "$@"; do
      echo "    Скачиваю: $url"
      code=0
      curl -fL --progress-bar --connect-timeout 20 --speed-limit $((limit * 1024)) --speed-time "$secs" \
        -A YouTubum-installer -o "$out" "$url" || code=$?
      [ "$code" = 0 ] && return 0
      if [ "$code" = 28 ]; then warn "слишком медленно (меньше $limit КБ/с) — беру другой сервер."
      else warn "не скачалось (код curl $code) — беру другой сервер."; fi
    done
  done
  rm -f "$out"
  return 1
}

# Готовая сборка FFmpeg (ffmpeg.martin-riedl.de: macOS и Linux, x86-64 и ARM, с libx264)
# в ~/.local/share/youtubum/ffmpeg/bin. YouTubum находит её сам, PATH трогать не нужно.
install_ffmpeg_static() {
  local os arch tool url final want tmp bin
  command -v curl >/dev/null 2>&1 && command -v unzip >/dev/null 2>&1 || { warn "Нужны curl и unzip."; return 1; }
  case "$PLATFORM" in mac) os=macos ;; *) os=linux ;; esac
  case "$(uname -m)" in
    x86_64|amd64) arch=amd64 ;;
    arm64|aarch64) arch=arm64 ;;
    *) warn "Нет готовой сборки FFmpeg для процессора $(uname -m)."; return 1 ;;
  esac
  tmp="$(mktemp -d)"
  mkdir -p "$FFMPEG_HOME/bin"
  for tool in ffmpeg ffprobe; do
    url="https://ffmpeg.martin-riedl.de/redirect/latest/$os/$arch/release/$tool.zip"
    # настоящий адрес архива: рядом с ним лежит его контрольная сумма
    final="$(curl -fsL -r 0-0 -o /dev/null -w '%{url_effective}' --connect-timeout 20 "$url" || true)"
    [ -n "$final" ] || final="$url"
    fetch "$tmp/$tool.zip" 200 "$final" || { rm -rf "$tmp"; return 1; }
    want="$(curl -fsL --connect-timeout 20 "$final.sha256" 2>/dev/null | grep -oE '[0-9a-fA-F]{64}' | head -1 || true)"
    if [ -n "$want" ] && [ "$(sha256_of "$tmp/$tool.zip")" != "$(printf '%s' "$want" | tr 'A-F' 'a-f')" ]; then
      warn "Архив $tool пришёл повреждённым (не совпала контрольная сумма)."
      rm -rf "$tmp"; return 1
    fi
    unzip -oq "$tmp/$tool.zip" -d "$tmp/$tool" || { rm -rf "$tmp"; return 1; }
    bin="$(find "$tmp/$tool" -type f -name "$tool" | head -1)"
    [ -n "$bin" ] || { warn "В архиве нет $tool."; rm -rf "$tmp"; return 1; }
    cp "$bin" "$FFMPEG_HOME/bin/$tool" && chmod 755 "$FFMPEG_HOME/bin/$tool"
  done
  rm -rf "$tmp"
  "$FFMPEG_HOME/bin/ffmpeg" -hide_banner -version >/dev/null 2>&1 || { warn "Скачанный FFmpeg не запускается."; return 1; }
  export PATH="$FFMPEG_HOME/bin:$PATH"
}

# Python с python.org для Mac без Homebrew. Пакет проверяется по подписи
# Python Software Foundation, поэтому зеркалу доверять не нужно.
install_python_pkg_mac() {
  local v="$PY_FALLBACK_VERSION" file pkg
  file="python-$v-macos11.pkg"
  pkg="$(mktemp -d)/$file"
  fetch "$pkg" 200 "https://www.python.org/ftp/python/$v/$file" \
    "https://registry.npmmirror.com/-/binary/python/$v/$file" \
    "https://mirrors.huaweicloud.com/python/$v/$file" || return 1
  if ! pkgutil --check-signature "$pkg" 2>/dev/null | grep -q "Python Software Foundation"; then
    warn "У скачанного установщика Python неверная подпись — не запускаю."
    return 1
  fi
  warn "Установщик Python спросит пароль от Mac."
  sudo installer -pkg "$pkg" -target / || return 1
  export PATH="/Library/Frameworks/Python.framework/Versions/${v%.*}/bin:$PATH"
}

OS="$(uname -s)"
case "$OS" in
  Darwin) PLATFORM=mac ;;
  Linux) PLATFORM=linux ;;
  *) die "этот скрипт для macOS и Linux. В Windows запустите install-windows.bat" ;;
esac

printf '%sУстановка YouTubum%s (%s)\nПапка: %s\n' "$B" "$N" "$OS" "$ROOT"

# --- Homebrew на macOS ----------------------------------------------------------------
brew_env() {
  for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
    if [ -x "$b" ]; then eval "$("$b" shellenv)"; return 0; fi
  done
  return 1
}

ensure_brew() {
  command -v brew >/dev/null 2>&1 && return 0
  brew_env && return 0
  warn "Для установки Python и FFmpeg на macOS нужен Homebrew (https://brew.sh)."
  warn "Он спросит пароль от Mac и может поставить инструменты разработчика Xcode — это 5–15 минут."
  ask_yes "Установить Homebrew сейчас?" || return 1
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
  brew_env || die "Homebrew не появился. Установите его по инструкции с https://brew.sh и запустите install.sh снова"
}

# --- Linux: менеджер пакетов ------------------------------------------------------------
linux_install() {  # linux_install python|ffmpeg
  local what="$1" sudo=""
  [ "$(id -u)" -ne 0 ] && sudo="sudo"
  if command -v apt-get >/dev/null 2>&1; then
    $sudo apt-get update -qq
    if [ "$what" = python ]; then $sudo apt-get install -y python3 python3-venv python3-pip
    else $sudo apt-get install -y ffmpeg; fi
  elif command -v dnf >/dev/null 2>&1; then
    if [ "$what" = python ]; then $sudo dnf install -y python3 python3-pip
    else $sudo dnf install -y ffmpeg || $sudo dnf install -y ffmpeg-free; fi
  elif command -v pacman >/dev/null 2>&1; then
    if [ "$what" = python ]; then $sudo pacman -S --needed --noconfirm python
    else $sudo pacman -S --needed --noconfirm ffmpeg; fi
  elif command -v zypper >/dev/null 2>&1; then
    if [ "$what" = python ]; then $sudo zypper --non-interactive install python3 python3-pip
    else $sudo zypper --non-interactive install ffmpeg; fi
  else
    return 1
  fi
}

# --- Python 3.12+ ------------------------------------------------------------------------
py_ok() {  # py_ok КОМАНДА → 0, если это Python 3.12+ с модулем venv
  "$1" -c 'import sys, venv; sys.exit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1
}

find_python() {
  local c
  for c in python3.13 python3.12 python3.14 python3 python \
      "/Library/Frameworks/Python.framework/Versions/${PY_FALLBACK_VERSION%.*}/bin/python3"; do
    if command -v "$c" >/dev/null 2>&1 && py_ok "$c"; then command -v "$c"; return 0; fi
  done
  if [ "$PLATFORM" = mac ] && command -v brew >/dev/null 2>&1; then
    for c in "$(brew --prefix)"/bin/python3.13 "$(brew --prefix)"/bin/python3.12; do
      if [ -x "$c" ] && py_ok "$c"; then echo "$c"; return 0; fi
    done
  fi
  return 1
}

step "Python 3.12 или новее"
[ "$PLATFORM" = mac ] && brew_env || true
PYTHON="$(find_python || true)"
if [ -z "$PYTHON" ] && [ "$NO_SYSTEM" = 0 ]; then
  warn "Подходящий Python не найден — ставлю."
  if [ "$PLATFORM" = mac ]; then
    if command -v brew >/dev/null 2>&1; then
      brew install python@3.13 || true
    elif ask_yes "Поставить Python $PY_FALLBACK_VERSION с python.org (быстро, без Homebrew)?"; then
      install_python_pkg_mac || warn "С python.org поставить не вышло."
    fi
    if [ -z "$(find_python || true)" ]; then ensure_brew && brew install python@3.13 || true; fi
  else
    linux_install python || warn "Не нашёл apt, dnf, pacman или zypper."
  fi
  PYTHON="$(find_python || true)"
fi
if [ -z "$PYTHON" ]; then
  if [ "$PLATFORM" = mac ]; then
    die "нужен Python 3.12+. Скачайте установщик с https://www.python.org/downloads/macos/ и запустите install.sh снова"
  fi
  die "нужен Python 3.12+ с модулем venv. В Ubuntu 22.04 и старше: sudo add-apt-repository ppa:deadsnakes/ppa && sudo apt install python3.12 python3.12-venv. Затем запустите install.sh снова"
fi
ok "$("$PYTHON" --version) — $PYTHON"

# --- FFmpeg --------------------------------------------------------------------------------
step "FFmpeg (монтаж)"
if command -v ffmpeg >/dev/null 2>&1 && command -v ffprobe >/dev/null 2>&1; then
  ok "уже установлен: $(command -v ffmpeg)"
elif [ "$NO_SYSTEM" = 1 ]; then
  warn "FFmpeg не найден, пропускаю (--no-system). Без него не будет монтажа."
else
  if [ "$PLATFORM" = mac ]; then
    # готовая сборка: два архива по ~25 МБ вместо Homebrew с сотней зависимостей
    install_ffmpeg_static || { warn "Готовая сборка не скачалась — пробую Homebrew."
      if ensure_brew; then brew install ffmpeg || warn "brew не смог поставить FFmpeg"; fi; }
  else
    if ! linux_install ffmpeg; then
      warn "Пакет ffmpeg поставить не вышло — качаю готовую сборку."
      install_ffmpeg_static || true
    elif command -v ffmpeg >/dev/null 2>&1 && ! ffmpeg -hide_banner -encoders 2>/dev/null | grep -q libx264; then
      # например, ffmpeg-free в Fedora: без H.264 монтаж не соберётся
      warn "В пакетном FFmpeg нет кодека H.264 — качаю готовую сборку."
      install_ffmpeg_static || true
    fi
  fi
  if command -v ffmpeg >/dev/null 2>&1 && command -v ffprobe >/dev/null 2>&1; then ok "установлен: $(command -v ffmpeg)"
  else warn "FFmpeg так и не найден. Без него не будет монтажа; бот подскажет."; fi
fi

# --- окружение и пакет ---------------------------------------------------------------------
step "Окружение Python (.venv) и зависимости"
if [ -x "$VENV/bin/python" ] && ! py_ok "$VENV/bin/python"; then
  warn "Старое окружение на неподходящем Python — пересоздаю."
  rm -rf "$VENV"
fi
if [ ! -x "$VENV/bin/python" ]; then
  "$PYTHON" -m venv "$VENV" || die "не удалось создать .venv. В Debian/Ubuntu: sudo apt install python3-venv"
fi
"$VENV/bin/python" -m pip install --quiet --upgrade pip
"$VENV/bin/python" -m pip install --quiet -e "$ROOT" || die "pip не смог установить зависимости (см. сообщения выше)"
ok "YouTubum установлен в $VENV"

YT() { PYTHONUTF8=1 "$VENV/bin/python" -m youtubum.cli "$@"; }

# --- ключи и папки ------------------------------------------------------------------------
step "Ключи и папки"
if [ "$ASSUME_YES" = 1 ] || [ ! -t 0 ]; then
  YT setup --no-input
else
  YT setup --only-missing
fi

PLAN_COUNT="$("$VENV/bin/python" -c 'from youtubum.core.config import get_settings as g; from youtubum.core.prompts import PromptRegistry as R; print(len(R(g().prompts_dir).plans))' 2>/dev/null || echo 0)"
if [ -z "$PROMPTS_DIR" ] && [ "$ASSUME_YES" = 0 ] && [ -t 0 ] && [ "$PLAN_COUNT" = 0 ]; then
  step "Промпты"
  echo "    Если у вас есть папка с промптами (prompts.toml или файлы chapter-*.md, plan-*.md),"
  echo "    перетащите её в это окно и нажмите Enter. Enter без папки — пропустить."
  read -r -p "    Папка: " PROMPTS_DIR || PROMPTS_DIR=""
  # Терминал macOS экранирует пробелы в перетащенном пути, а иногда берёт его в кавычки
  PROMPTS_DIR="${PROMPTS_DIR//\\ / }"
  PROMPTS_DIR="${PROMPTS_DIR#[\"\']}"; PROMPTS_DIR="${PROMPTS_DIR%[\"\']}"
  PROMPTS_DIR="${PROMPTS_DIR%% }"
fi
if [ -n "$PROMPTS_DIR" ]; then
  step "Промпты"
  YT prompts import "$PROMPTS_DIR" || warn "Промпты не загрузились (см. выше)."
fi

# --- ярлыки ----------------------------------------------------------------------------------
if [ "$NO_SHORTCUTS" = 0 ]; then
  step "Ярлыки"
  chmod +x "$ROOT/start-bot.sh" "$ROOT/start-bot.command" "$ROOT/install.sh" 2>/dev/null || true
  DATA_HOME="$("$VENV/bin/python" -c 'from youtubum.core.config import get_settings; print(get_settings().home)' 2>/dev/null || true)"
  DESKTOP="$HOME/Desktop"
  if command -v xdg-user-dir >/dev/null 2>&1; then DESKTOP="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$DESKTOP")"; fi
  if [ "$PLATFORM" = mac ]; then
    # снять карантин с файлов из скачанного ZIP, иначе macOS не даст открыть .command
    xattr -dr com.apple.quarantine "$ROOT" 2>/dev/null || true
    if [ -d "$DESKTOP" ]; then
      LAUNCHER="$DESKTOP/YouTubum — бот.command"
      printf '#!/bin/bash\nexec /bin/bash "%s/start-bot.sh"\n' "$ROOT" > "$LAUNCHER"
      chmod +x "$LAUNCHER"
      ok "На рабочем столе: «YouTubum — бот» (двойной щелчок запускает бота)"
    fi
  else
    APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
    mkdir -p "$APPS"
    ENTRY="[Desktop Entry]
Type=Application
Name=YouTubum — бот
Comment=Запустить Telegram-бота YouTubum
Exec=bash \"$ROOT/start-bot.sh\"
Path=$ROOT
Terminal=true
Icon=utilities-terminal
Categories=AudioVideo;"
    printf '%s\n' "$ENTRY" > "$APPS/youtubum-bot.desktop"
    ok "В меню приложений: «YouTubum — бот»"
    if [ -d "$DESKTOP" ]; then
      printf '%s\n' "$ENTRY" > "$DESKTOP/youtubum-bot.desktop"
      chmod +x "$DESKTOP/youtubum-bot.desktop"
      command -v gio >/dev/null 2>&1 && gio set "$DESKTOP/youtubum-bot.desktop" metadata::trusted true 2>/dev/null || true
      ok "На рабочем столе: «YouTubum — бот»"
    fi
  fi
  if [ -n "$DATA_HOME" ] && [ -d "$DESKTOP" ] && [ ! -e "$DESKTOP/YouTubum — папка" ]; then
    ln -s "$DATA_HOME" "$DESKTOP/YouTubum — папка" 2>/dev/null \
      && ok "На рабочем столе: «YouTubum — папка» (ролики, музыка, промпты)" || true
  fi
fi

# --- проверка ---------------------------------------------------------------------------------
step "Проверка"
if YT doctor --online; then
  printf '\n%sГотово!%s Запуск бота: двойной щелчок по «YouTubum — бот» или bash start-bot.sh\n' "$G" "$N"
else
  printf '\n%sУстановка закончена, но не всё настроено%s — см. пункты [ XX ] выше.\n' "$Y" "$N"
  printf 'Исправить ключи: bash start-bot.sh (спросит недостающие) или %s/bin/youtubum setup\n' "$VENV"
fi
