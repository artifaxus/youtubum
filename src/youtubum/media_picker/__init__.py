"""media-picker: кадры под главы из Pexels, Pixabay и Wikimedia Commons.

1. `youtubum media plan`  — Claude режет каждую главу на сцены (≈8 с текста) и пишет
   англоязычные запросы для стоков → media/scenes.json (можно править руками).
2. `youtubum media fetch` — поиск и скачивание кадров → media/chNN_SSS.*,
   project.json → chapters[].media (с долями start/end для монтажа), media/credits.md.

Отмечает этап media: done, когда у каждой сцены есть кадр.
"""
