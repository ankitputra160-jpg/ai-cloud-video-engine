"""
engine/assets/html_motion.py - Dynamic Python + HTML/CSS/SVG-to-Video Generator
Creates bespoke, non-repetitive bilingual (Hindi + English) animated motion graphics:
  - AI-First: asks the LLM to author a topic & mood-matched single-file HTML/CSS/SVG animation
  - Rich 15-template matra-safe backup library (zero repetition across chapters/cards/explainers)
  - Strict deterministic frame-stepping via `window.renderAt(progress)` (`0.0 -> 1.0`)
  - Local static `@font-face` TTF injection + `letter-spacing: 0 !important` Devanagari matra safety
  - Supports both 16:9 (1920x1080) and 9:16 (1080x1920 Shorts) cleanly with safe fallbacks
"""
import html as _html
import json
import logging
import os
import re
import subprocess
import tempfile
from typing import Any, List, Optional, Tuple

from engine.llm_client import UnifiedLLMClient
from engine.text.devanagari import (
    get_fonts_dir,
    normalize_devanagari,
    resolve_devanagari_font,
    split_graphemes,
)

logger = logging.getLogger("assets.html_motion")

CHAPTER_TEMPLATES: Tuple[str, ...] = (
    "chapter_typewriter_dark",
    "chapter_kinetic_slam",
    "chapter_editorial_stamp",
    "chapter_split_accent",
)

NEWS_SOCIAL_DOC_TEMPLATES: Tuple[str, ...] = (
    "news_torn_paper_cutout",
    "news_breaking_ticker",
    "social_x_tweet_card",
    "social_instagram_post_card",
    "official_gazette_doc",
    "chat_message_thread",
)

EXPLAINER_TEMPLATES: Tuple[str, ...] = (
    "hook_kinetic_title",
    "process_flowchart",
    "data_bar_chart",
    "split_comparison",
    "vertical_timeline",
)

BUILTIN_TEMPLATES: Tuple[str, ...] = (
    CHAPTER_TEMPLATES + NEWS_SOCIAL_DOC_TEMPLATES + EXPLAINER_TEMPLATES
)

_FORBIDDEN_EXTERNAL_RE = re.compile(
    r"""(<script[^>]+src\s*=\s*["']https?://"""
    r"""|<link[^>]+href\s*=\s*["']https?://"""
    r"""|<iframe\b"""
    r"""|@import\s+url\(\s*["']?https?://"""
    r"""|\bfetch\s*\("""
    r"""|\bnew\s+XMLHttpRequest\b)""",
    flags=re.IGNORECASE,
)

_RENDER_AT_CONTRACT_RE = re.compile(
    r"<script\b[^>]*>[\s\S]*?(?:window\.renderAt\s*=|function\s+renderAt\s*\()",
    flags=re.IGNORECASE,
)


def _font_file_uri(filename: str) -> str:
    fonts_dir = get_fonts_dir()
    p = os.path.join(fonts_dir, filename)
    if os.path.exists(p):
        return f"file://{os.path.abspath(p)}"
    resolved = resolve_devanagari_font()
    return f"file://{os.path.abspath(resolved)}" if resolved else ""


def _build_local_font_css(width: int, height: int) -> str:
    baloo_uri = _font_file_uri("Baloo2-Bold.ttf")
    khand_uri = _font_file_uri("Khand-Bold.ttf")
    noto_bold_uri = _font_file_uri("NotoSansDevanagari-Bold.ttf")
    noto_reg_uri = _font_file_uri("NotoSansDevanagari-Regular.ttf")
    return (
        f"@font-face {{ font-family: 'BalooDual'; src: url('{baloo_uri}'); font-weight: 700; }}\n"
        f"@font-face {{ font-family: 'KhandDual'; src: url('{khand_uri}'); font-weight: 700; }}\n"
        f"@font-face {{ font-family: 'NotoDeva'; src: url('{noto_reg_uri}'); font-weight: 400; }}\n"
        f"@font-face {{ font-family: 'NotoDeva'; src: url('{noto_bold_uri}'); font-weight: 700; }}\n"
        f"html, body {{ margin: 0; padding: 0; width: {width}px; height: {height}px; overflow: hidden; "
        f"font-family: 'NotoDeva', 'BalooDual', 'KhandDual', 'Noto Sans Devanagari', sans-serif; }}\n"
        "html, body, body * { box-sizing: border-box; letter-spacing: 0 !important; "
        'font-feature-settings: "kern" 1, "liga" 1, "clig" 1; text-rendering: optimizeLegibility; }\n'
    )


def _is_frame_blank_or_solid(frame_path: str) -> bool:
    """Detect empty files or single-color/blank rendered frames safely."""
    if not frame_path or not os.path.exists(frame_path):
        return True
    if os.path.getsize(frame_path) < 2500:
        return True
    try:
        from PIL import Image, ImageStat

        with Image.open(frame_path) as im:
            stat = ImageStat.Stat(im.convert("RGB"))
            return max(stat.stddev) < 2.0
    except ImportError:
        return False
    except Exception:
        return False


def _infer_mood_palette_hint(topic: str, mood: str) -> str:
    blob = f"{topic} {mood}".lower()
    if any(k in blob for k in ("constitution", "delimitation", "parliament", "court", "supreme", "election", "law", "bill", "संविधान", "परिसीमन", "संसद", "अदालत")):
        return "constitutional & parliamentary archival palette (deep slate navy, crimson accent, warm ivory paper, brass emblem lines)"
    if any(k in blob for k in ("upi", "ai", "tech", "cyber", "scam", "chip", "internet", "hack", "digital", "नेटवर्क", "तकनीक")):
        return "high-tech neon circuit palette (obsidian dark backdrop, glowing cyan #38bdf8 traces, amber warning nodes)"
    if any(k in blob for k in ("history", "ancient", "empire", "war", "colonial", "mughal", "इतिहास", "प्राचीन")):
        return "archival historical dossier palette (charcoal sepia, aged parchment cards, red wax stamp, warm vignette)"
    return "modern Vox/investigative dark studio palette (midnight navy #070b14, crisp amber #f59e0b & sky #38bdf8 accents)"


class HtmlMotionGenerator:
    """Dynamic Python + HTML/CSS/SVG-to-Video Generator using Playwright frame-stepping."""

    def __init__(
        self,
        width: int = 1920,
        height: int = 1080,
        fps: int = 25,
        llm_client: Optional[UnifiedLLMClient] = None,
    ):
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self.llm_client = llm_client

    @staticmethod
    def _has_playwright() -> bool:
        try:
            import playwright.sync_api  # noqa: F401
            return True
        except ImportError:
            return False

    @staticmethod
    def pick_template_for_beat(
        topic: str = "",
        narration: str = "",
        callout_text: str = "",
        beat_index: int = 0,
        card_type: str = "",
        source: str = "",
    ) -> str:
        """Select a fitting non-repeating animated HTML/CSS/SVG template across the 15-template library."""
        ct = (card_type or "").strip().lower()
        blob = f"{topic} {narration} {callout_text} {source}".lower()

        if ct == "chapter_card":
            return CHAPTER_TEMPLATES[beat_index % len(CHAPTER_TEMPLATES)]
        if ct == "tweet_card" or "twitter" in blob or "tweet" in blob or " x " in blob:
            return "social_x_tweet_card"
        if "instagram" in blob or "reel" in blob or "insta" in blob:
            return "social_instagram_post_card"
        if "whatsapp" in blob or "chat" in blob or "sms" in blob or "message" in blob or ct == "phone_call_card":
            return "chat_message_thread"
        if ct == "news_card" or any(tok in blob for tok in ("gazette", "supreme court", "ministry", "notification", "act ", "bill", "अनुच्छेद", "अधिनियम", "गजट")):
            if any(tok in blob for tok in ("gazette", "court", "act", "notification", "order", "गजट", "अदालत")):
                return "official_gazette_doc"
            news_pool = ("news_torn_paper_cutout", "news_breaking_ticker")
            return news_pool[beat_index % len(news_pool)]
        if beat_index == 0 and not any(tok in blob for tok in ("vs", "तुलना", "फायदे", "नुकसान", "%", "₹")):
            return "hook_kinetic_title"
        if any(tok in blob for tok in ("timeline", "year", "decade", "century", "history", "इतिहास", "वर्ष", "दशक", "कालक्रम", "195", "197", "200", "202")):
            return "vertical_timeline"
        if any(tok in blob for tok in ("vs", "versus", "compare", "comparison", "प्रोज", "कॉन्स", "फायदे", "नुकसान", "अंतर", "पहले", "अब")):
            return "split_comparison"
        if any(tok in blob for tok in ("₹", "%", "crore", "करोड़", "लाख", "million", "billion", "data", "stat", "seat", "सीट", "आंकड़ा")):
            return "data_bar_chart"
        if any(tok in blob for tok in ("step", "process", "how", "flow", "mechanism", "article", "कैसे", "प्रक्रिया", "चरण", "अनुच्छेद", "बिल")):
            return "process_flowchart"
        return EXPLAINER_TEMPLATES[beat_index % len(EXPLAINER_TEMPLATES)]

    def validate_and_sanitize_html(self, raw_html: str) -> Optional[str]:
        """Validate LLM-generated HTML enforces `window.renderAt(progress)`, has no external CDN hooks,
        and inject local Devanagari+Latin @font-face rules with strict matra-safe `letter-spacing: 0`."""
        if not raw_html or not isinstance(raw_html, str):
            return None

        cleaned = raw_html.strip()
        cleaned = re.sub(r"^```(?:html)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned).strip()

        if "<html" not in cleaned.lower() and "<body" not in cleaned.lower():
            return None
        if not _RENDER_AT_CONTRACT_RE.search(cleaned):
            return None
        if _FORBIDDEN_EXTERNAL_RE.search(cleaned):
            logger.debug("Rejected LLM HTML containing external network/script dependencies.")
            return None

        # Strip external img src URLs safely
        cleaned = re.sub(r'src\s*=\s*["\']https?://[^"\']+["\']', 'src=""', cleaned, flags=re.IGNORECASE)

        font_style_block = f"<style id=\"doc-local-fonts\">\n{_build_local_font_css(self.width, self.height)}</style>"
        if "doc-local-fonts" not in cleaned:
            if "</head>" in cleaned.lower():
                cleaned = re.sub(r"</head>", lambda _: f"{font_style_block}\n</head>", cleaned, count=1, flags=re.IGNORECASE)
            elif "<body" in cleaned.lower():
                cleaned = re.sub(r"<body", lambda _: f"<head>{font_style_block}</head><body", cleaned, count=1, flags=re.IGNORECASE)
            else:
                cleaned = font_style_block + "\n" + cleaned
        elif "letter-spacing: 0" not in cleaned:
            cleaned = re.sub(r"</head>", lambda _: f"{font_style_block}\n</head>", cleaned, count=1, flags=re.IGNORECASE)
        return cleaned

    def generate_html(
        self,
        topic: str,
        narration: str,
        callout_text: str = "",
        headline: str = "",
        language: str = "hi",
        duration: float = 6.0,
        template_hint: str = "",
        beat_index: int = 0,
        card_type: str = "",
        mood: str = "",
        source: str = "",
        date_badge: str = "",
        quote_handle: str = "",
        part_number: int = 0,
    ) -> str:
        """AI-First HTML/CSS/SVG motion generator: asks LLM first, then rotates cleanly across 15 matra-safe templates."""
        tpl = template_hint if template_hint in BUILTIN_TEMPLATES else self.pick_template_for_beat(
            topic=topic,
            narration=narration,
            callout_text=callout_text,
            beat_index=beat_index,
            card_type=card_type,
            source=source,
        )

        if self.llm_client and self.llm_client.is_llm_available():
            aspect_label = "9:16 vertical Shorts" if self.height > self.width else "16:9 widescreen"
            palette_hint = _infer_mood_palette_hint(topic, mood)
            role_note = (
                f"Silent Chapter Title Card for Main Part {part_number or beat_index + 1}"
                if card_type == "chapter_card"
                else f"Visual beat ({tpl})"
            )
            prompt = (
                f"Create ONE self-contained HTML5/CSS/SVG animated motion graphic page for a {aspect_label} "
                f"documentary {role_note} ({self.width}x{self.height}, {duration:.1f}s).\n"
                f"Topic: {topic} | Aesthetic Direction: {palette_hint}\n"
                f"Language: {language} (bilingual Hindi Devanagari + English supported)\n"
                f"Headline / Title: {headline or callout_text or topic}\n"
                f"Source / Kicker Badge: {source or date_badge or callout_text or 'DOCUMENTARY'}\n"
                f"Narration context: {narration[:220]}\n"
                f"Reference layout structure: {tpl}\n\n"
                "STRICT TECHNICAL CONTRACT:\n"
                "1. Exact single HTML document starting with <!DOCTYPE html><html>...\n"
                "2. MUST define global synchronous `window.renderAt = function(progress) { ... }` where progress is 0.0 to 1.0 "
                "(NO setTimeout, NO setInterval, NO requestAnimationFrame; update transforms, SVG stroke-dashoffset, opacity synchronously).\n"
                "3. MUST keep CSS `letter-spacing: 0` on all Hindi/Devanagari elements (never split Hindi matras!).\n"
                "4. Use CSS font-family `'NotoDeva', 'BalooDual', 'KhandDual', sans-serif` (local @font-face will be injected automatically).\n"
                "5. ZERO external URLs, ZERO CDN CSS/JS/images, ZERO fetch/XMLHttpRequest.\n"
                "6. High-contrast bespoke SVG motifs matching the exact subject matter (avoid generic shapes)."
            )
            try:
                raw = self.llm_client.generate_text(
                    prompt=prompt,
                    system_prompt="You are an award-winning Motion Graphics Engineer writing clean deterministic HTML/CSS/SVG driven by window.renderAt(progress). Return HTML code only.",
                    temperature=0.45,
                    max_tokens=2800,
                    json_mode=False,
                    task_tier="fast",
                )
                validated = self.validate_and_sanitize_html(raw or "")
                if validated:
                    return validated
            except Exception as e:
                logger.debug(f"LLM HTML motion generation skipped ({e}); using built-in template {tpl}.")

        return self.render_builtin_template_html(
            template_name=tpl,
            topic=topic,
            narration=narration,
            callout_text=callout_text,
            headline=headline,
            language=language,
            source=source,
            date_badge=date_badge,
            quote_handle=quote_handle,
            part_number=part_number,
        )

    def render_builtin_template_html(
        self,
        template_name: str,
        topic: str,
        narration: str,
        callout_text: str = "",
        headline: str = "",
        language: str = "hi",
        source: str = "",
        date_badge: str = "",
        quote_handle: str = "",
        part_number: int = 0,
    ) -> str:
        """Render any of 15 distinct matra-safe HTML/CSS/SVG animations implementing `window.renderAt(p)`."""
        tpl = template_name if template_name in BUILTIN_TEMPLATES else "hook_kinetic_title"
        is_portrait = self.height > self.width
        clean_topic = normalize_devanagari(topic or "Documentary Brief")[:64]
        clean_head = normalize_devanagari(headline or callout_text or clean_topic)[:120]
        clean_call = normalize_devanagari(callout_text or source or "KEY INSIGHT")[:48]
        clean_narr = normalize_devanagari(narration or clean_head)[:180]
        clean_src = normalize_devanagari(source or "Public Archive")[:48]
        clean_date = normalize_devanagari(date_badge or (f"PART {part_number}" if part_number else "2026"))[:36]
        clean_handle = normalize_devanagari(quote_handle or f"@{re.sub(r'[^a-z0-9]', '', clean_src.lower())[:14] or 'verified'}")[:36]

        esc_topic = _html.escape(clean_topic)
        esc_head = _html.escape(clean_head)
        esc_call = _html.escape(clean_call)
        esc_narr = _html.escape(clean_narr)
        esc_src = _html.escape(clean_src)
        esc_date = _html.escape(clean_date)
        esc_handle = _html.escape(clean_handle)
        sub_kicker = f"{esc_date} • {esc_call}" if callout_text else esc_date
        font_css = _build_local_font_css(self.width, self.height)

        nums = re.findall(r"(?:₹\s*)?[\d,]+(?:\.\d+)?%?", clean_narr + " " + clean_head)
        stat_label = _html.escape(nums[0]) if nums else _html.escape(clean_call)

        # ---------------- 1-4: CHAPTER TEMPLATES ----------------
        if tpl == "chapter_typewriter_dark":
            clusters_json = json.dumps(split_graphemes(clean_head) or [clean_head], ensure_ascii=False)
            h_sz = "64px" if is_portrait else "76px"
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style id="doc-local-fonts">{font_css}</style>
<style>
  body {{ background: radial-gradient(circle at 50% 42%, #131c31 0%, #050811 100%); color: #f8fafc;
    display: flex; align-items: center; justify-content: center; padding: 64px; }}
  .wrap {{ width: 86%; text-align: center; padding: 54px 42px; }}
  .kicker {{ display: inline-block; padding: 10px 26px; border-radius: 999px; background: rgba(245,158,11,0.16);
    border: 2px solid #f59e0b; color: #fbbf24; font-size: 26px; font-weight: 700; margin-bottom: 26px; }}
  .rule {{ height: 5px; width: 0px; background: linear-gradient(90deg, #f59e0b, #38bdf8); margin: 0 auto 36px auto; border-radius: 99px; }}
  .title {{ font-size: {h_sz}; font-weight: 700; line-height: 1.35; color: #f8fafc; min-height: 110px; }}
  .cur {{ display: inline-block; width: 10px; height: 64px; background: #f59e0b; margin-left: 8px; vertical-align: middle; }}
</style></head>
<body><div class="wrap">
  <div class="kicker">{sub_kicker}</div>
  <div class="rule" id="rl"></div>
  <div class="title"><span id="tw">{esc_head}</span><span class="cur" id="cur"></span></div>
</div>
<script>
const clusters = {clusters_json};
window.renderAt = function(p) {{
  const c = Math.max(0, Math.min(1, p));
  const rl = document.getElementById('rl');
  const tw = document.getElementById('tw');
  const cur = document.getElementById('cur');
  if (rl) rl.style.width = (180 * Math.min(1, c / 0.25)).toFixed(0) + 'px';
  const ratio = Math.min(1, c / 0.65);
  const take = Math.max(1, Math.round(clusters.length * ratio));
  if (tw) tw.textContent = clusters.slice(0, take).join('');
  if (cur) cur.style.opacity = ratio >= 0.99 ? '0' : (Math.floor(c * 24) % 2 === 0 ? '1' : '0.15');
}};
window.renderAt(0.6);
</script></body></html>"""

        if tpl == "chapter_kinetic_slam":
            h_sz = "66px" if is_portrait else "82px"
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style id="doc-local-fonts">{font_css}</style>
<style>
  body {{ background: radial-gradient(circle at 50% 50%, #3b0764 0%, #090d16 70%); color: #f8fafc;
    display: flex; align-items: center; justify-content: center; padding: 64px; }}
  .box {{ width: 86%; padding: 60px 54px; border: 4px solid #fbbf24; border-radius: 28px;
    background: rgba(15,23,42,0.92); text-align: center; box-shadow: 0 36px 90px rgba(0,0,0,0.8); }}
  .num {{ font-size: 28px; font-weight: 700; color: #38bdf8; margin-bottom: 18px; }}
  .ttl {{ font-size: {h_sz}; font-weight: 700; line-height: 1.3; color: #ffffff; }}
  .sub {{ margin-top: 22px; font-size: 26px; color: #fbbf24; font-weight: 700; }}
</style></head>
<body><div class="box" id="bx">
  <div class="num">{sub_kicker}</div>
  <div class="ttl">{esc_head}</div>
  <div class="sub">{esc_topic}</div>
</div>
<script>
window.renderAt = function(p) {{
  const c = Math.max(0, Math.min(1, p));
  const u = Math.min(1, c / 0.35);
  const sc = 1.45 - 0.45 * (1 - Math.pow(1 - u, 3)) + 0.04 * c;
  const bx = document.getElementById('bx');
  if (bx) {{ bx.style.opacity = Math.min(1, u * 1.4).toFixed(2); bx.style.transform = `scale(${{sc.toFixed(3)}})`; }}
}};
window.renderAt(0.5);
</script></body></html>"""

        if tpl == "chapter_editorial_stamp":
            h_sz = "58px" if is_portrait else "70px"
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style id="doc-local-fonts">{font_css}</style>
<style>
  body {{ background: radial-gradient(circle at 30% 30%, #1c1917 0%, #09090b 100%); color: #1c1917;
    display: flex; align-items: center; justify-content: center; padding: 64px; }}
  .dossier {{ width: 82%; background: #f5ebd6; padding: 64px 70px; border-radius: 14px; position: relative;
    border-top: 16px solid #7f1d1d; box-shadow: 0 34px 85px rgba(0,0,0,0.85); }}
  .tab {{ font-size: 24px; font-weight: 700; color: #7f1d1d; margin-bottom: 18px; border-bottom: 2px solid #d6c7a9; padding-bottom: 12px; }}
  .ttl {{ font-size: {h_sz}; font-weight: 700; line-height: 1.35; color: #111827; }}
  .stamp {{ position: absolute; right: 54px; bottom: 44px; padding: 12px 28px; border: 5px solid #b91c1c;
    color: #b91c1c; font-size: 28px; font-weight: 700; border-radius: 10px; opacity: 0; }}
</style></head>
<body><div class="dossier" id="dos">
  <div class="tab">{sub_kicker} • CASE FILE</div>
  <div class="ttl">{esc_head}</div>
  <div class="stamp" id="stmp">SECTION OPEN</div>
</div>
<script>
window.renderAt = function(p) {{
  const c = Math.max(0, Math.min(1, p));
  const dos = document.getElementById('dos');
  const st = document.getElementById('stmp');
  if (dos) dos.style.transform = `translateY(${{((1 - Math.min(1, c / 0.3)) * 40).toFixed(1)}}px)`;
  const u = Math.max(0, Math.min(1, (c - 0.25) / 0.22));
  if (st) {{ st.style.opacity = u.toFixed(2); st.style.transform = `rotate(-8deg) scale(${{(1.6 - 0.6 * u).toFixed(3)}})`; }}
}};
window.renderAt(0.5);
</script></body></html>"""

        if tpl == "chapter_split_accent":
            h_sz = "60px" if is_portrait else "72px"
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style id="doc-local-fonts">{font_css}</style>
<style>
  body {{ background: #070b14; color: #f8fafc; display: flex; align-items: center; justify-content: center; padding: 64px; }}
  .row {{ width: 84%; display: flex; align-items: center; gap: 38px; }}
  .bar {{ width: 16px; height: 20px; border-radius: 99px; background: linear-gradient(180deg, #38bdf8, #10b981); flex-shrink: 0; }}
  .meta {{ font-size: 26px; font-weight: 700; color: #38bdf8; margin-bottom: 16px; }}
  .ttl {{ font-size: {h_sz}; font-weight: 700; line-height: 1.32; color: #ffffff; }}
</style></head>
<body><div class="row">
  <div class="bar" id="bar"></div>
  <div id="txt"><div class="meta">{sub_kicker}</div><div class="ttl">{esc_head}</div></div>
</div>
<script>
window.renderAt = function(p) {{
  const c = Math.max(0, Math.min(1, p));
  const bar = document.getElementById('bar');
  const txt = document.getElementById('txt');
  const u = Math.min(1, c / 0.45);
  if (bar) bar.style.height = (260 * u).toFixed(0) + 'px';
  if (txt) {{ txt.style.opacity = u.toFixed(2); txt.style.transform = `translateX(${{((1 - u) * 56).toFixed(1)}}px)`; }}
}};
window.renderAt(0.5);
</script></body></html>"""

        # ---------------- 5-10: NEWS / SOCIAL / OFFICIAL DOC TEMPLATES ----------------
        if tpl == "news_torn_paper_cutout":
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style id="doc-local-fonts">{font_css}</style>
<style>
  body {{ background: radial-gradient(circle at 30% 20%, #1e293b 0%, #070b14 100%);
    display: flex; align-items: center; justify-content: center; padding: 56px; }}
  .paper {{ width: 80%; background: #f8f3e6; color: #111827; padding: 56px 64px;
    border-top: 12px solid #b91c1c; border-bottom: 6px dashed #cbd5e1;
    box-shadow: 0 34px 90px rgba(0,0,0,0.75); border-radius: 8px; }}
  .meta {{ display: flex; justify-content: space-between; font-size: 26px; font-weight: 700;
    color: #b91c1c; border-bottom: 2px solid #d6d3c9; padding-bottom: 16px; margin-bottom: 30px; }}
  .hl-txt {{ font-size: 52px; font-weight: 700; line-height: 1.46; color: #0f172a; }}
  .mark {{ background: linear-gradient(104deg, rgba(250,204,21,0.85), rgba(250,204,21,0.78));
    background-size: 0% 80%; background-repeat: no-repeat; background-position: 0 75%; padding: 4px 8px; border-radius: 6px; }}
  .sub {{ margin-top: 26px; font-size: 26px; color: #475569; }}
</style></head>
<body><div class="paper" id="pap">
  <div class="meta"><span>{esc_src}</span><span>{esc_date}</span></div>
  <div class="hl-txt"><span class="mark" id="mk">{esc_head}</span></div>
  <div class="sub">{esc_narr[:110]}</div>
</div>
<script>
window.renderAt = function(p) {{
  const c = Math.max(0, Math.min(1, p));
  const pap = document.getElementById('pap');
  const mk = document.getElementById('mk');
  const enter = Math.min(1, c / 0.25);
  if (pap) pap.style.transform = `rotate(${{(-1.5 + 1.5 * enter).toFixed(2)}}deg) scale(${{(0.95 + 0.07 * c).toFixed(3)}})`;
  const sweep = Math.max(0, Math.min(1, (c - 0.15) / 0.48));
  if (mk) mk.style.backgroundSize = (sweep * 100).toFixed(1) + '% 80%';
}};
window.renderAt(0.6);
</script></body></html>"""

        if tpl == "news_breaking_ticker":
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style id="doc-local-fonts">{font_css}</style>
<style>
  body {{ background: #050811; color: #f8fafc; display: flex; flex-direction: column;
    justify-content: space-between; padding: 72px; }}
  .card {{ background: linear-gradient(145deg, #0f172a, #1e293b); border: 3px solid #334155;
    border-left: 14px solid #ef4444; border-radius: 18px; padding: 54px 60px; box-shadow: 0 32px 80px rgba(0,0,0,0.7); }}
  .live {{ display: inline-block; background: #dc2626; color: #fff; font-size: 24px; font-weight: 700;
    padding: 8px 22px; border-radius: 8px; margin-bottom: 24px; }}
  .head {{ font-size: 52px; font-weight: 700; line-height: 1.4; color: #ffffff; margin-bottom: 22px; }}
  .src {{ font-size: 26px; color: #94a3b8; font-weight: 700; }}
  .ticker-wrap {{ background: #dc2626; color: #fff; padding: 18px 28px; border-radius: 10px;
    font-size: 26px; font-weight: 700; overflow: hidden; white-space: nowrap; }}
</style></head>
<body>
  <div class="card" id="crd">
    <div class="live">NEWS DESK • {esc_date}</div>
    <div class="head">{esc_head}</div>
    <div class="src">{esc_src} • {esc_call}</div>
  </div>
  <div class="ticker-wrap"><div id="tkr">{esc_topic} — {esc_narr[:110]}</div></div>
<script>
window.renderAt = function(p) {{
  const c = Math.max(0, Math.min(1, p));
  const crd = document.getElementById('crd');
  const tkr = document.getElementById('tkr');
  if (crd) crd.style.transform = `translateY(${{((1 - Math.min(1, c / 0.3)) * 32).toFixed(1)}}px)`;
  if (tkr) tkr.style.transform = `translateX(${{(20 - 180 * c).toFixed(1)}}px)`;
}};
window.renderAt(0.5);
</script></body></html>"""

        if tpl == "social_x_tweet_card":
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style id="doc-local-fonts">{font_css}</style>
<style>
  body {{ background: radial-gradient(circle at 30% 25%, #162033 0%, #070b14 100%);
    display: flex; align-items: center; justify-content: center; padding: 56px; }}
  .xcard {{ width: 78%; background: #0f1419; color: #f8fafc; border-radius: 24px; border: 2px solid #2f3336;
    padding: 52px 60px; box-shadow: 0 36px 90px rgba(0,0,0,0.8); }}
  .head {{ display: flex; align-items: center; gap: 22px; margin-bottom: 26px; }}
  .av {{ width: 82px; height: 82px; border-radius: 999px; background: #1d9bf0; color: #fff;
    font-size: 36px; font-weight: 700; display: flex; align-items: center; justify-content: center; }}
  .name {{ font-size: 32px; font-weight: 700; }}
  .hdl {{ font-size: 22px; color: #71767b; margin-top: 4px; }}
  .post {{ font-size: 44px; font-weight: 700; line-height: 1.46; margin-bottom: 26px; }}
  .hl {{ background: rgba(29,155,240,0.28); padding: 4px 10px; border-radius: 8px; color: #bae6fd; }}
  .metrics {{ display: flex; gap: 40px; font-size: 24px; color: #71767b; border-top: 1px solid #2f3336; padding-top: 18px; }}
</style></head>
<body><div class="xcard" id="xc">
  <div class="head"><div class="av">{_html.escape((clean_src[:1] or "X").upper())}</div>
    <div><div class="name">{esc_src} ✓</div><div class="hdl">{esc_handle} • {esc_date}</div></div></div>
  <div class="post"><span class="hl">{esc_head}</span></div>
  <div class="metrics"><span id="m1">💬 428</span><span id="m2">🔁 1.9K</span><span id="m3">❤️ 12.4K</span><span>{esc_call}</span></div>
</div>
<script>
window.renderAt = function(p) {{
  const c = Math.max(0, Math.min(1, p));
  const xc = document.getElementById('xc');
  const u = Math.min(1, c / 0.32);
  if (xc) {{ xc.style.opacity = u.toFixed(2); xc.style.transform = `translateY(${{((1 - u) * 34).toFixed(1)}}px) scale(${{(0.97 + 0.04 * c).toFixed(3)}})`; }}
}};
window.renderAt(0.5);
</script></body></html>"""

        if tpl == "social_instagram_post_card":
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style id="doc-local-fonts">{font_css}</style>
<style>
  body {{ background: radial-gradient(circle at 50% 35%, #31102f 0%, #090d16 100%);
    display: flex; align-items: center; justify-content: center; padding: 56px; }}
  .ig {{ width: {"88%" if is_portrait else "66%"}; background: #121212; color: #fafafa; border-radius: 26px;
    border: 2px solid #262626; overflow: hidden; box-shadow: 0 36px 90px rgba(0,0,0,0.85); }}
  .ighdr {{ display: flex; align-items: center; gap: 18px; padding: 24px 30px; border-bottom: 1px solid #262626; }}
  .ring {{ width: 64px; height: 64px; border-radius: 999px; padding: 4px;
    background: linear-gradient(135deg, #f59e0b, #ec4899, #8b5cf6); display: flex; align-items: center; justify-content: center; }}
  .inn {{ width: 100%; height: 100%; border-radius: 999px; background: #18181b; display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: 24px; }}
  .media {{ background: linear-gradient(135deg, #1e1b4b, #0f172a); padding: 48px 40px; text-align: center; }}
  .cap {{ font-size: 42px; font-weight: 700; line-height: 1.42; color: #fef08a; }}
  .igfoot {{ padding: 24px 32px; font-size: 25px; color: #d4d4d8; }}
</style></head>
<body><div class="ig" id="ig">
  <div class="ighdr"><div class="ring"><div class="inn">IG</div></div>
    <div><div style="font-size:28px;font-weight:700;">{esc_src}</div><div style="font-size:20px;color:#a1a1aa;">{esc_handle} • {esc_date}</div></div></div>
  <div class="media"><div class="cap">{esc_head}</div></div>
  <div class="igfoot">❤️ Liked • {esc_call}</div>
</div>
<script>
window.renderAt = function(p) {{
  const c = Math.max(0, Math.min(1, p));
  const ig = document.getElementById('ig');
  const u = Math.min(1, c / 0.35);
  if (ig) {{ ig.style.opacity = u.toFixed(2); ig.style.transform = `scale(${{(0.93 + 0.08 * c).toFixed(3)}})`; }}
}};
window.renderAt(0.5);
</script></body></html>"""

        if tpl == "official_gazette_doc":
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style id="doc-local-fonts">{font_css}</style>
<style>
  body {{ background: radial-gradient(circle at 50% 35%, #1e293b 0%, #050811 100%);
    display: flex; align-items: center; justify-content: center; padding: 56px; }}
  .doc {{ width: 80%; background: #fdfbf2; color: #111827; border: 6px double #1e293b; border-radius: 10px;
    padding: 52px 64px; position: relative; box-shadow: 0 36px 90px rgba(0,0,0,0.8); }}
  .hdr {{ text-align: center; border-bottom: 3px solid #1e293b; padding-bottom: 18px; margin-bottom: 28px; }}
  .gov {{ font-size: 26px; font-weight: 700; color: #7f1d1d; }}
  .title {{ font-size: 48px; font-weight: 700; line-height: 1.42; color: #0f172a; margin-bottom: 24px; }}
  .seal {{ position: absolute; right: 50px; bottom: 38px; width: 120px; height: 120px; border-radius: 999px;
    border: 5px solid #991b1b; display: flex; align-items: center; justify-content: center; text-align: center;
    font-size: 20px; font-weight: 700; color: #991b1b; opacity: 0; }}
  .hl {{ background: rgba(250,204,21,0.55); padding: 3px 8px; border-radius: 4px; }}
</style></head>
<body><div class="doc" id="dc">
  <div class="hdr"><div class="gov">OFFICIAL GAZETTE / RECORD • {esc_date}</div><div style="font-size:22px;color:#475569;margin-top:6px;">{esc_src}</div></div>
  <div class="title"><span class="hl">{esc_head}</span></div>
  <div style="font-size:26px;color:#334155;line-height:1.45;">{esc_narr[:120]}</div>
  <div class="seal" id="sl">VERIFIED<br/>ORDER</div>
</div>
<script>
window.renderAt = function(p) {{
  const c = Math.max(0, Math.min(1, p));
  const sl = document.getElementById('sl');
  const u = Math.max(0, Math.min(1, (c - 0.22) / 0.25));
  if (sl) {{ sl.style.opacity = u.toFixed(2); sl.style.transform = `rotate(-12deg) scale(${{(1.5 - 0.5 * u).toFixed(3)}})`; }}
}};
window.renderAt(0.5);
</script></body></html>"""

        if tpl == "chat_message_thread":
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style id="doc-local-fonts">{font_css}</style>
<style>
  body {{ background: linear-gradient(145deg, #071915 0%, #090d16 100%); color: #f8fafc;
    display: flex; align-items: center; justify-content: center; padding: 56px; }}
  .chat {{ width: {"92%" if is_portrait else "72%"}; background: #0b141a; border: 3px solid #1f2c34;
    border-radius: 26px; padding: 38px 44px; display: flex; flex-direction: column; gap: 22px; }}
  .topbar {{ font-size: 24px; font-weight: 700; color: #25d366; border-bottom: 1px solid #1f2c34; padding-bottom: 14px; }}
  .bbl {{ max-width: 82%; padding: 22px 28px; border-radius: 18px; font-size: 32px; font-weight: 700; line-height: 1.4; opacity: 0; }}
  .in {{ align-self: flex-start; background: #202c33; color: #f8fafc; }}
  .out {{ align-self: flex-end; background: #005c4b; color: #ffffff; }}
</style></head>
<body><div class="chat">
  <div class="topbar">{esc_src} • VERIFIED THREAD</div>
  <div class="bbl in" id="b1">{esc_head}</div>
  <div class="bbl out" id="b2">{esc_call}</div>
  <div class="bbl in" id="b3">{esc_narr[:95]}</div>
</div>
<script>
window.renderAt = function(p) {{
  const c = Math.max(0, Math.min(1, p));
  [['b1', 0.05, 0.25], ['b2', 0.30, 0.52], ['b3', 0.58, 0.80]].forEach(([id, t0, t1]) => {{
    const el = document.getElementById(id);
    if (!el) return;
    const u = Math.max(0, Math.min(1, (c - t0) / (t1 - t0)));
    el.style.opacity = u.toFixed(2);
    el.style.transform = `translateY(${{((1 - u) * 24).toFixed(1)}}px)`;
  }});
}};
window.renderAt(0.75);
</script></body></html>"""

        # ---------------- 11-15: EXPLAINER & DATA TEMPLATES ----------------
        if tpl == "process_flowchart":
            parts = [p.strip() for p in re.split(r"[।,.|—\-]+", clean_narr) if len(p.strip()) > 3]
            step1 = _html.escape((parts[0] if len(parts) > 0 else clean_head)[:44])
            step2 = _html.escape((parts[1] if len(parts) > 1 else clean_call)[:44])
            step3 = _html.escape((parts[2] if len(parts) > 2 else clean_topic)[:44])
            dir_css = "column" if is_portrait else "row"
            card_w = "84%" if is_portrait else "27%"
            title_sz = "44px" if is_portrait else "46px"
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style id="doc-local-fonts">{font_css}</style>
<style>
  body {{ background: radial-gradient(circle at 25% 20%, #0f172a 0%, #050811 100%); color: #f8fafc;
    display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 42px; padding: 64px; }}
  .badge {{ background: rgba(56,189,248,0.16); border: 2px solid #38bdf8; color: #7dd3fc;
    padding: 10px 26px; border-radius: 999px; font-size: 24px; font-weight: 700; }}
  .hdr {{ font-size: {title_sz}; font-weight: 700; text-align: center; max-width: 90%; line-height: 1.3; }}
  .flow {{ display: flex; flex-direction: {dir_css}; align-items: center; justify-content: center; gap: 28px; width: 100%; }}
  .node {{ width: {card_w}; background: rgba(15,23,42,0.92); border: 3px solid #334155; border-radius: 22px;
    padding: 32px 26px; text-align: center; box-shadow: 0 24px 60px rgba(0,0,0,0.55); opacity: 0; transform: translateY(26px); }}
  .num {{ width: 56px; height: 56px; border-radius: 999px; background: #f59e0b; color: #090d16; font-weight: 700;
    font-size: 28px; display: flex; align-items: center; justify-content: center; margin: 0 auto 18px auto; }}
  .ntxt {{ font-size: 28px; font-weight: 700; line-height: 1.38; color: #f1f5f9; }}
  .arrow-svg {{ width: {"60px" if is_portrait else "90px"}; height: {"60px" if is_portrait else "40px"}; }}
</style></head>
<body>
  <div class="badge" id="badge">{esc_call}</div>
  <div class="hdr" id="hdr">{esc_head}</div>
  <div class="flow">
    <div class="node" id="n1"><div class="num">1</div><div class="ntxt">{step1}</div></div>
    <svg class="arrow-svg" viewBox="0 0 90 40"><path id="a1" d="M5,20 L80,20" stroke="#38bdf8" stroke-width="6" stroke-dasharray="80" stroke-dashoffset="80" stroke-linecap="round"/></svg>
    <div class="node" id="n2"><div class="num">2</div><div class="ntxt">{step2}</div></div>
    <svg class="arrow-svg" viewBox="0 0 90 40"><path id="a2" d="M5,20 L80,20" stroke="#f59e0b" stroke-width="6" stroke-dasharray="80" stroke-dashoffset="80" stroke-linecap="round"/></svg>
    <div class="node" id="n3"><div class="num">3</div><div class="ntxt">{step3}</div></div>
  </div>
<script>
window.renderAt = function(p) {{
  const c = Math.max(0, Math.min(1, p));
  const stepShow = (id, t0, t1) => {{
    const el = document.getElementById(id);
    if (!el) return;
    const u = Math.max(0, Math.min(1, (c - t0) / Math.max(0.05, t1 - t0)));
    el.style.opacity = u.toFixed(3);
    el.style.transform = `translateY(${{((1 - u) * 28).toFixed(1)}}px)`;
    el.style.borderColor = u > 0.85 ? '#38bdf8' : '#334155';
  }};
  stepShow('n1', 0.04, 0.28);
  stepShow('n2', 0.30, 0.56);
  stepShow('n3', 0.58, 0.84);
  const a1 = document.getElementById('a1');
  if (a1) a1.setAttribute('stroke-dashoffset', (80 * (1 - Math.max(0, Math.min(1, (c - 0.22) / 0.18)))).toFixed(1));
  const a2 = document.getElementById('a2');
  if (a2) a2.setAttribute('stroke-dashoffset', (80 * (1 - Math.max(0, Math.min(1, (c - 0.50) / 0.18)))).toFixed(1));
}};
window.renderAt(0.5);
</script></body></html>"""

        if tpl == "data_bar_chart":
            pad = "64px" if is_portrait else "72px 110px"
            val_sz = "72px" if is_portrait else "82px"
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style id="doc-local-fonts">{font_css}</style>
<style>
  body {{ background: radial-gradient(circle at 75% 20%, #172554 0%, #060913 100%); color: #f8fafc;
    display: flex; flex-direction: column; justify-content: space-between; padding: {pad}; }}
  .top {{ display: flex; justify-content: space-between; align-items: center; gap: 20px; }}
  .pill {{ background: #f59e0b; color: #090d16; font-weight: 700; font-size: 26px; padding: 10px 24px; border-radius: 10px; }}
  .title {{ font-size: {"42px" if is_portrait else "46px"}; font-weight: 700; line-height: 1.3; margin: 22px 0; }}
  .big-val {{ font-size: {val_sz}; font-weight: 700; color: #38bdf8; }}
  .chart {{ height: {"520px" if is_portrait else "420px"}; display: flex; align-items: flex-end; gap: 28px;
    border-bottom: 4px solid #334155; padding-bottom: 14px; }}
  .bar-col {{ flex: 1; display: flex; flex-direction: column; align-items: center; height: 100%; justify-content: flex-end; }}
  .bar {{ width: 74%; border-radius: 14px 14px 4px 4px; background: linear-gradient(180deg, #38bdf8 0%, #1d4ed8 100%); height: 0%; }}
  .bar.hot {{ background: linear-gradient(180deg, #fbbf24 0%, #ea580c 100%); }}
  .lbl {{ margin-top: 14px; font-size: 24px; color: #cbd5e1; font-weight: 700; }}
</style></head>
<body>
  <div>
    <div class="top"><span class="pill">{esc_call}</span><span style="color:#94a3b8;font-size:24px;">{esc_topic}</span></div>
    <div class="title">{esc_head}</div>
    <div class="big-val" id="bigv">{stat_label}</div>
  </div>
  <div class="chart">
    <div class="bar-col"><div class="bar" id="b1"></div><div class="lbl">Phase 1</div></div>
    <div class="bar-col"><div class="bar" id="b2"></div><div class="lbl">Phase 2</div></div>
    <div class="bar-col"><div class="bar" id="b3"></div><div class="lbl">Phase 3</div></div>
    <div class="bar-col"><div class="bar hot" id="b4"></div><div class="lbl">2026</div></div>
  </div>
<script>
const targets = [34, 52, 68, 94];
window.renderAt = function(p) {{
  const c = Math.max(0, Math.min(1, p));
  const e = 1 - Math.pow(1 - Math.min(1, c / 0.72), 2.4);
  targets.forEach((t, idx) => {{
    const b = document.getElementById('b' + (idx + 1));
    if (b) b.style.height = (t * e).toFixed(1) + '%';
  }});
  const bv = document.getElementById('bigv');
  if (bv) bv.style.opacity = Math.min(1, c * 2.5).toFixed(2);
}};
window.renderAt(0.5);
</script></body></html>"""

        if tpl == "split_comparison":
            cols_dir = "column" if is_portrait else "row"
            box_w = "92%" if is_portrait else "44%"
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style id="doc-local-fonts">{font_css}</style>
<style>
  body {{ background: linear-gradient(135deg, #090d16 0%, #111827 100%); color: #f8fafc;
    display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 38px; padding: 56px; }}
  .hdr {{ font-size: {"44px" if is_portrait else "50px"}; font-weight: 700; text-align: center; max-width: 90%; }}
  .grid {{ display: flex; flex-direction: {cols_dir}; gap: 34px; width: 100%; justify-content: center; align-items: center; }}
  .card {{ width: {box_w}; padding: 42px; border-radius: 24px; background: rgba(15,23,42,0.94); border: 3px solid #334155; }}
  .card.left {{ border-color: #ef4444; }}
  .card.right {{ border-color: #10b981; }}
  .tag {{ font-size: 24px; font-weight: 700; margin-bottom: 18px; }}
  .left .tag {{ color: #f87171; }}
  .right .tag {{ color: #34d399; }}
  .body {{ font-size: 34px; line-height: 1.42; font-weight: 700; }}
  .vs {{ width: 78px; height: 78px; border-radius: 999px; background: #f59e0b; color: #090d16; font-weight: 700;
    font-size: 28px; display: flex; align-items: center; justify-content: center; flex-shrink: 0; }}
</style></head>
<body>
  <div class="hdr">{esc_head}</div>
  <div class="grid">
    <div class="card left" id="cl"><div class="tag">चुनौती / पक्ष A</div><div class="body">{esc_narr[:85]}</div></div>
    <div class="vs" id="vs">VS</div>
    <div class="card right" id="cr"><div class="tag">असर / पक्ष B</div><div class="body">{esc_call} — {esc_topic}</div></div>
  </div>
<script>
window.renderAt = function(p) {{
  const c = Math.max(0, Math.min(1, p));
  const u = Math.min(1, c / 0.55);
  const cl = document.getElementById('cl');
  const cr = document.getElementById('cr');
  const vs = document.getElementById('vs');
  if (cl) {{ cl.style.opacity = u.toFixed(2); cl.style.transform = `translateX(${{((1 - u) * -60).toFixed(1)}}px)`; }}
  if (cr) {{ cr.style.opacity = u.toFixed(2); cr.style.transform = `translateX(${{((1 - u) * 60).toFixed(1)}}px)`; }}
  if (vs) vs.style.transform = `scale(${{(0.7 + 0.3 * u).toFixed(3)}})`;
}};
window.renderAt(0.5);
</script></body></html>"""

        if tpl == "vertical_timeline":
            parts = [p.strip() for p in re.split(r"[।,.|—\-]+", clean_narr) if len(p.strip()) > 3]
            m1 = _html.escape((parts[0] if len(parts) > 0 else clean_head)[:52])
            m2 = _html.escape((parts[1] if len(parts) > 1 else clean_call)[:52])
            m3 = _html.escape((parts[2] if len(parts) > 2 else clean_topic)[:52])
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style id="doc-local-fonts">{font_css}</style>
<style>
  body {{ background: radial-gradient(circle at 20% 25%, #131c31 0%, #050811 100%); color: #f8fafc;
    display: flex; flex-direction: column; justify-content: center; padding: 64px 96px; gap: 30px; }}
  .hdr {{ font-size: {"42px" if is_portrait else "48px"}; font-weight: 700; color: #fbbf24; }}
  .tl {{ position: relative; padding-left: 58px; display: flex; flex-direction: column; gap: 30px; }}
  .spine {{ position: absolute; left: 16px; top: 8px; width: 6px; height: 0%; background: linear-gradient(180deg, #38bdf8, #f59e0b); border-radius: 99px; }}
  .item {{ background: rgba(15,23,42,0.9); border: 2px solid #334155; border-radius: 16px; padding: 24px 32px; opacity: 0; position: relative; }}
  .dot {{ position: absolute; left: -52px; top: 28px; width: 24px; height: 24px; border-radius: 999px; background: #38bdf8; border: 4px solid #050811; }}
  .txt {{ font-size: 30px; font-weight: 700; line-height: 1.38; }}
</style></head>
<body>
  <div class="hdr">{sub_kicker} • {esc_head}</div>
  <div class="tl">
    <div class="spine" id="sp"></div>
    <div class="item" id="t1"><div class="dot"></div><div class="txt">{m1}</div></div>
    <div class="item" id="t2"><div class="dot"></div><div class="txt">{m2}</div></div>
    <div class="item" id="t3"><div class="dot"></div><div class="txt">{m3}</div></div>
  </div>
<script>
window.renderAt = function(p) {{
  const c = Math.max(0, Math.min(1, p));
  const sp = document.getElementById('sp');
  if (sp) sp.style.height = (Math.min(1, c / 0.8) * 100).toFixed(1) + '%';
  [['t1', 0.05, 0.28], ['t2', 0.30, 0.56], ['t3', 0.58, 0.84]].forEach(([id, t0, t1]) => {{
    const el = document.getElementById(id);
    if (!el) return;
    const u = Math.max(0, Math.min(1, (c - t0) / (t1 - t0)));
    el.style.opacity = u.toFixed(2);
    el.style.transform = `translateX(${{((1 - u) * 32).toFixed(1)}}px)`;
  }});
}};
window.renderAt(0.65);
</script></body></html>"""

        # Default: hook_kinetic_title
        h_size = "68px" if is_portrait else "76px"
        return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<style id="doc-local-fonts">{font_css}</style>
<style>
  body {{ background: radial-gradient(circle at 50% 35%, #1e293b 0%, #050811 100%); color: #f8fafc;
    display: flex; align-items: center; justify-content: center; padding: 64px; position: relative; }}
  .frame {{ width: {"92%" if is_portrait else "82%"}; text-align: center; padding: 54px 48px;
    border: 3px solid rgba(245,158,11,0.55); border-radius: 28px; background: rgba(15,23,42,0.88);
    box-shadow: 0 36px 90px rgba(0,0,0,0.75); }}
  .kicker {{ display: inline-block; background: #f59e0b; color: #090d16; font-size: 26px; font-weight: 700;
    padding: 10px 28px; border-radius: 999px; margin-bottom: 30px; }}
  .headline {{ font-size: {h_size}; font-weight: 700; line-height: 1.32; color: #ffffff; margin-bottom: 24px; }}
  .sub {{ font-size: 32px; color: #cbd5e1; line-height: 1.45; }}
  .rule {{ height: 6px; width: 0%; max-width: 320px; background: linear-gradient(90deg, #38bdf8, #f59e0b);
    margin: 26px auto 0 auto; border-radius: 99px; }}
</style></head>
<body>
  <div class="frame" id="frm">
    <div class="kicker" id="kck">{esc_call}</div>
    <div class="headline" id="hl">{esc_head}</div>
    <div class="sub" id="sub">{esc_narr[:110]}</div>
    <div class="rule" id="rl"></div>
  </div>
<script>
window.renderAt = function(p) {{
  const c = Math.max(0, Math.min(1, p));
  const enter = Math.min(1, c / 0.35);
  const frm = document.getElementById('frm');
  const rl = document.getElementById('rl');
  if (frm) {{
    const sc = 0.94 + 0.08 * c;
    frm.style.opacity = enter.toFixed(2);
    frm.style.transform = `scale(${{sc.toFixed(3)}})`;
  }}
  if (rl) rl.style.width = (100 * Math.min(1, c / 0.65)).toFixed(1) + '%';
}};
window.renderAt(0.5);
</script></body></html>"""

    def render_motion_clip(
        self,
        output_path: str,
        topic: str = "",
        narration: str = "",
        callout_text: str = "",
        headline: str = "",
        language: str = "hi",
        duration: float = 6.0,
        template_hint: str = "",
        beat_index: int = 0,
        card_gen: Any = None,
        motion_gen: Any = None,
        camera: str = "zoom_in",
        date_badge: str = "",
        card_type: str = "",
        mood: str = "",
        source: str = "",
        quote_handle: str = "",
        part_number: int = 0,
    ) -> Optional[str]:
        """Step `window.renderAt(0..1)` in Playwright Chromium to 25fps MP4 with safe fallbacks."""
        dur = max(1.5, float(duration))
        html_doc = self.generate_html(
            topic=topic,
            narration=narration,
            callout_text=callout_text,
            headline=headline,
            language=language,
            duration=dur,
            template_hint=template_hint,
            beat_index=beat_index,
            card_type=card_type,
            mood=mood,
            source=source,
            date_badge=date_badge,
            quote_handle=quote_handle,
            part_number=part_number,
        )

        if self._has_playwright():
            total_frames = max(12, int(round(dur * self.fps)))
            try:
                from playwright.sync_api import sync_playwright

                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    try:
                        page = browser.new_page(viewport={"width": self.width, "height": self.height})

                        def _route_guard(route):
                            url = (route.request.url or "").lower()
                            if url.startswith(("file://", "data:", "about:", "blob:")):
                                route.continue_()
                            else:
                                route.abort()

                        page.route("**/*", _route_guard)

                        with tempfile.TemporaryDirectory() as frame_dir:
                            html_path = os.path.join(frame_dir, "motion.html")
                            with open(html_path, "w", encoding="utf-8") as hf:
                                hf.write(html_doc)
                            page.goto(f"file://{os.path.abspath(html_path)}", wait_until="load")

                            has_fn = bool(page.evaluate("() => typeof window.renderAt === 'function'"))
                            if not has_fn:
                                raise RuntimeError("Missing window.renderAt(progress) contract")

                            for f_idx in range(total_frames):
                                progress = f_idx / max(1, total_frames - 1)
                                page.evaluate(f"window.renderAt({progress:.6f});")
                                page.screenshot(path=os.path.join(frame_dir, f"frame_{f_idx:04d}.png"))

                            mid_frame = os.path.join(frame_dir, f"frame_{total_frames // 2:04d}.png")
                            if _is_frame_blank_or_solid(mid_frame):
                                raise RuntimeError("HTML motion frame was blank or single-color")

                            cmd = [
                                "ffmpeg", "-y", "-loglevel", "error",
                                "-framerate", str(self.fps),
                                "-i", os.path.join(frame_dir, "frame_%04d.png"),
                                "-vf", "vignette=PI/5:mode=backward,noise=alls=3:allf=t,format=yuv420p",
                                "-t", f"{dur:.3f}",
                                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20",
                                "-pix_fmt", "yuv420p", "-color_range", "tv",
                                output_path,
                            ]
                            res = subprocess.run(cmd, capture_output=True)
                            if res.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 4000:
                                logger.info(f"HTML motion clip rendered via Playwright ({total_frames} frames): {output_path}")
                                return output_path
                    finally:
                        browser.close()
            except Exception as e:
                logger.warning(f"HTML motion Playwright render skipped cleanly ({e}); falling back.")

        # Safe fallback: InvestigativeCardGenerator -> CinematicMotionVisualProvider
        if card_gen is not None:
            fb = card_gen.render_card_video(
                output_path,
                card_type=card_type or "stat_card",
                headline=headline or callout_text or narration[:72] or topic,
                source=source or callout_text or "Visual Explainer",
                date_badge=date_badge,
                duration=dur,
                camera=camera,
                highlight_phrase=callout_text or headline,
                callout_text="" if card_type == "chapter_card" else callout_text,
            )
            if fb and os.path.exists(fb):
                return fb

        if motion_gen is not None:
            return motion_gen.generate_motion_clip(
                output_path,
                title=headline or callout_text or topic,
                duration=dur,
                camera=camera,
                date_badge=date_badge,
                callout_text=callout_text,
            )
        return None
