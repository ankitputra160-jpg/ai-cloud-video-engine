#!/usr/bin/env python3
"""
scripts/telegram_bot.py - Zero-Touch Telegram Remote Control & Delivery Bot
Controls GitHub Actions documentary & Shorts workflows directly from @aivideoenginebot.

Security:
  - Loads TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_IDS, and GH_PAT/GITHUB_TOKEN strictly via env/.env
  - Ignores all messages outside authorized TELEGRAM_CHAT_IDS

Modes:
  - `--once`    : Poll pending Telegram updates once, trigger GitHub Actions, ack offset (for Cron)
  - `--daemon`  : 24x7 instant long-polling bot (for Termux / VPS)
  - `--deliver` : Send render completion/failure notice + direct <50MB MP4 upload to Telegram
"""
import argparse
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

# Ensure project root is importable when invoked as `python3 scripts/telegram_bot.py`
ROOT_DIR = str(Path(__file__).resolve().parent.parent)
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from engine.config import (
    SUPPORTED_STYLES,
    SUPPORTED_SUBTITLE_STYLES,
    SUPPORTED_VOICE_ENGINES,
    load_dotenv_file,
)
from engine.llm_client import UnifiedLLMClient

_CHAT_MEMORY: Dict[str, List[str]] = {}

_INTENT_SYSTEM_PROMPT = (
    "You are the intelligent AI Video Assistant for @aivideoenginebot (Hindi/Hinglish/English).\n"
    "Analyze the user's message and classify intent strictly as JSON:\n"
    '{\n'
    '  "intent": "make_video | make_short | auto_trending | status | queue | cancel | chat",\n'
    '  "topic": "<clean concise video topic or empty>",\n'
    '  "language": "hi | en",\n'
    '  "duration": 90,\n'
    '  "style": "Documentary | 2D Animation | Vox Explainer | Historical | Scientific | Biographical",\n'
    '  "subtitle_style": "auto | karaoke_word_highlight | cinematic_clean_box | bold_impact_pop | yellow_documentary_classic | minimal_lower_third",\n'
    '  "voice_engine": "auto | voicestudio | omnivoice | fish | sarvam | edge",\n'
    '  "run_id": "",\n'
    '  "reply": "<helpful friendly Hindi/Hinglish answer when intent is chat, or short confirmation>"\n'
    '}\n'
    "Rules:\n"
    "- Default language='hi' unless user asks for English.\n"
    "- Use make_short (default duration 45) if user mentions shorts, reels, 9:16, vertical, or <60s.\n"
    "- Use make_video (default duration 90) for documentary/long videos.\n"
    "- Use auto_trending when user says auto/trending/khud topic dhundo.\n"
    "- Use chat when user is only asking questions, brainstorming hooks, or greeting (do NOT invent a video job).\n"
    "Return strict JSON only."
)

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] [telegram] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("telegram_bot")

DEFAULT_REPO = os.environ.get("GITHUB_REPOSITORY", "ankitputra160-jpg/ai-cloud-video-engine")
DEFAULT_WORKFLOW = "generate_documentary.yml"
TELEGRAM_MAX_VIDEO_BYTES = 49_500_000  # 50 MB Bot API upload cap


def get_authorized_chat_ids(raw: Optional[str] = None) -> Set[str]:
    """Return authorized numeric chat IDs from TELEGRAM_CHAT_IDS."""
    val = raw if raw is not None else os.environ.get("TELEGRAM_CHAT_IDS", "")
    return {tok.strip() for tok in re.split(r"[,;\s]+", val or "") if tok.strip()}


def telegram_api_request(
    bot_token: str,
    method: str,
    payload: Optional[Dict[str, Any]] = None,
    timeout: int = 35,
) -> Optional[Dict[str, Any]]:
    """Call Telegram Bot API JSON method safely."""
    if not bot_token:
        return None
    url = f"https://api.telegram.org/bot{bot_token}/{method}"
    data = json.dumps(payload or {}).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            parsed = json.loads(resp.read().decode("utf-8"))
            return parsed if parsed.get("ok") else None
    except Exception as e:
        logger.warning(f"Telegram API '{method}' failed: {e}")
        return None


def send_telegram_text(bot_token: str, chat_id: str, text: str) -> bool:
    res = telegram_api_request(
        bot_token,
        "sendMessage",
        {
            "chat_id": chat_id,
            "text": text[:4000],
            "disable_web_page_preview": True,
        },
        timeout=20,
    )
    return bool(res)


def send_telegram_video(
    bot_token: str,
    chat_id: str,
    video_path: str,
    caption: str = "",
) -> bool:
    """Upload MP4 video (<50 MB) directly to Telegram via multipart/form-data."""
    if not bot_token or not video_path or not os.path.exists(video_path):
        return False
    size = os.path.getsize(video_path)
    if size <= 0 or size > TELEGRAM_MAX_VIDEO_BYTES:
        return False

    boundary = "----TGVideoBoundary8c41a2"
    filename = os.path.basename(video_path)
    fields = [
        ("chat_id", str(chat_id)),
        ("supports_streaming", "true"),
        ("caption", caption[:1020]),
    ]
    body = bytearray()
    for fname, val in fields:
        body.extend(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{fname}"\r\n\r\n{val}\r\n'.encode("utf-8")
        )
    body.extend(
        f'--{boundary}\r\nContent-Disposition: form-data; name="video"; filename="{filename}"\r\n'
        f"Content-Type: video/mp4\r\n\r\n".encode("utf-8")
    )
    with open(video_path, "rb") as vf:
        body.extend(vf.read())
    body.extend(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    req = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/sendVideo",
        data=bytes(body),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            parsed = json.loads(resp.read().decode("utf-8"))
            return bool(parsed.get("ok"))
    except Exception as e:
        logger.warning(f"Telegram sendVideo failed for {chat_id}: {e}")
        return False


def github_api_request(
    gh_token: str,
    path: str,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    timeout: int = 25,
) -> Tuple[int, Optional[Dict[str, Any]]]:
    """Call GitHub REST API safely using GH_PAT or GITHUB_TOKEN."""
    if not gh_token:
        return 0, None
    url = f"https://api.github.com{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": f"Bearer {gh_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ai-cloud-video-engine-bot",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace").strip()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")[:300]
        logger.warning(f"GitHub API {method} {path} -> HTTP {e.code}: {err_body}")
        return e.code, None
    except Exception as e:
        logger.warning(f"GitHub API {method} {path} failed: {e}")
        return 0, None


def _parse_topic_and_flags(raw_arg: str) -> Tuple[str, str, str]:
    """Extract optional `--en` / `--hi` and `--duration N` from Telegram command text."""
    lang = "hi"
    dur = ""
    txt = raw_arg.strip()
    if "--en" in txt:
        lang = "en"
        txt = txt.replace("--en", "").strip()
    elif "--hi" in txt:
        lang = "hi"
        txt = txt.replace("--hi", "").strip()
    m_dur = re.search(r"--duration\s+(\d+)", txt)
    if m_dur:
        dur = m_dur.group(1)
        txt = re.sub(r"--duration\s+\d+", "", txt).strip()
    return txt, lang, dur


def trigger_github_workflow(
    repo: str,
    gh_token: str,
    inputs: Dict[str, str],
    ref: str = "main",
) -> Tuple[bool, str]:
    """Dispatch `generate_documentary.yml` via GitHub Actions workflow_dispatch API."""
    status, _ = github_api_request(
        gh_token,
        f"/repos/{repo}/actions/workflows/{DEFAULT_WORKFLOW}/dispatches",
        method="POST",
        payload={"ref": ref, "inputs": inputs},
    )
    if status in (200, 201, 204):
        return True, f"https://github.com/{repo}/actions/workflows/{DEFAULT_WORKFLOW}"
    return False, f"GitHub dispatch HTTP {status}"


def list_workflow_runs(repo: str, gh_token: str, per_page: int = 8) -> List[Dict[str, Any]]:
    status, data = github_api_request(
        gh_token,
        f"/repos/{repo}/actions/workflows/{DEFAULT_WORKFLOW}/runs?per_page={per_page}",
    )
    if status == 200 and isinstance(data, dict):
        return list(data.get("workflow_runs") or [])
    return []


def cancel_workflow_runs(repo: str, gh_token: str, target_run_id: Optional[str] = None) -> List[int]:
    """Cancel requested run ID or all queued/in-progress documentary runs."""
    cancelled: List[int] = []
    if target_run_id and target_run_id.isdigit():
        st, _ = github_api_request(gh_token, f"/repos/{repo}/actions/runs/{target_run_id}/cancel", method="POST")
        if st in (202, 200):
            cancelled.append(int(target_run_id))
        return cancelled

    for run in list_workflow_runs(repo, gh_token, per_page=10):
        if run.get("status") in ("queued", "in_progress", "waiting"):
            rid = int(run["id"])
            st, _ = github_api_request(gh_token, f"/repos/{repo}/actions/runs/{rid}/cancel", method="POST")
            if st in (202, 200):
                cancelled.append(rid)
    return cancelled


def _handle_natural_language(
    text: str,
    chat_id: str,
    bot_token: str,
    gh_token: str,
    repo: str,
    llm_client: Optional[UnifiedLLMClient] = None,
) -> Optional[str]:
    """Understand free-form Hindi/Hinglish/English chat via Groq -> OpenAI -> ApiNex -> GitHub Models."""
    llm = llm_client or UnifiedLLMClient(llm_mode="groq")
    if not llm.is_llm_available():
        reply = "🤖 सीधा कमांड भेजें: /make <topic>, /short <topic>, /auto, या /help"
        send_telegram_text(bot_token, chat_id, reply)
        return reply

    history = _CHAT_MEMORY.get(chat_id, [])[-4:]
    ctx_block = ("\nRecent chat:\n" + "\n".join(history)) if history else ""
    parsed = llm.generate_json(
        prompt=f"User message: {text}{ctx_block}",
        system_prompt=_INTENT_SYSTEM_PROMPT,
        temperature=0.3,
        max_tokens=450,
        task_tier="fast",
    )

    history.append(f"User: {text[:160]}")
    if not isinstance(parsed, dict) or not parsed.get("intent"):
        reply = "🤔 बात पूरी तरह समझ नहीं आई—थोड़ा साफ लिखें या `/make <topic>` भेजें।"
        send_telegram_text(bot_token, chat_id, reply)
        _CHAT_MEMORY[chat_id] = history[-4:]
        return reply

    intent = str(parsed.get("intent", "chat")).strip().lower()
    lang = "en" if str(parsed.get("language", "hi")).strip().lower() == "en" else "hi"
    try:
        dur_int = max(10, min(1500, int(parsed.get("duration") or (45 if intent == "make_short" else 90))))
    except Exception:
        dur_int = 45 if intent == "make_short" else 90

    style = str(parsed.get("style", "Documentary")).strip()
    if style not in SUPPORTED_STYLES:
        style = "Vox Explainer" if intent == "make_short" else "Documentary"

    sub_style = str(parsed.get("subtitle_style", "auto")).strip()
    if sub_style not in SUPPORTED_SUBTITLE_STYLES:
        sub_style = "karaoke_word_highlight" if intent == "make_short" else "auto"

    voice_eng = str(parsed.get("voice_engine", "auto")).strip().lower()
    if voice_eng not in SUPPORTED_VOICE_ENGINES:
        voice_eng = "auto"

    topic = str(parsed.get("topic", "")).strip()

    if intent == "status":
        return handle_command("/status", chat_id, bot_token, gh_token, repo, {chat_id}, llm_client=llm)
    if intent == "queue":
        return handle_command("/queue", chat_id, bot_token, gh_token, repo, {chat_id}, llm_client=llm)
    if intent == "cancel":
        rid = str(parsed.get("run_id", "")).strip()
        return handle_command(f"/cancel {rid}".strip(), chat_id, bot_token, gh_token, repo, {chat_id}, llm_client=llm)
    if intent == "auto_trending":
        inputs = {
            "topic": "auto",
            "language": lang,
            "duration": str(dur_int),
            "resolution": "shorts" if dur_int <= 60 else "1080p",
            "style": style,
            "subtitle_style": sub_style,
            "voice_engine": voice_eng,
            "llm_mode": "auto",
        }
        ok, info = trigger_github_workflow(repo, gh_token, inputs)
        reply = (
            f"🔥 AI Brain: Trending Auto-Video शुरू!\nDuration: {dur_int}s | Res: {inputs['resolution']} | Sub: {sub_style}\n🔗 {info}"
            if ok
            else f"❌ Auto trigger failed: {info}"
        )
        send_telegram_text(bot_token, chat_id, reply)
        history.append(f"Bot: {reply[:140]}")
        _CHAT_MEMORY[chat_id] = history[-4:]
        return reply

    if intent in ("make_video", "make_short") and topic:
        is_short = intent == "make_short"
        inputs = {
            "topic": topic[:140],
            "language": lang,
            "duration": str(dur_int),
            "resolution": "shorts" if is_short else "1080p",
            "style": style,
            "subtitle_style": sub_style,
            "voice_engine": voice_eng,
            "llm_mode": "auto",
        }
        ok, info = trigger_github_workflow(repo, gh_token, inputs)
        badge = "📱 9:16 Shorts" if is_short else "🎬 1080p Video"
        reply = (
            f"🧠 AI ने आपका निर्देश समझा — {badge} शुरू!\n"
            f"📌 Topic: {inputs['topic']}\n"
            f"⏱️ {dur_int}s | 🌐 {lang} | 🎨 {style} | 📝 {sub_style}\n🔗 {info}"
            if ok
            else f"❌ Workflow dispatch failed: {info}"
        )
        send_telegram_text(bot_token, chat_id, reply)
        history.append(f"Bot: {reply[:140]}")
        _CHAT_MEMORY[chat_id] = history[-4:]
        return reply

    reply = str(parsed.get("reply") or "जी बताएं, किस टॉपिक पर वीडियो बनाना है?").strip()
    send_telegram_text(bot_token, chat_id, reply)
    history.append(f"Bot: {reply[:140]}")
    _CHAT_MEMORY[chat_id] = history[-4:]
    return reply


def handle_command(
    text: str,
    chat_id: str,
    bot_token: str,
    gh_token: str,
    repo: str,
    allowed_chats: Set[str],
    llm_client: Optional[UnifiedLLMClient] = None,
) -> Optional[str]:
    """Authorize chat ID and execute /commands or Natural-Language Smart AI intents."""
    if str(chat_id) not in allowed_chats:
        logger.warning(f"Blocked unauthorized Telegram chat_id: {chat_id}")
        return None

    clean = (text or "").strip()
    if not clean:
        return None
    if not clean.startswith("/"):
        logger.info(f"Processing smart NL chat from {chat_id}: {clean[:50]}")
        return _handle_natural_language(clean, str(chat_id), bot_token, gh_token, repo, llm_client=llm_client)

    parts = clean.split(maxsplit=1)
    cmd = parts[0].split("@")[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    logger.info(f"Handled {cmd} from {chat_id}")

    if cmd in ("/start", "/help"):
        reply = (
            "🤖 AI Cloud Video Engine — Zero-Touch Remote\n\n"
            "• /make <topic> — 1080p Long Video बनाएं\n"
            "• /short <topic> — 9:16 Vertical Shorts/Reels बनाएं\n"
            "• /auto — खुद Trending Topic ढूंढकर Video बनाएं\n"
            "• /status — Workflow व API Keys की स्थिति देखें\n"
            "• /queue — Pending/Running Jobs देखें\n"
            "• /cancel [run_id] — Job रोकें\n\n"
            "Options: `--en` / `--hi`, `--duration 120`"
        )
        send_telegram_text(bot_token, chat_id, reply)
        return reply

    if cmd == "/make":
        topic, lang, dur = _parse_topic_and_flags(arg)
        if not topic:
            reply = "⚠️ टॉपिक लिखें, जैसे:\n/make भारत में AI Voice Scam का सच"
            send_telegram_text(bot_token, chat_id, reply)
            return reply
        inputs = {
            "topic": topic,
            "language": lang,
            "duration": dur or "90",
            "resolution": "1080p",
            "style": "Documentary",
            "subtitle_style": "auto",
            "voice_engine": "auto",
            "llm_mode": "auto",
        }
        ok, info = trigger_github_workflow(repo, gh_token, inputs)
        reply = (
            f"🎬 1080p Video Triggered!\nTopic: {topic}\nDuration: {inputs['duration']}s | Lang: {lang}\n🔗 {info}"
            if ok
            else f"❌ Workflow dispatch failed: {info}"
        )
        send_telegram_text(bot_token, chat_id, reply)
        return reply

    if cmd == "/short":
        topic, lang, dur = _parse_topic_and_flags(arg)
        if not topic:
            reply = "⚠️ Shorts टॉपिक लिखें, जैसे:\n/short Top 3 AI Tricks 2026"
            send_telegram_text(bot_token, chat_id, reply)
            return reply
        inputs = {
            "topic": topic,
            "language": lang,
            "duration": dur or "45",
            "resolution": "shorts",
            "style": "Vox Explainer",
            "subtitle_style": "karaoke_word_highlight",
            "voice_engine": "auto",
            "llm_mode": "auto",
        }
        ok, info = trigger_github_workflow(repo, gh_token, inputs)
        reply = (
            f"📱 9:16 Shorts Triggered!\nTopic: {topic}\nDuration: {inputs['duration']}s | Lang: {lang}\n🔗 {info}"
            if ok
            else f"❌ Shorts dispatch failed: {info}"
        )
        send_telegram_text(bot_token, chat_id, reply)
        return reply

    if cmd == "/auto":
        _, lang, dur = _parse_topic_and_flags(arg)
        inputs = {
            "topic": "auto",
            "language": lang,
            "duration": dur or "60",
            "resolution": "shorts" if "short" in arg.lower() else "1080p",
            "style": "Documentary",
            "subtitle_style": "auto",
            "voice_engine": "auto",
            "llm_mode": "auto",
        }
        ok, info = trigger_github_workflow(repo, gh_token, inputs)
        reply = (
            f"🔥 Auto-Trending Video Triggered!\nCloud AI खुद नया Trending Topic खोजकर Video बनाएगा।\n🔗 {info}"
            if ok
            else f"❌ Auto dispatch failed: {info}"
        )
        send_telegram_text(bot_token, chat_id, reply)
        return reply

    if cmd == "/status":
        runs = list_workflow_runs(repo, gh_token, per_page=3)
        latest = runs[0] if runs else None
        run_line = (
            f"Latest Run #{latest['run_number']} ({latest['status']} / {latest.get('conclusion') or 'active'})\n{latest.get('html_url', '')}"
            if latest
            else "कोई हालिया GitHub run नहीं मिला (या GH Token अनुपलब्ध)।"
        )
        llm_stat = UnifiedLLMClient().get_provider_status()
        key_summary = (
            f"OpenAI Keys: {llm_stat['openai']} | ApiNex Keys: {llm_stat['apinex']}\n"
            f"GitHub Models: {llm_stat['github_models']} | Groq: {llm_stat['groq']} | Cerebras: {llm_stat['cerebras']}"
        )
        reply = f"📊 Engine Status\n\n{run_line}\n\n🔑 LLM Pool:\n{key_summary}"
        send_telegram_text(bot_token, chat_id, reply)
        return reply

    if cmd == "/queue":
        runs = list_workflow_runs(repo, gh_token, per_page=10)
        pending = [r for r in runs if r.get("status") in ("queued", "in_progress", "waiting")]
        if not pending:
            reply = "✅ Queue खाली है — अभी कोई pending job नहीं चल रही।"
        else:
            lines = [
                f"• Run #{r['run_number']} (ID: {r['id']}) [{r['status']}] — {r.get('display_title', '')[:60]}"
                for r in pending
            ]
            reply = "⏳ Active / Queued Jobs:\n" + "\n".join(lines)
        send_telegram_text(bot_token, chat_id, reply)
        return reply

    if cmd == "/cancel":
        cancelled = cancel_workflow_runs(repo, gh_token, target_run_id=arg or None)
        reply = (
            f"🛑 Cancelled Runs: {', '.join(str(x) for x in cancelled)}"
            if cancelled
            else "ℹ️ Cancel करने के लिए कोई active run नहीं मिली।"
        )
        send_telegram_text(bot_token, chat_id, reply)
        return reply

    # Route any unrecognized /sentence (e.g., '/अभी कोई वीडियो बन रहा है क्या?') to Smart AI Brain
    logger.info(f"Routing unrecognized slash message from {chat_id} to Smart NL Brain")
    return _handle_natural_language(clean.lstrip("/").strip(), str(chat_id), bot_token, gh_token, repo, llm_client=llm_client)


def poll_once(bot_token: str, gh_token: str, repo: str, allowed_chats: Set[str], timeout_sec: int = 0) -> int:
    """Fetch new Telegram updates once, execute commands, and acknowledge offset cleanly."""
    res = telegram_api_request(
        bot_token,
        "getUpdates",
        {"timeout": timeout_sec, "allowed_updates": ["message"]},
        timeout=max(15, timeout_sec + 10),
    )
    if not res:
        return 0
    updates = res.get("result") or []
    if not updates:
        return 0

    max_uid = 0
    handled = 0
    for upd in updates:
        uid = int(upd.get("update_id", 0))
        if uid > max_uid:
            max_uid = uid
        msg = upd.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        text = str(msg.get("text") or "")
        if text and handle_command(text, chat_id, bot_token, gh_token, repo, allowed_chats):
            handled += 1

    # Acknowledge processed update_ids immediately so cron runs never replay stale commands
    if max_uid > 0:
        telegram_api_request(bot_token, "getUpdates", {"offset": max_uid + 1, "timeout": 0}, timeout=15)
    return handled


def deliver_render_result(
    bot_token: str,
    allowed_chats: Set[str],
    topic: str,
    video_path: str,
    release_url: str,
    status: str = "success",
    run_url: str = "",
) -> None:
    """Deliver finished <50MB MP4 directly to Telegram or send GitHub Release download notice."""
    if not bot_token or not allowed_chats:
        logger.info("Telegram delivery skipped cleanly (token or chat IDs not configured).")
        return

    if status != "success" or not video_path or not os.path.exists(video_path):
        msg = (
            f"❌ Video Pipeline Failed\nTopic: {topic}\nLogs: {run_url or release_url}"
        )
        for cid in sorted(allowed_chats):
            send_telegram_text(bot_token, cid, msg)
        return

    size_bytes = os.path.getsize(video_path)
    size_mb = size_bytes / (1024 * 1024)
    caption = (
        f"🎉 Video Ready!\n"
        f"📌 Topic: {topic}\n"
        f"📦 Size: {size_mb:.1f} MB\n"
        f"🔗 Download: {release_url}"
    )

    for cid in sorted(allowed_chats):
        uploaded = False
        if size_bytes <= TELEGRAM_MAX_VIDEO_BYTES:
            uploaded = send_telegram_video(bot_token, cid, video_path, caption=caption)
        if not uploaded:
            send_telegram_text(bot_token, cid, caption)


def main() -> None:
    load_dotenv_file()
    parser = argparse.ArgumentParser(description="Telegram Remote Control & Delivery for AI Video Engine")
    parser.add_argument("--once", action="store_true", help="Poll updates once, process commands, and exit")
    parser.add_argument("--daemon", action="store_true", help="Run 24x7 live long-polling bot loop")
    parser.add_argument("--deliver", action="store_true", help="Deliver finished MP4 or release link to Telegram")
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub owner/repo")
    parser.add_argument("--topic", default="", help="Topic name for --deliver")
    parser.add_argument("--video-path", default="output/documentary.mp4", help="Video file path for --deliver")
    parser.add_argument("--release-url", default="", help="GitHub Release URL for --deliver")
    parser.add_argument("--run-url", default="", help="GitHub Actions Run URL for --deliver")
    parser.add_argument("--status", default="success", help="Job outcome status for --deliver")
    args = parser.parse_args()

    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    allowed_chats = get_authorized_chat_ids()
    gh_token = os.environ.get("GH_PAT", "").strip() or os.environ.get("GITHUB_TOKEN", "").strip()

    if args.deliver:
        deliver_render_result(
            bot_token=bot_token,
            allowed_chats=allowed_chats,
            topic=args.topic,
            video_path=args.video_path,
            release_url=args.release_url,
            status=args.status,
            run_url=args.run_url,
        )
        return

    if not bot_token or not allowed_chats:
        logger.error("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_IDS.")
        sys.exit(1)

    if args.once:
        count = poll_once(bot_token, gh_token, args.repo, allowed_chats, timeout_sec=0)
        logger.info(f"Telegram poll complete: {count} command(s) processed.")
        return

    if args.daemon:
        logger.info("🤖 Telegram Zero-Touch Bot running in 24x7 daemon mode...")
        while True:
            try:
                poll_once(bot_token, gh_token, args.repo, allowed_chats, timeout_sec=25)
            except KeyboardInterrupt:
                logger.info("Bot stopped.")
                break
            except Exception as e:
                logger.warning(f"Polling loop error: {e}")
                time.sleep(5)
        return

    parser.print_help()


if __name__ == "__main__":
    main()
