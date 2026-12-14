"""Доступ к боту и то, что бот помнит между перезапусками."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


class AccessError(ValueError):
    pass


def parse_allowed_users(raw: str) -> frozenset[int]:
    """`TELEGRAM_ALLOWED_USERS`: числовые id через запятую, пробел или точку с запятой."""
    ids: set[int] = set()
    for part in raw.replace(";", ",").replace(" ", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if part.startswith("@"):
            raise AccessError(
                f"{part}: нужен числовой id, а не имя пользователя (узнать — у @userinfobot)"
            )
        try:
            ids.add(int(part))
        except ValueError:
            raise AccessError(f"{part!r} — не числовой Telegram id") from None
    return frozenset(ids)


def access_mode(allowed: frozenset[int], botfather: bool) -> str:
    """Кто проходит к боту.

    list — только id из TELEGRAM_ALLOWED_USERS (если ещё и BotFather ограничивает —
    нужно пройти оба); botfather — все, кого пропустил Telegram: владелец включил
    ограничение в BotFather (Bot Settings → Access → Restrict bot usage); none —
    никто: не задано ни то, ни другое.
    """
    if allowed:
        return "list"
    return "botfather" if botfather else "none"


class BotState:
    """Какой ролик сейчас выбран у каждого пользователя (bot_state.json в YOUTUBUM_HOME)."""

    def __init__(self, path: Path):
        self.path = path
        self._current: dict[str, str] = {}
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self._current = {str(k): str(v) for k, v in data.get("current", {}).items()}
            except (OSError, ValueError, AttributeError):
                self._current = {}

    def current(self, user_id: int) -> str | None:
        return self._current.get(str(user_id))

    def set_current(self, user_id: int, project_id: str | None) -> None:
        if project_id is None:
            self._current.pop(str(user_id), None)
        else:
            self._current[str(user_id)] = project_id
        self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"current": self._current}, ensure_ascii=False, indent=2)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".bot_state.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
