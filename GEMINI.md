# AI Cloud Video Engine — Agent Context & Token Guardrails

Follow these strict project rules in every session:

## 1. Zero Heavy-File Scanning
- **NEVER** read files inside `storyboards/`, `.workspace/`, `output/`, `assets/`, or `fonts/` unless the user explicitly asks for a specific file by name.
- **NEVER** inspect binary media (`*.mp4`, `*.wav`, `*.mp3`, `*.png`, `*.jpg`, `*.ttf`) directly into context.
- For code files (`engine/*.py`, `scripts/*.py`, `tests/*.py`), always search first (`grep -n` / `rg -n`) and read **only the targeted line range** needed for the edit (never dump whole large modules unnecessarily).

## 2. Cloud-Only Research, Scripting & Rendering
- **NEVER** perform topic web research, fact-checking, or full storyboard JSON authoring inside chat turns.
- All topic discovery, fact gathering, creative direction, voiceover synthesis, subtitle verification, and rendering are executed by the cloud pipeline (`engine.pipeline`, `engine.research`, `engine.llm_client`, `engine.editor_director`) via GitHub Actions or `scripts/telegram_bot.py`.

## 3. Secrets & Push Protection
- **NEVER** hardcode API keys, tokens, or chat secrets in any tracked `.py`, `.yml`, `.json`, or `.md` file.
- Always load credentials via `os.getenv(...)` / `.env` (which must remain in `.gitignore`).
- Supported LLM rotation env vars: `OPENAI_API_KEYS`, `APINEX_API_KEYS`, `GITHUB_TOKEN`, `GROQ_API_KEYS`, `CEREBRAS_API_KEYS`, `GEMINI_API_KEYS`.
- Telegram remote control env vars: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_IDS`.
- Hybrid voice env vars: `VOICESTUDIO_API_URL` (fallback to `edge-tts`).

## 4. Verification Before Push
- Before committing any code edits, verify compilation (`python3 -W error -m compileall engine scripts tests`) and run the unit test suite (`PYTHONPATH=. python3 -m unittest discover -s tests -p "test_*.py"`).
