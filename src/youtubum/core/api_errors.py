"""Понятные сообщения об ошибках Claude и Gemini вместо трассировок SDK.

Первый живой запуск чаще всего упирается в ключ, баланс, лимиты или сеть.
SDK в этих случаях бросают свои исключения, которые CLI раньше не ловил:
в терминале и в боте человек видел трассировку Python. Здесь они переводятся
в одну строку по-русски с подсказкой, что поправить в .env.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager


def _message(body: object, fallback: str) -> str:
    """Текст ошибки из тела ответа API, если он там есть."""
    if isinstance(body, dict):
        err = body.get("error", body)
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
    return fallback


def explain_claude(exc: Exception, model: str | None = None) -> str:
    import anthropic

    if isinstance(exc, anthropic.APIConnectionError):
        if isinstance(exc, anthropic.APITimeoutError):
            return "Claude не ответил вовремя: проверьте интернет и повторите"
        return "Нет связи с Claude (api.anthropic.com): проверьте интернет или прокси"
    if not isinstance(exc, anthropic.APIStatusError):
        return f"Claude: {exc}"
    status = exc.status_code
    detail = _message(exc.body, exc.message)
    if status == 401:
        return "Claude не принял ключ: проверьте ANTHROPIC_API_KEY в .env"
    if status == 403:
        return f"У ключа нет доступа к Claude ({detail}): проверьте ANTHROPIC_API_KEY"
    if status == 404:
        return f"Модель {model or ''} не найдена: проверьте YOUTUBUM_LLM_MODEL в .env".replace(
            "  ", " "
        )
    if status == 429:
        return "Исчерпан лимит запросов к Claude: подождите минуту и повторите"
    if status == 529 or status >= 500:
        return f"Claude временно недоступен (HTTP {status}): повторите позже"
    if "credit balance" in detail.lower():
        return "На счёте Anthropic закончились деньги: пополните баланс в консоли Anthropic"
    return f"Claude отклонил запрос (HTTP {status}): {detail}"


def explain_gemini(
    exc: Exception, model: str | None = None, setting: str = "YOUTUBUM_TTS_MODEL"
) -> str:
    import httpx2
    from google.genai import errors

    if isinstance(exc, httpx2.TimeoutException):
        return "Gemini не ответил вовремя: проверьте интернет и повторите"
    if isinstance(exc, httpx2.TransportError):
        return (
            "Нет связи с Gemini (generativelanguage.googleapis.com): проверьте интернет или прокси"
        )
    if not isinstance(exc, errors.APIError):
        return f"Gemini: {exc}"
    code, detail = exc.code, exc.message or str(exc)
    if code in (401, 403) or (code == 400 and "api key" in detail.lower()):
        return "Gemini не принял ключ: проверьте GEMINI_API_KEY в .env"
    if code == 404:
        return f"Модель {model or ''} не найдена: проверьте {setting} в .env".replace("  ", " ")
    if code == 429:
        return "Исчерпана квота Gemini: подождите или проверьте лимиты ключа в Google AI Studio"
    if code >= 500:
        return f"Gemini временно недоступен (HTTP {code}): повторите позже"
    return f"Gemini отклонил запрос (HTTP {code}): {detail}"


@contextmanager
def claude_errors(error: type[Exception], model: str | None = None) -> Iterator[None]:
    """Ошибки SDK anthropic → error(понятный текст)."""
    import anthropic

    try:
        yield
    except anthropic.APIError as exc:
        raise error(explain_claude(exc, model)) from exc


@contextmanager
def gemini_errors(
    error: type[Exception], model: str | None = None, setting: str = "YOUTUBUM_TTS_MODEL"
) -> Iterator[None]:
    """Ошибки SDK google-genai и сети → error(понятный текст)."""
    import httpx2
    from google.genai import errors

    try:
        yield
    except (errors.APIError, httpx2.HTTPError) as exc:
        raise error(explain_gemini(exc, model, setting)) from exc
