#!/usr/bin/env bash
# Установка YouTubum на macOS и Linux. Запуск в Терминале из папки YouTubum:
#
#   bash install.sh
#
# Что делает: ставит Python 3.12+ и FFmpeg (через Homebrew / apt / dnf / pacman / zypper),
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
  for c in python3.13 python3.12 python3.14 python3 python; do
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
    ensure_brew && brew install python@3.13 || true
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
    if ensure_brew; then brew install ffmpeg || warn "brew не смог поставить FFmpeg"; fi
  else
    linux_install ffmpeg || warn "Не смог поставить FFmpeg: поставьте пакет ffmpeg вручную."
  fi
  if command -v ffmpeg >/dev/null 2>&1; then ok "установлен: $(command -v ffmpeg)"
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
