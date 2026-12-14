#!/usr/bin/env bash
# Запуск Telegram-бота YouTubum на macOS и Linux: bash start-bot.sh
# Сначала проверяет настройки (youtubum doctor); если не хватает ключей — спрашивает их.
# Бот работает, пока открыто это окно. Остановить — Ctrl+C.
set -uo pipefail

cd "$(dirname "$0")" || exit 1
ROOT="$(pwd)"
PY="$ROOT/.venv/bin/python"
export PYTHONUTF8=1
# окно, открытое двойным щелчком, может не знать про Homebrew
for d in /opt/homebrew/bin /usr/local/bin; do
  case ":$PATH:" in *":$d:"*) ;; *) [ -d "$d" ] && PATH="$d:$PATH" ;; esac
done
export PATH

pause() { [ -t 0 ] && read -r -p "Нажмите Enter, чтобы закрыть окно…" _ || true; }

if [ ! -x "$PY" ]; then
  echo "YouTubum ещё не установлен. Запустите в Терминале: bash \"$ROOT/install.sh\""
  pause; exit 1
fi
YT() { "$PY" -m youtubum.cli "$@"; }

echo "Проверяю настройки…"
if ! YT doctor; then
  if [ -t 0 ]; then
    echo
    read -r -p "Ввести недостающие ключи сейчас? [Д/н] " reply || reply=""
    case "$reply" in [nNнН]*) pause; exit 1 ;; esac
    YT setup --only-missing
    echo
    YT doctor || { echo; echo "Бот не запущен: исправьте пункты [ XX ] выше."; pause; exit 1; }
  else
    exit 1
  fi
fi

echo
echo "Запускаю бота. Он работает, пока открыто это окно; остановить — Ctrl+C."
YT bot
code=$?
echo
echo "Бот остановлен (код $code)."
pause
exit $code
