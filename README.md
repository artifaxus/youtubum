# YouTubum

Инструмент для производства YouTube-видео: от выбора ниши до готового ролика.
Каждый этап — отдельный модуль, который запускается из командной строки сам по себе,
а все модули обмениваются данными только через **папку видео**.

## Модули

| Модуль | Что делает | Технологии | Статус |
|---|---|---|---|
| `core` | настройки, схема папки видео, реестр промптов | pydantic | ✅ готов |
| `niche_analyzer` | поиск и оценка тем | YouTube Data API v3 | ⏳ |
| `script_generator` | план → главы сценария → озвучка | Claude (`claude-sonnet-5-5`), Gemini TTS (`gemini-3.8-flash-tts`, голос Iapetus) | ⏳ |
| `media_picker` | футажи и картинки под главы | Pexels, Pixabay, Wikimedia Commons | ⏳ |
| `auto_montage` | сборка ролика: озвучка + футажи + фоновая музыка, без субтитров | FFmpeg | ⏳ |
| `interface` | управление всем конвейером | Telegram-бот | ⏳ |

## Папка видео

```
~/.youtubum/projects/20261213-тайна-перевала/
├── project.json   манифест: тема, выбранные промпты, главы, статусы этапов
├── script/        план и тексты глав
├── media/         футажи и картинки
├── audio/         озвучка глав
└── render/        готовое видео
```

Этапы в `project.json → stages`: `niche → plan → script → voice → media → montage`,
у каждого статус `pending / running / done / failed / skipped`. Пути внутри манифеста
относительные, поэтому папку можно переносить между компьютерами.
Схема описана в [`src/youtubum/core/project.py`](src/youtubum/core/project.py).

## Промпты

Реестр хранит **до 5 промптов плана** и **до 5 промптов главы**. Каждый промпт плана
связан с одним промптом главы: по нему пишутся все главы сценария этого плана.
Один промпт главы может обслуживать несколько планов.

Промпты лежат вне репозитория, в `~/.youtubum/prompts/` (репозиторий публичный).
В промпте плана тема подставляется в `{{topic}}`; строка `Тема (название ролика): «»`
из исходных .docx превращается в плейсхолдер автоматически. В промпт главы контекст
(тема, план, номер и название части, объём, что было в прошлых частях) добавляется
блоком в конце, либо через плейсхолдеры `{{topic}}`, `{{plan}}`, `{{chapter_index}}`,
`{{chapter_title}}`, `{{chapter_brief}}`, `{{target_words}}`, `{{previous_chapters}}`.

```bash
youtubum prompts add-chapter chapter-main "Промпт на одну часть.docx" --title "Основной"
youtubum prompts add-plan plan-20 "20 мин структура.docx" --chapter chapter-main --minutes 20
youtubum prompts list
youtubum prompts link plan-20 chapter-fun        # перепривязать к другому промпту главы
youtubum prompts render-plan plan-20 "Тайна перевала Дятлова"
```

## Установка

Нужен Python 3.12+ (и позже FFmpeg для монтажа).

```bash
git clone https://github.com/artifaxus/youtubum && cd youtubum
python -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env    # и вписать ключи
```

```bash
youtubum project new "Тайна перевала Дятлова" --plan plan-45
youtubum project list
```

Фоновая музыка: положите инструментальные треки (mp3/wav) в `~/.youtubum/music/`.

## Разработка

```bash
pytest
ruff check . && ruff format --check .
```
