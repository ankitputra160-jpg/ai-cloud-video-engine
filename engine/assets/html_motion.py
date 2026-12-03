"""
engine/assets/html_motion.py - Dynamic Python + HTML/CSS/SVG-to-Video Generator
Creates bespoke, non-repetitive bilingual (Hindi + English) animated motion graphics:
  - LLM-generated single-file HTML/CSS/SVG animations OR 4 built-in deterministic templates
    (`hook_kinetic_title`, `process_flowchart`, `data_bar_chart`, `split_comparison`)
  - Strict deterministic frame-stepping via `window.renderAt(progress)` (`0.0 -> 1.0`)
  - Local static `@font-face` TTF injection (Baloo2-Bold, Khand-Bold, NotoSansDevanagari-Bold)
  - Supports both 16:9 (1920x1080) and 9:16 (1080x1920 Shorts) viewports cleanly
  - Blocks external CDN/network calls and falls back cleanly if Playwright unavailable/fails
"""
import html as _html
import logging
import os
import re
import subprocess
import tempfile
from typing import Any, List, Optional, Tuple

from engine.llm_client import UnifiedLLMClient
from engine.text.devanagari import get_fonts_dir, normalize_devanagari, resolve_devanagari_font

logger = logging.getLogger("assets.html_motion")

BUILTIN_TEMPLATES: Tuple[str, ...] = (
    "hook_kinetic_title",
    "process_flowchart",
    "data_bar_chart",
    "split_comparison",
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
        "* { box-sizing: border-box; }\n"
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
            # Near-zero stddev across all 3 channels means blank / solid frame
            return max(stat.stddev) < 2.0
    except ImportError:
        return False
    except Exception:
        return False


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
    ) -> str:
        """Select a fitting deterministic animated HTML/CSS/SVG template for any beat."""
        blob = f"{topic} {narration} {callout_text}".lower()
        if beat_index == 0 and not any(tok in blob for tok in ("vs", "तुलना", "फायदे", "नुकसान", "%", "₹")):
            return "hook_kinetic_title"
        if any(tok in blob for tok in ("vs", "versus", "compare", "comparison", "प्रोज", "कॉन्स", "फायदे", "नुकसान", "अंतर", "पहले", "अब")):
            return "split_comparison"
        if any(tok in blob for tok in ("₹", "%", "crore", "करोड़", "लाख", "million", "billion", "data", "stat", "seat", "सीट", "आंकड़ा")):
            return "data_bar_chart"
        if any(tok in blob for tok in ("step", "process", "how", "flow", "mechanism", "timeline", "article", "कैसे", "प्रक्रिया", "चरण", "अनुच्छेद", "बिल")):
            return "process_flowchart"
        return BUILTIN_TEMPLATES[beat_index % len(BUILTIN_TEMPLATES)]

    def validate_and_sanitize_html(self, raw_html: str) -> Optional[str]:
        """Validate LLM-generated HTML enforces `window.renderAt(progress)`, has no external CDN hooks,
        and inject local Devanagari+Latin @font-face font rules."""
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
    ) -> str:
        """Generate bespoke LLM HTML/CSS/SVG motion graphic, or fall back cleanly to built-in templates."""
        tpl = template_hint if template_hint in BUILTIN_TEMPLATES else self.pick_template_for_beat(
            topic=topic, narration=narration, callout_text=callout_text, beat_index=beat_index
        )

        if self.llm_client and self.llm_client.is_llm_available():
            aspect_label = "9:16 vertical Shorts" if self.height > self.width else "16:9 widescreen"
            prompt = (
                f"Create ONE self-contained HTML5/CSS/SVG animated motion graphic page for a {aspect_label} "
                f"documentary beat ({self.width}x{self.height}, {duration:.1f}s).\n"
                f"Topic: {topic}\n"
                f"Language: {language} (bilingual Hindi Devanagari + crisp English numbers/terms supported)\n"
                f"Headline: {headline or callout_text or topic}\n"
                f"Callout highlight pill: {callout_text or headline}\n"
                f"Narration context: {narration[:220]}\n"
                f"Visual structure style: {tpl}\n\n"
                "STRICT TECHNICAL CONTRACT:\n"
                "1. Exact single HTML document starting with <!DOCTYPE html><html>...\n"
                "2. MUST define global synchronous `window.renderAt = function(progress) { ... }` where progress is 0.0 to 1.0 "
                "(NO setTimeout, NO setInterval, NO requestAnimationFrame; update styles/transforms/SVG dashoffset synchronously inside renderAt).\n"
                "3. Use CSS font-family `'NotoDeva', 'BalooDual', 'KhandDual', sans-serif` (local @font-face will be injected automatically).\n"
                "4. ZERO external URLs, ZERO CDN CSS/JS/images, ZERO fetch/XMLHttpRequest.\n"
                "5. Dark cinematic studio backdrop (#070b14 / #0f172a) with bold legible contrast for Hindi & English text."
            )
            try:
                raw = self.llm_client.generate_text(
                    prompt=prompt,
                    system_prompt="You are a Motion Graphics Engineer writing clean deterministic HTML/CSS/SVG driven by window.renderAt(progress). Return HTML code only.",
                    temperature=0.45,
                    max_tokens=2600,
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
        )

    def render_builtin_template_html(
        self,
        template_name: str,
        topic: str,
        narration: str,
        callout_text: str = "",
        headline: str = "",
        language: str = "hi",
    ) -> str:
        """Render one of 4 deterministic bilingual HTML/CSS/SVG animations implementing `window.renderAt(p)`."""
        tpl = template_name if template_name in BUILTIN_TEMPLATES else "hook_kinetic_title"
        is_portrait = self.height > self.width
        clean_topic = normalize_devanagari(topic or "Documentary Brief")[:64]
        clean_head = normalize_devanagari(headline or callout_text or clean_topic)[:110]
        clean_call = normalize_devanagari(callout_text or "KEY INSIGHT")[:48]
        clean_narr = normalize_devanagari(narration or clean_head)[:170]

        esc_topic = _html.escape(clean_topic)
        esc_head = _html.escape(clean_head)
        esc_call = _html.escape(clean_call)
        esc_narr = _html.escape(clean_narr)
        font_css = _build_local_font_css(self.width, self.height)

        # Extract numbers/facts for chart & split templates
        nums = re.findall(r"(?:₹\s*)?[\d,]+(?:\.\d+)?%?", clean_narr + " " + clean_head)
        stat_label = _html.escape(nums[0]) if nums else _html.escape(clean_call)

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
    padding: 10px 26px; border-radius: 999px; font-size: 24px; font-weight: 700; letter-spacing: 1px; }}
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
  .tag {{ font-size: 24px; font-weight: 700; margin-bottom: 18px; text-transform: uppercase; }}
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
        )

        if self._has_playwright():
            total_frames = max(12, int(round(dur * self.fps)))
            try:
                from playwright.sync_api import sync_playwright

                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    try:
                        page = browser.new_page(viewport={"width": self.width, "height": self.height})

                        # Block all external HTTP/HTTPS requests so renders never hang on external CDNs
                        def _route_guard(route):
                            url = (route.request.url or "").lower()
                            if url.startswith(("file://", "data:", "about:", "blob:")):
                                route.continue_()
                            else:
                                route.abort()

                        page.route("**/*", _route_guard)

                        with tempfile.TemporaryDirectory() as frame_dir:
                            # Load via file:// URI so Chromium permits local file:// @font-face TTF assets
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
                card_type="stat_card",
                headline=headline or callout_text or narration[:72] or topic,
                source=callout_text or "Visual Explainer",
                date_badge=date_badge,
                duration=dur,
                camera=camera,
                highlight_phrase=callout_text or headline,
                callout_text=callout_text,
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
