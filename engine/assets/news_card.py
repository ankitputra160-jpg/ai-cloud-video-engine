"""
engine/assets/news_card.py - Programmatic Investigative News Cutting, Quote, Map & Stat Cards
Renders watermark-free Dhruv Rathee style editorial visuals via:
  1. Playwright (Headless Chromium) HTML/CSS/SVG -> guaranteed HarfBuzz Hindi shaping + animated
     yellow marker highlight sweep (`clip-path: inset(0 100% 0 0)` -> `0%`) & MapLibre/SVG pin
  2. Pillow + libraqm static Devanagari fallback (when headless Chromium not present)
  3. FFmpeg ASS overlay + Ken Burns fallback (zero FFmpeg `drawtext` on Hindi script)
"""
import html as _html
import logging
import math
import os
import re
import subprocess
import tempfile
from typing import Dict, List, Optional, Tuple

from engine.assets.motion import animate_image_to_video
from engine.text.devanagari import (
    check_raqm_support,
    contains_devanagari,
    format_ass_timestamp,
    get_fonts_dir,
    normalize_devanagari,
    resolve_devanagari_font,
    wrap_indic_text,
)

logger = logging.getLogger("assets.news_card")


def _font_file_uri(filename: str) -> str:
    fonts_dir = get_fonts_dir()
    p = os.path.join(fonts_dir, filename)
    if os.path.exists(p):
        return f"file://{os.path.abspath(p)}"
    resolved = resolve_devanagari_font()
    return f"file://{os.path.abspath(resolved)}" if resolved else ""


class InvestigativeCardGenerator:
    """Renders 2D investigative cards: news_card, quote_card, map_card, stat_card."""

    def __init__(self, width: int = 1920, height: int = 1080, fps: int = 25):
        self.width = width
        self.height = height
        self.fps = fps

    def _has_playwright(self) -> bool:
        try:
            import playwright.sync_api  # noqa: F401
            return True
        except ImportError:
            return False

    def render_card_video(
        self,
        output_path: str,
        card_type: str = "news_card",
        headline: str = "",
        source: str = "Investigative Desk",
        date_badge: str = "",
        duration: float = 4.0,
        camera: str = "push_in",
        portrait_path: Optional[str] = None,
        highlight_phrase: str = "",
        quote_handle: str = "",
        stat_value: str = "",
        entities: Optional[List[str]] = None,
        article_url: str = "",
        callout_text: str = "",
        layout_theme: str = "dark_navy",
    ) -> Optional[str]:
        """Create a dynamic 2D editorial MP4 clip (live browser cutting -> Playwright HTML/CSS -> Pillow -> libass)."""
        dur = max(1.5, float(duration))
        clean_head = normalize_devanagari(headline) or ("भाग 1" if card_type == "chapter_card" else "Documentary Report")
        clean_src = normalize_devanagari(source) or "Public Record"
        clean_date = normalize_devanagari(date_badge)
        clean_hl = normalize_devanagari(highlight_phrase) or " ".join(clean_head.split()[:6])

        # 1. For news_card, tweet_card (X/Twitter), or quote_card beats with a real URL, try live Playwright capture first
        if (
            card_type in ("news_card", "tweet_card", "quote_card")
            and article_url
            and article_url.startswith(("http://", "https://"))
            and self._has_playwright()
        ):
            emphasis = ("yellow_highlighter", "red_circle", "spotlight_zoom")[abs(hash(article_url)) % 3]
            live_res = self._render_live_url_news_cutting(
                output_path=output_path,
                article_url=article_url,
                highlight_phrase=clean_hl,
                duration=dur,
                camera=camera,
                date_badge=clean_date,
                callout_text=callout_text,
                layout_theme=layout_theme,
                emphasis_style=emphasis,
            )
            if live_res:
                return live_res

        # 2. Prioritize custom Playwright HTML/CSS editorial cards (including typewriter chapter_card)
        if self._has_playwright():
            pw_res = self._render_via_playwright(
                output_path, card_type, clean_head, clean_src, clean_date, dur, camera, portrait_path,
                highlight_phrase=clean_hl, quote_handle=quote_handle, stat_value=stat_value,
            )
            if pw_res:
                return pw_res

        # 3. Fallback to Pillow animated proof card ONLY when Playwright is unavailable or fails
        if card_type in ("news_card", "tweet_card", "logo_card", "counter_card"):
            anim_res = self._render_animated_proof_clip(
                output_path=output_path,
                card_type=card_type,
                headline=clean_head,
                source=clean_src,
                date_badge=clean_date,
                duration=dur,
                portrait_path=portrait_path,
                highlight_phrase=clean_hl,
                quote_handle=quote_handle,
                stat_value=stat_value,
                entities=entities,
            )
            if anim_res:
                return anim_res

        # 4. High-craft Pillow + libraqm static fallback (animated via Compositor)
        png_tmp = output_path + ".card.png"
        if self._render_via_pillow(png_tmp, card_type, clean_head, clean_src, clean_date, portrait_path=portrait_path):
            ok = animate_image_to_video(
                png_tmp,
                output_path,
                duration=dur,
                width=self.width,
                height=self.height,
                fps=self.fps,
                camera=camera,
                date_badge="",
                callout_text=callout_text,
                layout_theme=layout_theme,
                add_film_grain=True,
            )
            if os.path.exists(png_tmp):
                os.remove(png_tmp)
            if ok:
                return output_path
        if os.path.exists(png_tmp):
            os.remove(png_tmp)

        # 5. Pure FFmpeg + libass fallback (guarantees Hindi shaping & chapter_card typewriter without Chromium/Pillow)
        return self._render_via_ffmpeg_ass(output_path, card_type, clean_head, clean_src, clean_date, dur)

    @staticmethod
    def _highlight_html(headline: str, highlight_phrase: str) -> str:
        """Wrap only the focused `highlight_phrase` inside `<span class='highlight'>` cleanly."""
        esc_h = _html.escape(headline)
        clean_hl = _html.escape((highlight_phrase or "").strip())
        if clean_hl and clean_hl in esc_h:
            return esc_h.replace(clean_hl, f'<span class="highlight">{clean_hl}</span>', 1)
        words = esc_h.split()
        if len(words) <= 6:
            return f'<span class="highlight">{esc_h}</span>'
        hl_part = " ".join(words[:6])
        rest = " ".join(words[6:])
        return f'<span class="highlight">{hl_part}</span> {rest}'

    def _build_html_document(
        self,
        card_type: str,
        headline: str,
        source: str,
        date_badge: str,
        portrait_b64: str = "",
        highlight_phrase: str = "",
        quote_handle: str = "",
        stat_value: str = "",
    ) -> str:
        bold_uri = _font_file_uri("NotoSansDevanagari-Bold.ttf")
        reg_uri = _font_file_uri("NotoSansDevanagari-Regular.ttf")
        baloo_uri = _font_file_uri("Baloo2-Bold.ttf")
        khand_uri = _font_file_uri("Khand-Bold.ttf")
        esc_h = _html.escape(headline)
        esc_s = _html.escape(source)
        esc_d = _html.escape(date_badge)
        focused_html = self._highlight_html(headline, highlight_phrase)

        font_css = f"""
        @font-face {{ font-family: 'NotoDeva'; src: url('{reg_uri}'); font-weight: 400; }}
        @font-face {{ font-family: 'NotoDeva'; src: url('{bold_uri}'); font-weight: 700; }}
        @font-face {{ font-family: 'BalooDual'; src: url('{baloo_uri}'); font-weight: 700; }}
        @font-face {{ font-family: 'KhandDual'; src: url('{khand_uri}'); font-weight: 700; }}
        * {{ box-sizing: border-box; margin: 0; padding: 0; letter-spacing: 0 !important;
             font-feature-settings: "kern" 1, "liga" 1, "clig" 1; text-rendering: optimizeLegibility; }}
        body {{
            width: {self.width}px; height: {self.height}px; overflow: hidden;
            font-family: 'NotoDeva', 'BalooDual', 'KhandDual', 'Noto Sans Devanagari', sans-serif;
            display: flex; align-items: center; justify-content: center;
        }}
        """

        if card_type == "chapter_card":
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{font_css}
            body {{ background: radial-gradient(circle at 50% 42%, #131c31 0%, #050811 100%); color: #f8fafc; }}
            .chap-wrap {{ width: 82%; text-align: center; padding: 64px 48px; position: relative; }}
            .chap-kicker {{ font-size: 26px; text-transform: uppercase;
                color: #f59e0b; font-weight: 700; margin-bottom: 26px; }}
            .chap-rule {{ width: 140px; height: 5px; background: linear-gradient(90deg, #f59e0b, #fbbf24);
                margin: 0 auto 38px auto; border-radius: 99px; }}
            .chap-title {{ font-size: 76px; font-weight: 700; line-height: 1.32; color: #f8fafc;
                text-shadow: 0 12px 36px rgba(0,0,0,0.65); min-height: 110px; }}
            .cursor {{ display: inline-block; width: 10px; height: 68px; background: #f59e0b;
                margin-left: 10px; vertical-align: middle; }}
            </style></head><body><div class="chap-wrap">
              <div class="chap-kicker">{esc_d or 'DOCUMENTARY CHAPTER'}</div>
              <div class="chap-rule"></div>
              <div class="chap-title"><span id="tw" data-full="{esc_h}">{esc_h}</span><span class="cursor"></span></div>
            </div></body></html>"""

        if card_type == "tweet_card":
            handle_s = _html.escape(quote_handle or f"@{re.sub(r'[^a-z0-9]', '', source.lower())[:14] or 'verified'}")
            avatar_html = (
                f'<img src="data:image/png;base64,{portrait_b64}" class="x-av"/>'
                if portrait_b64 else f'<div class="x-init">{_html.escape((source[:1] or "X").upper())}</div>'
            )
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{font_css}
            body {{ background: radial-gradient(circle at 30% 25%, #162033 0%, #070b14 100%); }}
            .x-card {{ width: 76%; padding: 56px 64px; background: #0f1419; color: #f8fafc;
                border-radius: 24px; border: 2px solid #2f3336; box-shadow: 0 36px 90px rgba(0,0,0,0.75); }}
            .x-head {{ display: flex; align-items: center; gap: 22px; margin-bottom: 30px; }}
            .x-av, .x-init {{ width: 88px; height: 88px; border-radius: 999px; object-fit: cover; }}
            .x-init {{ background: #1d9bf0; color: #fff; font-size: 40px; font-weight: 700; display: flex; align-items: center; justify-content: center; }}
            .x-name {{ font-size: 34px; font-weight: 700; display: flex; align-items: center; gap: 10px; }}
            .x-tick {{ background: #1d9bf0; color: #fff; border-radius: 999px; padding: 2px 10px; font-size: 20px; }}
            .x-handle {{ font-size: 24px; color: #71767b; margin-top: 4px; }}
            .x-body {{ font-size: 46px; line-height: 1.46; font-weight: 700; margin-bottom: 28px; }}
            .highlight {{ background: linear-gradient(104deg, rgba(250,204,21,0) 1%, rgba(250,204,21,0.42) 3%, rgba(250,204,21,0.38) 97%, rgba(250,204,21,0) 99%);
                background-size: var(--sweep-pct, 100%) 85%; background-repeat: no-repeat; padding: 2px 8px; border-radius: 6px; color: #fef08a; }}
            .x-foot {{ font-size: 24px; color: #71767b; border-top: 1px solid #2f3336; padding-top: 18px; }}
            </style></head><body><div class="x-card">
            <div class="x-head">{avatar_html}<div><div class="x-name">{esc_s} <span class="x-tick">✓</span></div><div class="x-handle">{handle_s}</div></div></div>
            <div class="x-body">{focused_html}</div>
            <div class="x-foot">{esc_d or 'Public Post'} • X / Official Statement</div>
            </div></body></html>"""

        if card_type == "news_card":
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{font_css}
            body {{ background: radial-gradient(circle at 30% 20%, #1e293b 0%, #090d16 100%); }}
            .paper {{
                width: 78%; padding: 64px 72px; background: #f8f5ec; color: #111827;
                border-radius: 12px; box-shadow: 0 32px 80px rgba(0,0,0,0.65);
                border-top: 12px solid #b91c1c; position: relative;
            }}
            .meta {{ display: flex; justify-content: space-between; font-size: 26px; font-weight: 700;
                color: #b91c1c; border-bottom: 2px solid #d6d3c9; padding-bottom: 18px; margin-bottom: 34px; text-transform: uppercase; }}
            .headline {{ font-size: 54px; line-height: 1.48; font-weight: 700; color: #0f172a; }}
            .highlight {{
                background-image: linear-gradient(104deg, rgba(250,204,21,0) 0.8%, rgba(250,204,21,0.90) 2.5%, rgba(250,204,21,0.85) 96%, rgba(250,204,21,0) 99%);
                background-repeat: no-repeat;
                background-position: 0 72%;
                background-size: var(--sweep-pct, 100%) 76%;
                -webkit-box-decoration-break: clone;
                box-decoration-break: clone;
                padding: 4px 10px; border-radius: 6px;
                animation: sweep 1.15s cubic-bezier(0.22, 1, 0.36, 1) forwards;
            }}
            @keyframes sweep {{ from {{ background-size: 0% 76%; }} to {{ background-size: 100% 76%; }} }}
            </style></head><body>
            <div class="paper">
              <div class="meta"><span>{esc_s}</span><span>{esc_d or 'VERIFIED RECORD'}</span></div>
              <div class="headline">{focused_html}</div>
            </div></body></html>"""

        if card_type == "quote_card":
            avatar_html = f'<img src="data:image/png;base64,{portrait_b64}" class="avatar"/>' if portrait_b64 else ""
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{font_css}
            body {{ background: linear-gradient(135deg, #0f172a 0%, #1e1b4b 100%); color: #f8fafc; }}
            .box {{ width: 80%; padding: 68px; border-left: 14px solid #f59e0b; background: rgba(15,23,42,0.85);
                border-radius: 16px; display: flex; gap: 48px; align-items: center; box-shadow: 0 28px 70px rgba(0,0,0,0.6); }}
            .avatar {{ width: 260px; height: 260px; border-radius: 16px; object-fit: cover; border: 4px solid #f59e0b; }}
            .qmark {{ font-size: 96px; color: #f59e0b; line-height: 0.6; margin-bottom: 18px; }}
            .quote {{ font-size: 50px; line-height: 1.45; font-weight: 700; }}
            .src {{ margin-top: 28px; font-size: 28px; color: #cbd5e1; }}
            </style></head><body><div class="box">{avatar_html}
            <div><div class="qmark">“</div><div class="quote">{esc_h}</div><div class="src">— {esc_s} {('• ' + esc_d) if esc_d else ''}</div></div>
            </div></body></html>"""

        if card_type == "phone_call_card":
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{font_css}
            body {{ background: radial-gradient(circle at 50% 40%, #1e1b4b 0%, #050811 100%); color: #f8fafc; }}
            .phone {{
                width: 470px; height: 860px; border-radius: 46px; background: #0b1220;
                border: 6px solid #334155; box-shadow: 0 36px 90px rgba(0,0,0,0.85);
                padding: 52px 34px; display: flex; flex-direction: column; justify-content: space-between; align-items: center;
                position: relative;
            }}
            .top {{ text-align: center; }}
            .tag {{ display: inline-block; background: #dc2626; color: #fff; font-size: 20px; font-weight: 700;
                padding: 8px 20px; border-radius: 999px; letter-spacing: 1px; margin-bottom: 24px; }}
            .caller {{ font-size: 42px; font-weight: 700; line-height: 1.3; margin-bottom: 12px; }}
            .sub {{ font-size: 24px; color: #94a3b8; }}
            .ring-wrap {{ position: relative; width: 220px; height: 220px; display: flex; align-items: center; justify-content: center; }}
            .pulse-ring {{
                position: absolute; width: 170px; height: 170px; border-radius: 50%;
                border: 4px solid rgba(239, 68, 68, 0.7);
                transform: scale(calc(1 + var(--pulse, 0) * 0.45));
                opacity: calc(1 - var(--pulse, 0) * 0.85);
            }}
            .avatar-circle {{
                width: 150px; height: 150px; border-radius: 50%; background: linear-gradient(135deg, #1d4ed8, #b91c1c);
                display: flex; align-items: center; justify-content: center; font-size: 46px; font-weight: 700;
                border: 4px solid #f8fafc; z-index: 2;
            }}
            .actions {{ display: flex; gap: 68px; margin-bottom: 18px; }}
            .btn {{ width: 92px; height: 92px; border-radius: 50%; display: flex; align-items: center; justify-content: center;
                font-size: 22px; font-weight: 700; color: #fff; }}
            .decline {{ background: #dc2626; }}
            .accept {{ background: #16a34a; transform: scale(calc(1 + (1 - var(--pulse, 0)) * 0.08)); }}
            </style></head><body><div class="phone">
              <div class="top">
                <div class="tag">{esc_d or 'INCOMING VIDEO CALL'}</div>
                <div class="caller">{esc_h}</div>
                <div class="sub">{esc_s}</div>
              </div>
              <div class="ring-wrap">
                <div class="pulse-ring"></div>
                <div class="avatar-circle">CBI</div>
              </div>
              <div class="actions">
                <div class="btn decline">CUT</div>
                <div class="btn accept">VIDEO</div>
              </div>
            </div></body></html>"""

        if card_type == "waveform_card":
            bars = "".join(
                f'<div class="bar" style="--i:{i}; height: calc(28px + 130px * abs(sin(var(--phase, 0.5) * 6.283 + {i * 0.45:.2f})));"></div>'
                for i in range(28)
            )
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{font_css}
            body {{ background: radial-gradient(circle at 50% 35%, #172554 0%, #060913 100%); color: #f8fafc; }}
            .panel {{ width: 82%; padding: 62px 68px; border-radius: 24px; background: rgba(15,23,42,0.92);
                border: 3px solid #38bdf8; box-shadow: 0 32px 80px rgba(0,0,0,0.75); text-align: center; }}
            .badge {{ display: inline-block; background: #0284c7; color: #fff; font-size: 24px; font-weight: 700;
                padding: 10px 26px; border-radius: 999px; margin-bottom: 24px; }}
            .title {{ font-size: 52px; font-weight: 700; line-height: 1.38; margin-bottom: 42px; color: #f8fafc; }}
            .wave {{ height: 190px; display: flex; align-items: center; justify-content: center; gap: 14px; }}
            .bar {{ width: 16px; border-radius: 999px; background: linear-gradient(180deg, #38bdf8, #f59e0b);
                min-height: 24px; transition: none; }}
            .src {{ margin-top: 28px; font-size: 26px; color: #94a3b8; }}
            </style></head><body><div class="panel">
              <div class="badge">{esc_d or 'AI VOICE CLONING'}</div>
              <div class="title">{esc_h}</div>
              <div class="wave">{bars}</div>
              <div class="src">{esc_s}</div>
            </div></body></html>"""

        if card_type == "map_card":
            return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{font_css}
            body {{ background: #091526; color: #f8fafc; position: relative; }}
            svg {{ width: 92%; height: 84%; }}
            .radar {{ transform-origin: 555px 215px; transform: scale(calc(0.8 + var(--pulse, 0.3) * 1.1)); opacity: calc(1 - var(--pulse, 0.3) * 0.75); }}
            .label {{ position: absolute; bottom: 88px; left: 96px; background: rgba(15,23,42,0.92);
                border-left: 8px solid #ef4444; padding: 24px 36px; border-radius: 10px; font-size: 42px; font-weight: 700; }}
            </style></head><body>
            <svg viewBox="0 0 1200 650">
              <defs><pattern id="g" width="40" height="40" patternUnits="userSpaceOnUse">
                <path d="M 40 0 L 0 0 0 40" fill="none" stroke="#1e3a5f" stroke-width="1"/></pattern></defs>
              <rect width="1200" height="650" fill="url(#g)"/>
              <path d="M510,95 L590,110 L655,190 L705,230 L680,320 L620,440 L575,555 L540,460 L470,350 L435,245 Z"
                    fill="#1d4ed8" fill-opacity="0.35" stroke="#60a5fa" stroke-width="4"/>
              <circle class="radar" cx="555" cy="215" r="34" fill="none" stroke="#ef4444" stroke-width="5"/>
              <circle cx="555" cy="215" r="12" fill="#ef4444"/>
            </svg>
            <div class="label">{esc_h} {('(' + esc_d + ')') if esc_d else ''}</div></body></html>"""

        # Default: bold animated stat_card
        return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{font_css}
        body {{ background: linear-gradient(145deg, #111827 0%, #1f2937 100%); color: #f9fafb; }}
        .stat {{ width: 78%; padding: 72px; border: 3px solid #f59e0b; border-radius: 24px; text-align: center;
            background: rgba(17,24,39,0.92); box-shadow: 0 30px 75px rgba(0,0,0,0.65); position: relative; overflow: hidden; }}
        .bar {{ position: absolute; top: 0; left: 0; height: 10px; width: var(--sweep-pct, 100%); background: linear-gradient(90deg, #f59e0b, #ef4444); }}
        .badge {{ display: inline-block; background: #f59e0b; color: #111827; font-weight: 700; font-size: 28px;
            padding: 10px 28px; border-radius: 999px; margin-bottom: 32px; }}
        .val {{ font-size: 62px; line-height: 1.38; font-weight: 700; }}
        </style></head><body><div class="stat">
        <div class="bar"></div>
        <div class="badge">{esc_d or esc_s}</div><div class="val">{esc_h}</div>
        </div></body></html>"""

    @staticmethod
    def _draw_entity_emblem(draw, entity: str, cx: int, cy: int, radius: int) -> None:
        """Draw crisp vector brand/institution emblem matched to spoken entity (V1/V2 aesthetic)."""
        low = (entity or "").lower()
        if "youtube" in low:
            draw.rounded_rectangle([cx - radius, cy - int(radius * 0.7), cx + radius, cy + int(radius * 0.7)], radius=22, fill="#DC2626")
            pts = [(cx - int(radius * 0.28), cy - int(radius * 0.36)), (cx - int(radius * 0.28), cy + int(radius * 0.36)), (cx + int(radius * 0.42), cy)]
            draw.polygon(pts, fill="#FFFFFF")
        elif "claude" in low or "anthropic" in low:
            draw.rounded_rectangle([cx - radius, cy - radius, cx + radius, cy + radius], radius=24, fill="#1E1B18")
            for ang in range(0, 360, 45):
                rad = math.radians(ang)
                x2, y2 = cx + int(math.cos(rad) * radius * 0.62), cy + int(math.sin(rad) * radius * 0.62)
                draw.line([(cx, cy), (x2, y2)], fill="#D97757", width=max(5, radius // 8))
        elif "github" in low:
            draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill="#111827", outline="#334155", width=4)
            draw.ellipse([cx - int(radius * 0.42), cy - int(radius * 0.28), cx + int(radius * 0.42), cy + int(radius * 0.48)], fill="#F8FAFC")
        elif "upi" in low or "npci" in low:
            draw.rounded_rectangle([cx - radius, cy - radius, cx + radius, cy + radius], radius=24, fill="#0F172A", outline="#38BDF8", width=4)
            p1 = [(cx - 18, cy - 26), (cx + 22, cy), (cx - 18, cy + 26), (cx - 4, cy)]
            p2 = [(cx + 2, cy - 26), (cx + 42, cy), (cx + 2, cy + 26), (cx + 16, cy)]
            draw.polygon(p1, fill="#F97316")
            draw.polygon(p2, fill="#16A34A")
        elif "supreme" in low or "court" in low or "rbi" in low or "bank" in low:
            draw.rounded_rectangle([cx - radius, cy - radius, cx + radius, cy + radius], radius=24, fill="#1E293B", outline="#F59E0B", width=4)
            draw.polygon([(cx, cy - int(radius * 0.6)), (cx - int(radius * 0.55), cy - int(radius * 0.25)), (cx + int(radius * 0.55), cy - int(radius * 0.25))], fill="#F59E0B")
            for dx in (-int(radius * 0.34), 0, int(radius * 0.34)):
                draw.rectangle([cx + dx - 7, cy - int(radius * 0.20), cx + dx + 7, cy + int(radius * 0.38)], fill="#F8FAFC")
            draw.rectangle([cx - int(radius * 0.55), cy + int(radius * 0.40), cx + int(radius * 0.55), cy + int(radius * 0.54)], fill="#F59E0B")
        else:
            draw.rounded_rectangle([cx - radius, cy - radius, cx + radius, cy + radius], radius=24, fill="#1D4ED8")
            font_p = resolve_devanagari_font("Baloo2-Bold.ttf")
            if font_p:
                from PIL import ImageFont
                ef = ImageFont.truetype(font_p, max(28, int(radius * 0.9)))
                ch = (entity.strip()[:2] or "AI").upper()
                draw.text((cx, cy), ch, font=ef, fill="#FFFFFF", anchor="mm")

    @staticmethod
    def _compute_focused_highlight_rects(
        lines: List[str],
        highlight_phrase: str,
        x_start: int,
        y_start: int,
        line_step: int,
        font,
        use_raqm: bool,
        lang_tag: str,
    ) -> List[Tuple[int, int, int, int]]:
        """Locate exact bounding boxes of ONLY the focused `highlight_phrase` tokens across wrapped lines."""
        hl_tokens = [re.sub(r"[^\w\u0900-\u097F₹%]+", "", t).lower() for t in (highlight_phrase or "").split() if t.strip()]
        hl_tokens = [t for t in hl_tokens if t]

        def _measure_w(txt: str) -> float:
            if not txt:
                return 0.0
            try:
                return float(font.getlength(txt, language=lang_tag)) if use_raqm else float(font.getlength(txt))
            except Exception:
                return float(font.getlength(txt))

        flat_words: List[Tuple[int, str, float, float, int]] = []
        for l_idx, ln in enumerate(lines):
            y_ln = y_start + l_idx * line_step
            words = ln.split(" ")
            for wi, w in enumerate(words):
                prefix = " ".join(words[:wi]) + (" " if wi else "")
                wx0 = x_start + _measure_w(prefix)
                wx1 = wx0 + _measure_w(w)
                flat_words.append((l_idx, w, wx0, wx1, y_ln))

        if not flat_words:
            return []

        start_wi, end_wi = 0, min(len(flat_words) - 1, 5)
        if hl_tokens:
            norm_flat = [re.sub(r"[^\w\u0900-\u097F₹%]+", "", w[1]).lower() for w in flat_words]
            best_score, best_span = 0, (start_wi, end_wi)
            win = min(len(norm_flat), max(1, len(hl_tokens)))
            for i in range(len(norm_flat) - win + 1):
                sub = norm_flat[i:i + win]
                score = sum(1 for tok in hl_tokens if tok in sub)
                if score > best_score:
                    best_score = score
                    best_span = (i, min(len(norm_flat) - 1, i + win - 1))
            if best_score > 0:
                start_wi, end_wi = best_span

        # Group highlighted word spans by line so multi-line focus highlights sweep sequentially!
        per_line: Dict[int, List[Tuple[float, float, int]]] = {}
        bbox_sample = font.getbbox("आA")
        h_box = max(28, (bbox_sample[3] - bbox_sample[1]) + 10)
        for idx in range(start_wi, end_wi + 1):
            l_idx, _, wx0, wx1, y_ln = flat_words[idx]
            per_line.setdefault(l_idx, []).append((wx0, wx1, y_ln))

        rects: List[Tuple[int, int, int, int]] = []
        for l_idx in sorted(per_line):
            items = per_line[l_idx]
            rx0 = int(min(it[0] for it in items) - 8)
            rx1 = int(max(it[1] for it in items) + 8)
            ry0 = int(items[0][2] - 4)
            ry1 = int(ry0 + h_box)
            rects.append((rx0, ry0, rx1, ry1))
        return rects

    def _render_animated_proof_clip(
        self,
        output_path: str,
        card_type: str,
        headline: str,
        source: str,
        date_badge: str,
        duration: float,
        portrait_path: Optional[str] = None,
        highlight_phrase: str = "",
        quote_handle: str = "",
        stat_value: str = "",
        entities: Optional[List[str]] = None,
    ) -> Optional[str]:
        """Python-to-FFmpeg studio renderer with focused highlighter sweep, readability hold, and post-highlight zoom."""
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError:
            return None

        font_path = resolve_devanagari_font("Baloo2-Bold.ttf") or resolve_devanagari_font("Khand-Bold.ttf")
        if not font_path:
            return None
        use_raqm = check_raqm_support()
        kw = {"layout_engine": ImageFont.Layout.RAQM} if use_raqm else {}
        lang_tag = "hi" if contains_devanagari(headline + source) else "en"

        w, h, fps = self.width, self.height, self.fps
        total_frames = max(25, int(round(duration * fps)))
        px, py = int(w * 0.10), int(h * 0.16)
        cw, ch = w - 2 * px, h - 2 * py

        title_sz = max(38, h // 21)
        meta_sz = max(24, h // 38)
        hero_sz = max(72, h // 10)
        title_f = ImageFont.truetype(font_path, title_sz, **kw)
        meta_f = ImageFont.truetype(font_path, meta_sz, **kw)
        hero_f = ImageFont.truetype(font_path, hero_sz, **kw)

        # Build static backdrop canvas BEFORE drawing highlighted/animated text so marker blends behind text cleanly!
        if card_type == "tweet_card":
            bg_col, card_col, border_col, fg_col, muted_col = "#070B14", "#0F1419", "#2F3336", "#F8FAFC", "#8B98A5"
            hl_fill = (250, 204, 21, 95)
        elif card_type == "logo_card":
            bg_col, card_col, border_col, fg_col, muted_col = "#EAE5DA", "#FFFFFF", "#D6D0C4", "#111827", "#6B7280"
            hl_fill = (253, 224, 71, 210)
        elif card_type == "counter_card":
            bg_col, card_col, border_col, fg_col, muted_col = "#0E0E10", "#18181B", "#27272A", "#F8FAFC", "#A1A1AA"
            hl_fill = (16, 185, 129, 95)
        else:  # news_card (Dhruv Rathee cream paper cutting)
            bg_col, card_col, border_col, fg_col, muted_col = "#0B1220", "#F8F5EC", "#B91C1C", "#0F172A", "#B91C1C"
            hl_fill = (253, 224, 71, 225)

        bg_base = Image.new("RGB", (w, h), bg_col)
        d_bg = ImageDraw.Draw(bg_base)
        d_bg.rounded_rectangle([px, py, px + cw, py + ch], radius=24, fill=card_col, outline=border_col, width=5)

        rects: List[Tuple[int, int, int, int]] = []
        lines: List[str] = []
        text_x = px + 64
        text_y = py + 150
        line_step = int(title_sz * 1.48)

        if card_type == "tweet_card":
            av_x, av_y, av_sz = px + 64, py + 48, 86
            pasted = False
            if portrait_path and os.path.exists(portrait_path):
                try:
                    import io
                    with open(portrait_path, "rb") as pf:
                        p_bytes = pf.read()
                    av = Image.open(io.BytesIO(p_bytes)).convert("RGBA").resize((av_sz, av_sz))
                    mask = Image.new("L", (av_sz, av_sz), 0)
                    ImageDraw.Draw(mask).ellipse([0, 0, av_sz, av_sz], fill=255)
                    bg_base.paste(av.convert("RGB"), (av_x, av_y), mask)
                    pasted = True
                except Exception:
                    pass
            if not pasted:
                d_bg.ellipse([av_x, av_y, av_x + av_sz, av_y + av_sz], fill="#1D9BF0")
                d_bg.text((av_x + av_sz // 2, av_y + av_sz // 2), (source[:1] or "X").upper(), font=title_f, fill="#FFFFFF", anchor="mm")
            d_bg.text((av_x + av_sz + 24, av_y + 8), f"{source}  ✓", font=meta_f, fill="#F8FAFC")
            handle_str = quote_handle or f"@{re.sub(r'[^a-z0-9]', '', source.lower())[:14] or 'verified'}"
            d_bg.text((av_x + av_sz + 24, av_y + 46), handle_str, font=meta_f, fill="#1D9BF0")
            d_bg.line([(px + 64, py + ch - 88), (px + cw - 64, py + ch - 88)], fill="#2F3336", width=2)
            d_bg.text((px + 64, py + ch - 68), f"{date_badge or 'Verified Record'}  •  X Post", font=meta_f, fill=muted_col)
            text_y = py + 178
            lines = wrap_indic_text(headline, max_graphemes=32, max_lines=4)[:4]
            rects = self._compute_focused_highlight_rects(lines, highlight_phrase, text_x, text_y, line_step, title_f, use_raqm, lang_tag)
        elif card_type == "news_card":
            d_bg.rectangle([px, py, px + cw, py + 16], fill="#B91C1C")
            d_bg.text((px + 64, py + 48), source.upper(), font=meta_f, fill="#B91C1C")
            d_bg.text((px + cw - 64, py + 48), date_badge or "ARCHIVE RECORD", font=meta_f, fill="#64748B", anchor="ra")
            d_bg.line([(px + 64, py + 106), (px + cw - 64, py + 106)], fill="#D6D3C9", width=3)
            lines = wrap_indic_text(headline, max_graphemes=32, max_lines=4)[:4]
            rects = self._compute_focused_highlight_rects(lines, highlight_phrase, text_x, text_y, line_step, title_f, use_raqm, lang_tag)
        elif card_type == "logo_card":
            ent = (entities[0] if entities else "") or source or headline
            d_bg.rounded_rectangle([px + 56, py + 44, px + 260, py + 92], radius=22, fill="#111827")
            d_bg.text((px + 158, py + 68), date_badge or "TOPIC", font=meta_f, fill="#FFFFFF", anchor="mm")
            self._draw_entity_emblem(d_bg, ent, px + cw // 2, py + int(ch * 0.34), radius=min(96, ch // 6))
            d_bg.text((px + cw // 2, py + int(ch * 0.56)), ent[:32], font=title_f, fill=fg_col, anchor="mm")
            sub_lines = wrap_indic_text(headline, max_graphemes=36, max_lines=2)[:2]
            sy = py + int(ch * 0.66)
            for sln in sub_lines:
                d_bg.text((px + cw // 2, sy), sln, font=meta_f, fill=muted_col, anchor="mm")
                sy += int(meta_sz * 1.45)
        elif card_type == "counter_card":
            d_bg.rounded_rectangle([px + 56, py + 44, px + 300, py + 92], radius=22, fill="#27272A")
            d_bg.text((px + 178, py + 68), (date_badge or "KEY STAT")[:16], font=meta_f, fill="#34D399", anchor="mm")
            sub_lines = wrap_indic_text(headline, max_graphemes=36, max_lines=2)[:2]
            sy = py + int(ch * 0.72)
            for sln in sub_lines:
                d_bg.text((px + cw // 2, sy), sln, font=meta_f, fill=muted_col, anchor="mm")
                sy += int(meta_sz * 1.45)

        # Target focal point for subtle post-highlight zoom (center of focused highlight box)
        if rects:
            fc_x = sum((r[0] + r[2]) * 0.5 for r in rects) / len(rects)
            fc_y = sum((r[1] + r[3]) * 0.5 for r in rects) / len(rects)
        else:
            fc_x, fc_y = w * 0.5, h * 0.5

        num_match = re.search(r"(\d[\d,]*(?:\.\d+)?)", stat_value or headline)
        try:
            stat_target = float(num_match.group(1).replace(",", "")) if num_match else 100.0
        except ValueError:
            stat_target = 100.0
        stat_template = stat_value or (num_match.group(0) if num_match else "100%")

        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
            "-vf", "vignette=PI/6:mode=backward,noise=alls=3:allf=t,format=yuv420p",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "21",
            "-pix_fmt", "yuv420p", "-t", f"{duration:.3f}",
            output_path,
        ]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for f_i in range(total_frames):
                p = f_i / max(1, total_frames - 1)
                frame = bg_base.copy()

                if card_type in ("news_card", "tweet_card"):
                    # Stage 1 (0..0.14): Read establish | Stage 2 (0.14..0.58): Smooth highlight | Stage 3 (0.58..1.0): Hold & Zoom
                    hl_p = max(0.0, min(1.0, (p - 0.14) / 0.44))
                    if hl_p > 0 and rects:
                        ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
                        od = ImageDraw.Draw(ov)
                        total_span = sum(max(1, r[2] - r[0]) for r in rects)
                        budget = hl_p * total_span
                        for rx0, ry0, rx1, ry1 in rects:
                            if budget <= 0:
                                break
                            seg_w = max(1, rx1 - rx0)
                            draw_w = min(seg_w, int(round(budget)))
                            od.rounded_rectangle([rx0, ry0, rx0 + draw_w, ry1], radius=8, fill=hl_fill)
                            budget -= seg_w
                        frame = Image.alpha_composite(frame.convert("RGBA"), ov).convert("RGB")

                    fd = ImageDraw.Draw(frame)
                    for l_idx, ln in enumerate(lines):
                        fd.text((text_x, text_y + l_idx * line_step), ln, font=title_f, fill=fg_col)

                    # Gentle zoom AFTER highlighter completes (`0.58..1.00`) so highlighted words become bigger & clearer
                    zoom_p = max(0.0, (p - 0.58) / 0.42)
                    zoom = 1.0 + 0.075 * (1.0 - (1.0 - zoom_p) ** 2)
                elif card_type == "logo_card":
                    fd = ImageDraw.Draw(frame)
                    bar_x0, bar_x1, bar_y = px + 64, px + cw - 64, py + ch - 48
                    fd.rounded_rectangle([bar_x0, bar_y, bar_x1, bar_y + 8], radius=4, fill="#E5E7EB")
                    fd.rounded_rectangle([bar_x0, bar_y, bar_x0 + int((bar_x1 - bar_x0) * p), bar_y + 8], radius=4, fill="#DC2626")
                    zoom = 1.0 + 0.03 * p
                else:  # counter_card
                    fd = ImageDraw.Draw(frame)
                    cnt_p = min(1.0, p / 0.65)
                    eased_cnt = 1.0 - (1.0 - cnt_p) ** 3
                    cur_v = stat_target * eased_cnt
                    cur_str = f"{cur_v:,.1f}" if "." in (num_match.group(1) if num_match else "") else f"{int(round(cur_v)):,}"
                    disp_stat = re.sub(r"[\d,.]+", cur_str, stat_template, count=1) if num_match else stat_template
                    fd.text((px + cw // 2, py + int(ch * 0.42)), disp_stat, font=hero_f, fill="#34D399", anchor="mm")
                    # Segmented multi-color progress bar (V2 style)
                    seg_cols = ("#34D399", "#38BDF8", "#FACC15", "#F97316", "#A78BFA")
                    bx0, bw_tot, by = px + 96, cw - 192, py + int(ch * 0.58)
                    fill_w = int(bw_tot * eased_cnt)
                    seg_w = max(12, bw_tot // len(seg_cols))
                    for si, scol in enumerate(seg_cols):
                        sx0 = bx0 + si * seg_w
                        sx1 = min(bx0 + fill_w, sx0 + seg_w - 6)
                        if sx1 > sx0:
                            fd.rounded_rectangle([sx0, by, sx1, by + 14], radius=6, fill=scol)
                    zoom = 1.0 + 0.03 * p

                if zoom > 1.001:
                    crop_w = w / zoom
                    crop_h = h / zoom
                    cx = max(crop_w * 0.5, min(w - crop_w * 0.5, fc_x * 0.65 + w * 0.5 * 0.35))
                    cy = max(crop_h * 0.5, min(h - crop_h * 0.5, fc_y * 0.65 + h * 0.5 * 0.35))
                    frame = frame.crop((cx - crop_w * 0.5, cy - crop_h * 0.5, cx + crop_w * 0.5, cy + crop_h * 0.5)).resize(
                        (w, h), Image.Resampling.BILINEAR
                    )

                proc.stdin.write(frame.tobytes())

            proc.stdin.close()
            proc.communicate(timeout=180)
            return output_path if (proc.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 4000) else None
        except Exception as e:
            logger.debug(f"Animated proof card pipe fallback: {e}")
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            proc.kill()
            return None

    def _render_live_url_news_cutting(
        self,
        output_path: str,
        article_url: str,
        highlight_phrase: str,
        duration: float,
        camera: str = "push_in",
        date_badge: str = "",
        callout_text: str = "",
        layout_theme: str = "dark_navy",
        emphasis_style: str = "yellow_highlighter",
    ) -> Optional[str]:
        """Open real publisher/social URL via Playwright Chromium, hide overlays/paywalls, crop target content,
        and animate dynamic emphasis (yellow highlighter, red circle, or dark spotlight zoom)."""
        png_tmp = output_path + ".live_news.png"
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                context = browser.new_context(
                    viewport={"width": 1280, "height": 900},
                    device_scale_factor=2,
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
                    ),
                )
                page = context.new_page()
                resp = page.goto(article_url, wait_until="domcontentloaded", timeout=15000)
                if resp is not None and resp.status >= 400:
                    browser.close()
                    return None

                if "news.google.com" in (page.url or ""):
                    try:
                        page.wait_for_url(lambda u: "news.google.com" not in u, timeout=9000)
                        page.wait_for_load_state("domcontentloaded", timeout=8000)
                    except Exception:
                        pass
                try:
                    page.wait_for_load_state("networkidle", timeout=4000)
                except Exception:
                    pass
                page.wait_for_timeout(800)

                title_low = (page.title() or "").lower()
                blocked_markers = ("403 forbidden", "access denied", "attention required", "just a moment", "robot check")
                if "news.google.com" in (page.url or "") or any(bm in title_low for bm in blocked_markers):
                    browser.close()
                    return None

                # Hide cookie banners, notification modals, sticky ads, and paywall overlays + locate article/social crop
                layout_info = page.evaluate(
                    """([phrase, empStyle]) => {
                        const hlCss = empStyle === 'red_circle'
                            ? 'border: 4px solid #dc2626; border-radius: 999px; padding: 2px 10px; box-shadow: 0 0 0 calc(var(--hl-pct, 0%) * 0.03) rgba(220,38,38,0.22);'
                            : empStyle === 'spotlight_zoom'
                            ? 'background: rgba(15,23,42,0.9); color: #fef08a !important; padding: 4px 10px; border-radius: 6px; box-shadow: 0 0 0 9999px rgba(5,8,17,0.52); position: relative; z-index: 99;'
                            : 'background-image: linear-gradient(104deg, rgba(250,204,21,0) 1%, rgba(250,204,21,0.85) 3%, rgba(250,204,21,0.82) 96%, rgba(250,204,21,0) 99%); background-repeat: no-repeat; background-size: var(--hl-pct, 0%) 90%; padding: 2px 6px; border-radius: 4px;';
                        const style = document.createElement('style');
                        style.textContent = `
                            [class*="cookie"], [id*="cookie"], [class*="consent"], [id*="consent"],
                            [class*="paywall"], [id*="paywall"], [class*="subscribe"], [id*="subscribe"],
                            [class*="modal"], [id*="modal"], [class*="popup"], [id*="popup"],
                            [class*="overlay"], [class*="sticky"], [class*="notification"],
                            [class*="ad-"], [id*="ad-"], [class*="ads-"], .ad-container,
                            iframe[src*="doubleclick"], iframe[src*="googlesyndication"],
                            .fc-consent-root, #onetrust-consent-sdk, .tp-modal, .tp-backdrop {
                                display: none !important; visibility: hidden !important; opacity: 0 !important;
                            }
                            html, body { overflow: auto !important; position: static !important; background: #fff !important; }
                            .__doc_hl_target { ${hlCss} }
                        `;
                        document.head.appendChild(style);

                        const h1 = document.querySelector('h1, [data-testid="tweetText"], article h2, article p');
                        if (!h1) return null;
                        const h1Text = (h1.innerText || '').trim();
                        if (h1Text.length < 12) return null;

                        const header = document.querySelector('header, nav, [class*="masthead"], [class*="brand"]');
                        const dateEl = document.querySelector('time, [datetime], [class*="date"], [class*="publish"]');
                        const paragraphs = Array.from(document.querySelectorAll('article p, main p, p')).filter(el => {
                            const txt = (el.innerText || '').trim();
                            return txt.length >= 60 && el.getBoundingClientRect().top > h1.getBoundingClientRect().top;
                        });
                        const leadP = paragraphs.length ? paragraphs[0] : null;

                        const searchPhrase = (phrase || '').trim();
                        let highlighted = false;
                        for (const cand of [h1, leadP].filter(Boolean)) {
                            const raw = cand.textContent || '';
                            if (searchPhrase && searchPhrase.length >= 6 && raw.toLowerCase().includes(searchPhrase.toLowerCase())) {
                                const idx = raw.toLowerCase().indexOf(searchPhrase.toLowerCase());
                                const exact = raw.slice(idx, idx + searchPhrase.length);
                                cand.innerHTML = cand.innerHTML.replace(exact, `<span class="__doc_hl_target">${exact}</span>`);
                                highlighted = true;
                                break;
                            }
                        }
                        if (!highlighted) {
                            h1.innerHTML = `<span class="__doc_hl_target">${h1.innerHTML}</span>`;
                        }

                        const rects = [h1.getBoundingClientRect()];
                        if (header) {
                            const hr = header.getBoundingClientRect();
                            if (hr.height > 20 && hr.height < 220 && hr.top >= 0 && hr.top < h1.getBoundingClientRect().top) {
                                rects.push(hr);
                            }
                        }
                        if (dateEl) {
                            const dr = dateEl.getBoundingClientRect();
                            if (dr.height > 8 && dr.height < 120) rects.push(dr);
                        }
                        if (leadP) rects.push(leadP.getBoundingClientRect());

                        const minX = Math.max(0, Math.floor(Math.min(...rects.map(r => r.left)) - 36));
                        const minY = Math.max(0, Math.floor(Math.min(...rects.map(r => r.top)) - 28));
                        const maxX = Math.min(1280, Math.ceil(Math.max(...rects.map(r => r.right)) + 36));
                        const maxY = Math.min(900, Math.ceil(Math.max(...rects.map(r => r.bottom)) + 36));
                        const cw = Math.max(640, maxX - minX);
                        const ch = Math.max(320, Math.min(760, maxY - minY));
                        return { x: minX, y: minY, width: cw, height: ch };
                    }""",
                    [highlight_phrase or "", emphasis_style],
                )
                if not layout_info:
                    browser.close()
                    return None

                clip = {
                    "x": max(0, int(layout_info["x"])),
                    "y": max(0, int(layout_info["y"])),
                    "width": max(480, int(layout_info["width"])),
                    "height": max(260, int(layout_info["height"])),
                }
                anim_sec = min(1.25, max(0.65, duration * 0.35))
                n_frames = max(12, int(round(anim_sec * self.fps)))
                with tempfile.TemporaryDirectory() as frame_dir:
                    for f_idx in range(n_frames):
                        t_norm = f_idx / max(1, n_frames - 1)
                        pct = round((1.0 - (1.0 - t_norm) ** 2.0) * 100.0, 2)
                        page.evaluate(f"document.documentElement.style.setProperty('--hl-pct', '{pct}%');")
                        page.screenshot(path=os.path.join(frame_dir, f"frame_{f_idx:04d}.png"), clip=clip)

                    last_frame = os.path.join(frame_dir, f"frame_{n_frames - 1:04d}.png")
                    head_mp4 = output_path + ".live_head.mp4"
                    tail_mp4 = output_path + ".live_tail.mp4"
                    rem_dur = max(0.0, duration - (n_frames / float(self.fps)))
                    vf_fit = (
                        f"scale={self.width}:{self.height}:force_original_aspect_ratio=decrease,"
                        f"pad={self.width}:{self.height}:(ow-iw)/2:(oh-ih)/2:color=#0f172a,format=yuv420p"
                    )
                    res_h = subprocess.run(
                        [
                            "ffmpeg", "-y", "-loglevel", "error",
                            "-framerate", str(self.fps),
                            "-i", os.path.join(frame_dir, "frame_%04d.png"),
                            "-vf", vf_fit,
                            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20",
                            "-pix_fmt", "yuv420p", "-color_range", "tv",
                            head_mp4,
                        ],
                        capture_output=True,
                    )
                    if res_h.returncode == 0 and os.path.exists(head_mp4):
                        if rem_dur >= 0.35 and animate_image_to_video(
                            last_frame, tail_mp4, duration=rem_dur, width=self.width, height=self.height,
                            fps=self.fps, camera=camera, date_badge=date_badge,
                            callout_text=callout_text, layout_theme=layout_theme, add_film_grain=True,
                        ):
                            res_c = subprocess.run(
                                [
                                    "ffmpeg", "-y", "-loglevel", "error",
                                    "-i", head_mp4, "-i", tail_mp4,
                                    "-filter_complex", f"[0:v][1:v]concat=n=2:v=1:a=0,fps={self.fps},format=yuv420p[v]",
                                    "-map", "[v]", "-t", f"{duration:.3f}",
                                    "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p",
                                    output_path,
                                ],
                                capture_output=True,
                            )
                            for tmpf in (head_mp4, tail_mp4):
                                if os.path.exists(tmpf):
                                    os.remove(tmpf)
                            if res_c.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 5000:
                                browser.close()
                                return output_path
                        else:
                            os.replace(head_mp4, output_path)
                            browser.close()
                            return output_path if os.path.exists(output_path) and os.path.getsize(output_path) > 5000 else None
                    page.screenshot(path=png_tmp, clip=clip)
                browser.close()
                if os.path.exists(png_tmp) and os.path.getsize(png_tmp) > 5000:
                    ok = animate_image_to_video(
                        png_tmp, output_path, duration=duration, width=self.width, height=self.height,
                        fps=self.fps, camera=camera, date_badge=date_badge,
                        callout_text=callout_text, layout_theme=layout_theme, add_film_grain=True,
                    )
                    os.remove(png_tmp)
                    if ok:
                        return output_path
        except Exception as e:
            logger.debug(f"Live Playwright news cutting fallback triggered for {article_url}: {e}")
        if os.path.exists(png_tmp):
            os.remove(png_tmp)
        return None

    def _render_via_playwright(
        self,
        output_path: str,
        card_type: str,
        headline: str,
        source: str,
        date_badge: str,
        duration: float,
        camera: str,
        portrait_path: Optional[str],
        highlight_phrase: str = "",
        quote_handle: str = "",
        stat_value: str = "",
    ) -> Optional[str]:
        import base64
        portrait_b64 = ""
        if portrait_path and os.path.exists(portrait_path):
            try:
                with open(portrait_path, "rb") as f:
                    img_bytes = f.read()
                try:
                    from rembg import remove
                    img_bytes = remove(img_bytes)
                except Exception:
                    pass
                portrait_b64 = base64.b64encode(img_bytes).decode("ascii")
            except Exception:
                pass

        html_doc = self._build_html_document(
            card_type,
            headline,
            source,
            date_badge,
            portrait_b64,
            highlight_phrase=highlight_phrase,
            quote_handle=quote_handle,
            stat_value=stat_value,
        )
        png_tmp = output_path + ".pw.png"
        html_tmp = output_path + ".pw.html"
        try:
            with open(html_tmp, "w", encoding="utf-8") as hf:
                hf.write(html_doc)
            from playwright.sync_api import sync_playwright
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page(viewport={"width": self.width, "height": self.height})
                page.goto(f"file://{os.path.abspath(html_tmp)}", wait_until="load")

                # Live animated Playwright motion graphics across card types
                if card_type == "chapter_card":
                    type_sec = min(1.8, max(0.8, duration * 0.62))
                    n_frames = max(12, int(round(type_sec * self.fps)))
                    with tempfile.TemporaryDirectory() as frame_dir:
                        for f_idx in range(n_frames):
                            t_norm = f_idx / max(1, n_frames - 1)
                            blink = "1" if (f_idx % 8) < 5 else "0"
                            page.evaluate(
                                """([ratio, curOpacity]) => {
                                    const el = document.getElementById('tw');
                                    if (!el) return;
                                    const full = el.getAttribute('data-full') || '';
                                    const chars = (typeof Intl !== 'undefined' && Intl.Segmenter)
                                        ? Array.from(new Intl.Segmenter('hi', { granularity: 'grapheme' }).segment(full), s => s.segment)
                                        : Array.from(full);
                                    const take = Math.max(1, Math.round(chars.length * ratio));
                                    el.textContent = chars.slice(0, take).join('');
                                    const cur = document.querySelector('.cursor');
                                    if (cur) cur.style.opacity = ratio >= 0.99 ? '0' : curOpacity;
                                }""",
                                [t_norm, blink],
                            )
                            page.screenshot(path=os.path.join(frame_dir, f"frame_{f_idx:04d}.png"))

                        last_frame = os.path.join(frame_dir, f"frame_{n_frames - 1:04d}.png")
                        head_mp4 = output_path + ".tw_head.mp4"
                        tail_mp4 = output_path + ".tw_tail.mp4"
                        rem_dur = max(0.0, duration - (n_frames / float(self.fps)))
                        head_cmd = [
                            "ffmpeg", "-y", "-loglevel", "error",
                            "-framerate", str(self.fps),
                            "-i", os.path.join(frame_dir, "frame_%04d.png"),
                            "-vf", "vignette=PI/5:mode=backward,format=yuv420p",
                            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20",
                            "-pix_fmt", "yuv420p", "-color_range", "tv",
                            head_mp4,
                        ]
                        res_h = subprocess.run(head_cmd, capture_output=True)
                        ok_tw = False
                        if res_h.returncode == 0 and os.path.exists(head_mp4):
                            if rem_dur >= 0.25:
                                res_t = subprocess.run(
                                    [
                                        "ffmpeg", "-y", "-loglevel", "error",
                                        "-loop", "1", "-t", f"{rem_dur:.3f}", "-i", last_frame,
                                        "-vf", f"vignette=PI/5:mode=backward,fps={self.fps},format=yuv420p",
                                        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p",
                                        tail_mp4,
                                    ],
                                    capture_output=True,
                                )
                                if res_t.returncode == 0 and os.path.exists(tail_mp4):
                                    res_c = subprocess.run(
                                        [
                                            "ffmpeg", "-y", "-loglevel", "error",
                                            "-i", head_mp4, "-i", tail_mp4,
                                            "-filter_complex", f"[0:v][1:v]concat=n=2:v=1:a=0,fps={self.fps},format=yuv420p[v]",
                                            "-map", "[v]", "-t", f"{duration:.3f}",
                                            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20", "-pix_fmt", "yuv420p",
                                            output_path,
                                        ],
                                        capture_output=True,
                                    )
                                    ok_tw = (res_c.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 4000)
                                for tmpf in (head_mp4, tail_mp4):
                                    if os.path.exists(tmpf):
                                        os.remove(tmpf)
                            else:
                                os.replace(head_mp4, output_path)
                                ok_tw = os.path.exists(output_path) and os.path.getsize(output_path) > 4000
                        if ok_tw:
                            browser.close()
                            return output_path
                        page.screenshot(path=png_tmp)
                        browser.close()
                elif card_type in ("news_card", "stat_card", "phone_call_card", "waveform_card", "map_card"):
                    is_loop = card_type in ("phone_call_card", "waveform_card", "map_card")
                    anim_sec = 1.2 if is_loop else min(1.2, max(0.6, duration * 0.4))
                    n_frames = max(12, int(round(anim_sec * self.fps)))
                    with tempfile.TemporaryDirectory() as frame_dir:
                        page.add_style_tag(content=".highlight { animation: none !important; }")
                        for f_idx in range(n_frames):
                            t_norm = f_idx / max(1, n_frames - 1)
                            eased = 1.0 - (1.0 - t_norm) ** 2.2
                            pct = round(eased * 100.0, 2)
                            page.evaluate(
                                f"document.documentElement.style.setProperty('--sweep-pct', '{pct}%');"
                                f"document.documentElement.style.setProperty('--pulse', '{t_norm:.3f}');"
                                f"document.documentElement.style.setProperty('--phase', '{t_norm:.3f}');"
                            )
                            page.screenshot(path=os.path.join(frame_dir, f"frame_{f_idx:04d}.png"))

                        last_frame = os.path.join(frame_dir, f"frame_{n_frames - 1:04d}.png")
                        head_mp4 = output_path + ".sweep_head.mp4"
                        tail_mp4 = output_path + ".sweep_tail.mp4"
                        rem_dur = max(0.0, duration - (n_frames / float(self.fps)))

                        head_cmd = [
                            "ffmpeg", "-y", "-loglevel", "error",
                            "-framerate", str(self.fps),
                            "-i", os.path.join(frame_dir, "frame_%04d.png"),
                            "-vf", "vignette=PI/5:mode=backward,noise=alls=4:allf=t,format=yuv420p",
                            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22",
                            "-pix_fmt", "yuv420p", "-color_range", "tv",
                            head_mp4,
                        ]
                        res_h = subprocess.run(head_cmd, capture_output=True)
                        ok_anim = False
                        if res_h.returncode == 0 and os.path.exists(head_mp4):
                            if is_loop:
                                res_l = subprocess.run(
                                    [
                                        "ffmpeg", "-y", "-loglevel", "error",
                                        "-stream_loop", "-1", "-i", head_mp4,
                                        "-t", f"{duration:.3f}",
                                        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22",
                                        "-pix_fmt", "yuv420p", "-color_range", "tv",
                                        output_path,
                                    ],
                                    capture_output=True,
                                )
                                if os.path.exists(head_mp4):
                                    os.remove(head_mp4)
                                ok_anim = (res_l.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 5000)
                            elif rem_dur >= 0.4 and animate_image_to_video(
                                last_frame, tail_mp4, duration=rem_dur, width=self.width, height=self.height,
                                fps=self.fps, camera=camera, add_film_grain=True,
                            ):
                                res_c = subprocess.run(
                                    [
                                        "ffmpeg", "-y", "-loglevel", "error",
                                        "-i", head_mp4, "-i", tail_mp4,
                                        "-filter_complex", f"[0:v][1:v]concat=n=2:v=1:a=0,fps={self.fps},format=yuv420p[v]",
                                        "-map", "[v]", "-t", f"{duration:.3f}",
                                        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22", "-pix_fmt", "yuv420p", "-color_range", "tv",
                                        output_path,
                                    ],
                                    capture_output=True,
                                )
                                for tmpf in (head_mp4, tail_mp4):
                                    if os.path.exists(tmpf):
                                        os.remove(tmpf)
                                ok_anim = (res_c.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 5000)
                            else:
                                os.replace(head_mp4, output_path)
                                ok_anim = os.path.exists(output_path) and os.path.getsize(output_path) > 5000
                        if ok_anim:
                            browser.close()
                            return output_path
                        page.screenshot(path=png_tmp)
                        browser.close()
                else:
                    page.wait_for_timeout(1200)
                    page.screenshot(path=png_tmp)
                    browser.close()
            if os.path.exists(png_tmp) and os.path.getsize(png_tmp) > 5000:
                ok = animate_image_to_video(
                    png_tmp, output_path, duration=duration, width=self.width, height=self.height,
                    fps=self.fps, camera=camera, add_film_grain=True,
                )
                os.remove(png_tmp)
                if ok:
                    return output_path
        except Exception as e:
            logger.debug(f"Playwright card render skipped: {e}")
        finally:
            if os.path.exists(html_tmp):
                try:
                    os.remove(html_tmp)
                except OSError:
                    pass
        if os.path.exists(png_tmp):
            os.remove(png_tmp)
        return None

    def _render_via_pillow(
        self,
        png_path: str,
        card_type: str,
        headline: str,
        source: str,
        date_badge: str,
        portrait_path: Optional[str] = None,
    ) -> bool:
        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError:
            return False

        try:
            is_news = card_type == "news_card"
            bg = "#0f172a"
            card_bg = "#f8f5ec" if is_news else "#1e293b"
            fg = "#111827" if is_news else "#f8fafc"
            accent = "#b91c1c" if is_news else "#f59e0b"

            img = Image.new("RGB", (self.width, self.height), bg)
            draw = ImageDraw.Draw(img)
            px, py = int(self.width * 0.11), int(self.height * 0.18)
            draw.rounded_rectangle([px, py, self.width - px, self.height - py], radius=20, fill=card_bg, outline=accent, width=6)

            text_left = px + 56
            if card_type == "quote_card" and portrait_path and os.path.exists(portrait_path):
                try:
                    import io
                    with open(portrait_path, "rb") as _pf:
                        raw_bytes = _pf.read()
                    try:
                        from rembg import remove
                        raw_bytes = remove(raw_bytes)
                    except Exception:
                        pass
                    av = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
                    av_sz = min(240, int(self.height * 0.28))
                    av = av.resize((av_sz, av_sz))
                    img.paste(av, (px + 48, py + 72), av)
                    draw.rounded_rectangle([px + 46, py + 70, px + 50 + av_sz, py + 74 + av_sz], radius=12, outline=accent, width=4)
                    text_left = px + 76 + av_sz
                except Exception:
                    pass

            # Use dual-script TTF (Baloo2-Bold / Khand-Bold cover BOTH Latin A-Z and Devanagari + ₹!)
            font_path = resolve_devanagari_font("Baloo2-Bold.ttf") or resolve_devanagari_font("Khand-Bold.ttf")
            use_raqm = check_raqm_support()
            kw = {"layout_engine": ImageFont.Layout.RAQM} if use_raqm else {}
            title_f = ImageFont.truetype(font_path, max(36, self.height // 20), **kw) if font_path else ImageFont.load_default()
            meta_f = ImageFont.truetype(font_path, max(24, self.height // 36), **kw) if font_path else ImageFont.load_default()

            header_txt = f"{source}   |   {date_badge or 'RECORD'}"
            draw.text((text_left, py + 44), header_txt, font=meta_f, fill=accent)

            max_g = 24 if text_left > px + 100 else 32
            lines = wrap_indic_text(headline, max_graphemes=max_g, max_lines=3)
            y_cur = py + 140
            for ln in lines:
                if is_news:
                    bbox = draw.textbbox((text_left, y_cur), ln, font=title_f)
                    draw.rectangle([bbox[0] - 8, bbox[1] - 4, bbox[2] + 8, bbox[3] + 6], fill="#fde047")
                draw.text((text_left, y_cur), ln, font=title_f, fill=fg)
                y_cur += int(self.height * 0.085)

            img.save(png_path)
            return os.path.exists(png_path)
        except Exception as e:
            logger.debug(f"Pillow card render fallback failed: {e}")
            return False

    def _render_via_ffmpeg_ass(
        self, output_path: str, card_type: str, headline: str, source: str, date_badge: str, dur: float
    ) -> Optional[str]:
        """Devanagari-safe card rendered with libass + Static NotoSansDevanagari (never drawtext)."""
        from engine.text.devanagari import split_graphemes

        ass_tmp = output_path + ".card.ass"
        lines = wrap_indic_text(headline, max_graphemes=30, max_lines=3)
        body = "\\N".join(lines).replace("{", "").replace("}", "")
        is_chapter = card_type == "chapter_card"
        header = (date_badge or "DOCUMENTARY CHAPTER") if is_chapter else (f"{source} • {date_badge}" if date_badge else source)
        border_col = "&H001C1CB9" if card_type == "news_card" else "&H000B9EF5"
        bg_hex = "#070b14" if is_chapter else "#1b2a4a"

        events: List[str] = [
            f"Dialogue: 0,0:00:00.00,{format_ass_timestamp(dur)},CardMeta,,0,0,0,,{header}"
        ]
        if is_chapter:
            clusters = split_graphemes(body.replace("\\N", "\n"))
            reveal_dur = min(dur * 0.68, max(0.8, len(clusters) * 0.055))
            if clusters:
                step_dt = reveal_dur / len(clusters)
                for idx_c in range(len(clusters)):
                    t0 = idx_c * step_dt
                    t1 = dur if idx_c == len(clusters) - 1 else (idx_c + 1) * step_dt
                    partial = "".join(clusters[:idx_c + 1]).replace("\n", "\\N")
                    events.append(
                        f"Dialogue: 1,{format_ass_timestamp(t0)},{format_ass_timestamp(t1)},CardMain,,0,0,0,,{partial}"
                    )
        else:
            events.append(f"Dialogue: 0,0:00:00.00,{format_ass_timestamp(dur)},CardMain,,0,0,0,,{body}")

        style_main = (
            f"Style: CardMain,Baloo 2,72,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,3,2,5,120,120,40,1"
            if is_chapter
            else f"Style: CardMain,Noto Sans Devanagari Bold,58,&H00FFFFFF,&H00FFFFFF,{border_col},&HE61E293B,-1,0,0,0,100,100,0,0,4,24,0,5,120,120,40,1"
        )
        ass_content = (
            "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"{style_main}\n"
            "Style: CardMeta,Noto Sans Devanagari Bold,32,&H000BD7FA,&H00FFFFFF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,2,0,8,80,80,140,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            + "\n".join(events)
            + "\n"
        )
        with open(ass_tmp, "w", encoding="utf-8-sig") as f:
            f.write(ass_content)

        fonts_dir = os.path.abspath(get_fonts_dir()).replace("\\", "/").replace(":", "\\:")
        esc_ass = os.path.abspath(ass_tmp).replace("\\", "/").replace(":", "\\:")
        vf = f"ass='{esc_ass}':fontsdir='{fonts_dir}',noise=alls=4:allf=t,format=yuv420p"
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={bg_hex}:s={self.width}x{self.height}:r={self.fps}:d={dur:.3f}",
            "-vf", vf,
            "-t", f"{dur:.3f}",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            output_path,
        ]
        res = subprocess.run(cmd, capture_output=True)
        if os.path.exists(ass_tmp):
            os.remove(ass_tmp)
        if res.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 1000:
            return output_path
        return None
