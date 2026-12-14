# YouTubum: decisions and project history

Settled choices for the project, with the reason where it is not obvious. Read this
before changing how a module works; if a decision changes, update this file in the same PR.

## Goal and scope

- A tool that produces long-form (20–60 min) voice-over YouTube videos for the owner and
  a few friends: niche analysis → script → voice-over → stock footage → montage.
- Driven from a **Telegram bot that runs on the user's own computer** (long polling, no
  server, no webhook). Every stage is also a plain CLI command.
- Main user is on **Windows 11** and is not a programmer; friends may use macOS/Linux.
  Installers and error messages must work without a terminal.
- User-facing language is **Russian** (README, CLI output, bot texts, code comments).

## Privacy: the repository is public

- Never commit the user's prompt texts, API keys, Telegram tokens or ids, or personal data.
- Prompts, video projects, music, reports and bot text overrides live in
  `YOUTUBUM_HOME` (default `~/.youtubum`), outside git. Tests use made-up prompts.
- Keys live only in the local `.env` (pydantic-settings). Users never paste them in chat;
  `youtubum setup` asks for them with hidden input.

## Architecture

- One package `src/youtubum`, one typer CLI `youtubum`, a subpackage per module:
  `core`, `niche_analyzer`, `script_generator`, `voiceover`, `media_picker`,
  `auto_montage`, `interface` (Telegram bot).
- Modules talk **only through the video folder**
  (`YOUTUBUM_HOME/projects/<id>/`: `project.json`, `script/`, `audio/`, `media/`, `render/`).
  Schema: `core/project.py`. Paths in the manifest are relative.
- Stages: `niche → plan → script → voice → media → montage`, each
  `pending|running|done|failed|skipped`.
- The bot runs each stage as a subprocess `python -m youtubum.cli …` (queue
  `YOUTUBUM_BOT_MAX_JOBS=1`; cancel kills the whole process group, including ffmpeg).

## Models and services

| Need | Choice |
|---|---|
| LLM (script, scene planning, topic ideas) | Claude `claude-sonnet-5-5`, adaptive thinking, effort `YOUTUBUM_LLM_EFFORT` (high) |
| Helper LLM when there is no Claude key | Gemini `gemini-3.8-flash` (`YOUTUBUM_HELPER_LLM=auto|claude|gemini`) |
| TTS | Gemini `gemini-3.8-flash-tts`, voice **Iapetus** |
| Stock media | Pexels, Pixabay, Wikimedia Commons |
| Niche data | YouTube Data API v3 (API key, no OAuth) + YouTube search autocomplete |
| Montage | FFmpeg |
| HTTP | `httpx2` (same as the anthropic / google-genai SDKs) |
| Bot | python-telegram-bot 22.x |
| Music | the user's own instrumental tracks in `YOUTUBUM_HOME/music` (chosen over Jamendo) |
| Subtitles | none, by decision |

## Prompts

- Up to **5 plan prompts** (one per target length: 20/30/45/60 min…) and up to
  **5 chapter prompts**. Each plan prompt is linked to one chapter prompt; one chapter
  prompt may serve several plans. Registry: `core/prompts.py`.
- `youtubum prompts import <dir>` reads a folder with `prompts.toml` (ids, titles,
  minutes, plan→chapter links) or falls back to file names (`plan-20.md`, `chapter-*.md`).
- Plan prompt gets the topic via `{{topic}}` (the `Тема (название ролика): «»` line from
  the original .docx is converted automatically). Chapter prompt gets context appended or
  via placeholders (`{{plan}}`, `{{chapter_title}}`, `{{target_words}}`, …).

## Per-module decisions

- **Script** (`script_generator`): plan → `script/plan.md`, parsed into chapters
  (`plan.json`, `project.json → chapters`); each chapter written separately with all
  previous chapters in context → `script/chNN.md`, markup stripped.
  Chapter words = minutes × `YOUTUBUM_WORDS_PER_MINUTE` (130). Claude calls stream
  (the SDK refuses non-stream calls with large `max_tokens`) and use the server-side
  model fallback.
- **Voice-over is a separate module** (`voiceover`, user's request): generate with Gemini
  TTS or import a ready file per chapter (`audio/chNN.ext`, `audio_source=imported`) or
  for the whole video (`voiceover_file`; montage prefers it). Imported files are copied
  without re-encoding. TTS limits: ~8k input tokens / ~10.9 min audio per call → chunks of
  `YOUTUBUM_TTS_CHUNK_CHARS`, cached in `audio/.parts/`; output 24 kHz mono PCM16. Text is
  read verbatim; style only via `YOUTUBUM_TTS_STYLE`.
- **Ready inputs**: topic, script and voice-over can each come from the user instead of
  generation (`project topic`, `script import`, `voice import`; bot: `/topic`, file or
  `/paste`, audio message). Script import splits on «Часть/Глава N», "Part N" or Markdown
  headings. **Media: no bulk upload** (user's choice), only single-scene replacement
  (bot: photo/video captioned `3.7`; CLI `media scene … --file`). Montage always runs.
- **Media** (`media_picker`): LLM splits chapters into ~8 s scenes with English stock
  queries → `media/scenes.json` (hand-editable). Scene positions are **fractions of the
  chapter** (by words), so planning works before voice-over. Files `media/chNN_SSS.ext`;
  credits in `media/credits.md`. Pexels allows 200 req/h → 24 h search cache, and a source
  that hits a rate limit is disabled for the rest of the run.
- **Montage** (`auto_montage`): 1920×1080, 30 fps, H.264; per-shot segments cached in
  `render/segments/` (replacing one scene re-renders only it), then concat copy.
  Voice normalised to −16 LUFS; music shuffled per project id, −15 dB under voice.
  Output: `render/final.mp4`, `render/youtube-chapters.txt`, and `render/edit/` for manual
  editing: `clips/` + `voice.wav` + `music.m4a` for CapCut, `premiere.xml` (FCP7 XML,
  Premiere Pro is the user's editor), `resolve.fcpxml` (FCPXML 1.10), `timeline.csv`.
  **No CapCut project generation** (closed format).
- **Niche analyzer** (`niche_analyzer`): candidate topics from the niche's top videos +
  autocomplete (`YOUTUBUM_NICHE_SUGGEST`), scored 0–100 with weights demand 0.40,
  opportunity 0.25, competition 0.25, format 0.10 (`metrics.py`) — a heuristic to tune
  after live runs. Own quota counter per Pacific day in `YOUTUBUM_HOME/niche/quota.json`,
  24 h response cache; `find` with 8 topics costs ≤ 917 units.
- **Tool toggles**: `YOUTUBUM_TOOL_NICHE|SCRIPT|VOICE|MEDIA=on|off` (bot `/tools`, CLI
  `youtubum tools off script`). An off tool needs no key and its step is done by the user.
  Added because the user cannot pay for the Claude API yet. Media off → dark background per
  chapter. Montage cannot be turned off.
- **Bot access**: `TELEGRAM_BOTFATHER_ACCESS=true` means the owner enabled BotFather →
  Bot Settings → Access → Restrict bot usage; then `TELEGRAM_ALLOWED_USERS` is optional.
  Both set → a user must pass both. Neither → nobody is allowed. The bot cannot verify the
  BotFather restriction, so startup and `doctor` warn about it.
- **Bot texts are user-editable**: all ~150 texts in `interface/texts.py`; overrides in
  `YOUTUBUM_HOME/bot_texts.toml` (TOML `'''` literal strings, `{placeholders}`), created on
  start and hot-reloaded (command menu needs a restart). Unedited entries are tracked in
  `.bot_texts.written.json` so new defaults still apply. Project card and "missing
  requirements" texts in `interface/pipeline.py` are still hardcoded.
- **Telegram file limits**: 20 MB download / 50 MB upload unless `TELEGRAM_API_URL` points
  to a self-hosted Bot API server. Larger results are reported as a local path.

## Installation

- `install-windows.bat` → `scripts/windows/install.ps1`; `install.sh` for macOS/Linux;
  `start-bot-*` launchers and desktop shortcuts; `youtubum setup` (key wizard),
  `youtubum doctor [--online]`. `.env` is read from the repo root and the current folder
  (current wins); `YOUTUBUM_ENV_FILE` overrides.
- GitHub downloads are very slow for the main user, so installers use mirrors and a speed
  rule: < 300 KB/s for 30 s → next server; second round accepts any speed.
  - Windows FFmpeg (no winget): existing install (PATH, `C:\ffmpeg\bin`, `C:\ffmpeg\*\bin`,
    Program Files, winget/scoop/choco dirs) → `-FfmpegZip` or newest `ffmpeg*.zip` in
    Downloads → gyan.dev essentials → GitHub mirror (sha256 from the API). Installed to
    `%LOCALAPPDATA%\YouTubum\ffmpeg`, bin added to user PATH via the registry.
  - Windows Python: winget `Python.Python.3.13`, fallback python.org 3.14 installer
    (+ mirrors), checked by Authenticode signature.
  - macOS: static FFmpeg build (sha256) then brew; Linux: distro package, static fallback
    (also when there is no libx264). Static dir `~/.local/share/youtubum/ffmpeg/bin`.
- `core/ffmpeg_path.py` prepends `YOUTUBUM_FFMPEG_DIR` / the installer's dir to PATH at CLI
  start, so they win over a system ffmpeg.

## Not yet verified live

Everything below passed only unit/e2e tests with fake APIs (`tests/fake_apis.py`):

- Real Claude, Gemini TTS and Gemini text (scene planning) calls with real keys.
- Pexels / Pixabay / Wikimedia (unreachable from the cloud sandbox).
- YouTube Data API with a live key; niche scoring weights.
- The bot with real Telegram.
- `premiere.xml` / `resolve.fcpxml` opened in real Premiere Pro / DaVinci Resolve.
- Installers on a real Windows PowerShell 5.1 machine and live download mirrors
  (covered only by the `install.yml` CI job).

## PR history

1 foundation (core, video folder, prompt registry) · 2 script generator · 3 voice-over as
a separate module + audio import · 4 media picker · 5 auto-montage + NLE exports ·
6 Telegram bot · 7 ready inputs (topic/script/scene) · 8 niche analyzer · 9 e2e test with
fake APIs · 10 installers, `setup`, `doctor` · 11 installer mirrors · 12 tool toggles ·
13 BotFather access + editable bot texts.
