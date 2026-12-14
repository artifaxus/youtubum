# CLAUDE.md

YouTubum: a tool that makes long voice-over YouTube videos (niche → script → voice-over →
stock footage → montage), driven by a Telegram bot running on the user's own computer.
Settled decisions, reasons and what is still unverified: **[docs/decisions.md](docs/decisions.md)**.
User-facing docs (Russian): [README.md](README.md).

## Hard rules

- **The repository is public.** Never commit the user's prompt texts, API keys, Telegram
  tokens/ids or personal data. Prompts, projects, music and bot text overrides live in
  `YOUTUBUM_HOME` (default `~/.youtubum`), outside git; keys only in the local `.env`.
  Tests use made-up prompts.
- User-facing text is **Russian**: README, CLI output, bot texts, error hints, code
  comments, PR titles and descriptions. Keep the README in sync with behaviour changes.
- The main user is non-technical and on Windows 11: every new requirement must be handled
  by the installers / `youtubum setup` / `youtubum doctor`, with a clear Russian hint.

## Architecture

- One package `src/youtubum`, typer CLI `youtubum` (`cli.py` mounts the sub-apps).
  - `core/` — settings (`config.py`, pydantic-settings, all `YOUTUBUM_*` vars), video
    folder schema (`project.py`), prompt registry (`prompts.py`, `prompt_bundle.py`),
    `.env` editing and setup wizard (`envfile.py`, `wizard.py`), `doctor.py`, tool
    toggles (`tools.py`), Gemini helper LLM (`gemini_text.py`), SDK error mapping
    (`api_errors.py`), ffmpeg lookup (`ffmpeg_path.py`), ready-input import (`importers.py`).
  - `niche_analyzer/`, `script_generator/`, `voiceover/`, `media_picker/`,
    `auto_montage/` — one stage each, each with its own `cli.py`.
  - `interface/` — Telegram bot: `bot.py` (handlers), `jobs.py` (job queue; runs stages as
    `python -m youtubum.cli …` subprocesses), `pipeline.py`, `state.py`, `texts.py`
    (all bot texts; user overrides in `YOUTUBUM_HOME/bot_texts.toml`).
- Modules communicate **only via the video folder** `YOUTUBUM_HOME/projects/<id>/`
  (`project.json`, `script/`, `audio/`, `media/`, `render/`). Stages
  `niche → plan → script → voice → media → montage`. Manifest paths are relative.
- External calls: Claude (`anthropic`), Gemini (`google-genai`), stocks and YouTube via
  `httpx2`, FFmpeg/ffprobe via subprocess.

## Commands

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e '.[dev]'
pytest -q                                   # needs ffmpeg on PATH; e2e tests skip without it
ruff check . && ruff format --check .       # CI fails on either
youtubum setup | doctor [--online] | bot | tools | texts
youtubum project|prompts|niche|script|voice|media|montage --help
```

## Tests and CI

- `tests/test_e2e.py` runs the whole pipeline through the real CLI and real SDKs against a
  local fake server (`tests/fake_apis.py`), pointed via `ANTHROPIC_BASE_URL` /
  `GOOGLE_GEMINI_BASE_URL`; stock source classes are monkeypatched. No keys or network.
- `.github/workflows/ci.yml`: ruff + pytest on Ubuntu, pytest on Windows and macOS.
- `.github/workflows/install.yml`: real installs on all three OSes (runs when installers,
  `scripts/**`, `pyproject.toml` or `src/youtubum/core/**` change). It is the only check of
  the Windows installer: watch it on any installer change.
- Add tests with every change; the suite is fast (~1 min).

## Windows scripts (PowerShell 5.1)

- `*.ps1` must be **UTF-8 with BOM** and CRLF (PS 5.1 misreads Cyrillic without the BOM).
  `.bat` files are **ASCII only** and CRLF; they just call the `.ps1`. `.gitattributes`
  enforces line endings; `*.sh`/`*.command` are LF.
- Must run on Windows PowerShell 5.1 and PowerShell 7: no `??`, `?.`, ternaries or
  `-Parallel`; enable TLS 1.2 before downloads (see `download.ps1`).
- Call the CLI **directly** (`& $VenvPy @YT setup …`), never through a wrapper function or
  a pipe: in 5.1 that swallows interactive prompts (`Read-Host`/`getpass`), so the user
  sees nothing.
- Set `PYTHONUTF8=1` for Python child processes (done in `common.ps1`).
- Downloads go through `download.ps1` (mirrors, speed rule, sha256/signature checks);
  GitHub is slow for the main user, so never make GitHub the only source.

## Conventions

- Python 3.12+, ruff (line length 100, rules E F I UP B).
- New settings: add to `core/config.py` with a `YOUTUBUM_` alias, document in
  `.env.example` and README; check them in `doctor` if the user can get them wrong.
- New bot text: add it to `interface/texts.py`, never inline in handlers.
- Keep stages runnable standalone from the CLI; the bot only orchestrates.
- Cached/derived work (TTS parts, search cache, render segments) must be reusable on
  re-run; user-provided files must never be overwritten by regeneration.
- Branch per change, PR with a Russian description (what changed, how it was checked,
  what is untested live), merge after CI is green.

## Not verified live

Real Claude / Gemini / stock / YouTube / Telegram calls, Premiere/Resolve import of the
generated timelines, and the Windows installer on a real PS 5.1 machine. Details in
[docs/decisions.md](docs/decisions.md#not-yet-verified-live).
