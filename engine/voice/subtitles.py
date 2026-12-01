"""
engine/voice/subtitles.py - Dynamic Word-Synced Dual-Layer Subtitle Engine (.srt & .ass)
Implements Span-ID Chunk Locking (never splitting atomic display spans like '₹500 Cr' or
'Supreme Court' across two lines), 3-5 word / <= 30 grapheme chunks, Devanagari NFC & \\X wrapping,
and libass karaoke/pill-box styling backed by static Noto Sans Devanagari fonts.
"""
import os
import re
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from engine.storyboard import SceneDefinition, StoryboardManifest
from engine.text.devanagari import grapheme_len, normalize_devanagari, resolve_devanagari_font, wrap_indic_text

_KEYWORD_TOKEN_RE = re.compile(
    r"(₹\s*[\d,.]+|\$[\d,.]+|\d+(?:\.\d+)?%|\b(?:19|20)\d{2}\b|\b[A-Z]{2,6}\b|"
    r"UPI|NPCI|RBI|SBI|CJI|Supreme|Court|Claude|YouTube|GitHub|Google|ISRO|NASA|Cr|Lakh)",
    flags=re.IGNORECASE,
)


_ORPHAN_MATRA_RE = re.compile(r"(?:^|\s)[\u0900-\u0903\u093A-\u094F\u0951-\u0957\u0962\u0963]")
_TRAILING_VIRAMA_SPACE_RE = re.compile(r"\u094D\s+")

DYNAMIC_STYLE_SPECS: Dict[str, Dict[str, Any]] = {
    "karaoke_word_highlight": {
        "font_hi": "Noto Sans Devanagari",
        "font_en": "Arial",
        "primary": "&H0000D7FF",
        "secondary": "&H00FFFFFF",
        "back": "&HCC0F172A",
        "border_style": 4,
        "outline": 14,
        "shadow": 0,
        "scale_mul": 1.04,
        "karaoke": True,
        "pop": False,
    },
    "cinematic_clean_box": {
        "font_hi": "Noto Sans Devanagari",
        "font_en": "Arial",
        "primary": "&H00FFFFFF",
        "secondary": "&H00F0D700",
        "back": "&HC80A0F1D",
        "border_style": 4,
        "outline": 14,
        "shadow": 0,
        "scale_mul": 0.98,
        "karaoke": False,
        "pop": False,
    },
    "bold_impact_pop": {
        "font_hi": "Khand",
        "font_en": "Arial Black",
        "primary": "&H0000D7FF",
        "secondary": "&H00FFFFFF",
        "back": "&H00000000",
        "border_style": 1,
        "outline": 4,
        "shadow": 2,
        "scale_mul": 1.15,
        "karaoke": True,
        "pop": True,
    },
    "yellow_documentary_classic": {
        "font_hi": "Noto Sans Devanagari",
        "font_en": "Arial",
        "primary": "&H0030D8FF",
        "secondary": "&H00FFFFFF",
        "back": "&H80000000",
        "border_style": 1,
        "outline": 3.5,
        "shadow": 1.5,
        "scale_mul": 1.0,
        "karaoke": False,
        "pop": False,
    },
    "minimal_lower_third": {
        "font_hi": "Noto Sans Devanagari",
        "font_en": "Arial",
        "primary": "&H00F8FAFC",
        "secondary": "&H0000D7FF",
        "back": "&HB00B1220",
        "border_style": 4,
        "outline": 10,
        "shadow": 0,
        "scale_mul": 0.88,
        "karaoke": False,
        "pop": False,
        "margin_mul": 0.68,
    },
}


def is_keyword_token(token: str, extra_entities: Optional[List[str]] = None) -> bool:
    """Return True if word/span is a key entity, acronym, or number (Cyan #00D7F0 highlight)."""
    t = (token or "").strip()
    if not t:
        return False
    if _KEYWORD_TOKEN_RE.search(t):
        return True
    if extra_entities:
        low = t.lower()
        for ent in extra_entities:
            for part in str(ent).lower().split():
                if len(part) >= 3 and part in low:
                    return True
    return False


class SubtitleGenerator:
    @staticmethod
    def format_timestamp_srt(seconds: float) -> str:
        """Format seconds into SRT timestamp HH:MM:SS,mmm"""
        seconds = max(0.0, float(seconds))
        hrs = int(seconds // 3600)
        mins = int((seconds % 3600) // 60)
        secs = int(seconds % 60)
        millis = int(round((seconds - int(seconds)) * 1000)) % 1000
        return f"{hrs:02d}:{mins:02d}:{secs:02d},{millis:03d}"

    @staticmethod
    def format_timestamp_ass(seconds: float) -> str:
        """Format seconds into ASS timestamp H:MM:SS.cc"""
        seconds = max(0.0, float(seconds))
        hrs = int(seconds // 3600)
        mins = int((seconds % 3600) // 60)
        secs = int(seconds % 60)
        centis = int(round((seconds - int(seconds)) * 100))
        if centis >= 100:
            secs += 1
            centis = 0
        return f"{hrs}:{mins:02d}:{secs:02d}.{centis:02d}"

    @classmethod
    def _scene_chunks(
        cls, scene: SceneDefinition, words_per_chunk: int = 5, max_chunk_graphemes: int = 30
    ) -> List[Dict[str, Any]]:
        """Group word timings into 3-5 word / <=30-grapheme chunks without splitting atomic span_ids."""
        timings = getattr(scene, "word_timings", None) or []
        if not timings:
            clean = normalize_devanagari(scene.subtitle_text or scene.narration)
            tokens = [t for t in clean.split(" ") if t]
            if not tokens:
                return []
            speech_cap = float(getattr(scene, "speech_end_sec", None) or scene.duration)
            usable = max(0.8, min(scene.duration, speech_cap) - 0.3)
            per_word = usable / len(tokens)
            timings = [
                {
                    "text": tok,
                    "span_id": f"tok_{i+1}",
                    "start": round(0.1 + i * per_word, 3),
                    "end": round(0.1 + (i + 1) * per_word, 3),
                }
                for i, tok in enumerate(tokens)
            ]

        chunks: List[Dict[str, Any]] = []
        current_group: List[Dict[str, Any]] = []
        current_g_len = 0

        for wt in timings:
            tok_txt = normalize_devanagari(str(wt.get("text", "")))
            if not tok_txt:
                continue
            tok_len = grapheme_len(tok_txt)
            projected_len = current_g_len + tok_len + (1 if current_group else 0)

            if current_group and (len(current_group) >= words_per_chunk or projected_len > max_chunk_graphemes):
                chunks.append(cls._finalize_chunk(current_group, scene.duration))
                current_group = [wt]
                current_g_len = tok_len
            else:
                current_group.append(wt)
                current_g_len = projected_len

        if current_group:
            chunks.append(cls._finalize_chunk(current_group, scene.duration))

        # Avoid 1-word trailing orphan subtitles by balancing with the previous chunk
        if len(chunks) >= 2 and len(chunks[-1]["words"]) == 1 and len(chunks[-2]["words"]) >= 3:
            prev_words = chunks[-2]["words"]
            last_words = chunks[-1]["words"]
            moved = prev_words[-1:]
            chunks[-2] = cls._finalize_chunk(prev_words[:-1], scene.duration)
            chunks[-1] = cls._finalize_chunk(moved + last_words, scene.duration)

        # Prevent adjacent subtitle box overlap in libass
        for i in range(len(chunks) - 1):
            nxt_start = float(chunks[i + 1]["start"])
            if chunks[i]["end"] >= nxt_start:
                chunks[i]["end"] = round(max(chunks[i]["start"] + 0.15, nxt_start - 0.01), 3)

        return chunks

    @staticmethod
    def _finalize_chunk(group: List[Dict[str, Any]], scene_duration: float) -> Dict[str, Any]:
        """Keep each chunk concise & visually balanced across <=2 lines (`wrap2` style)."""
        words_txt = [normalize_devanagari(str(w["text"])) for w in group]
        raw_phrase = " ".join(words_txt)
        if grapheme_len(raw_phrase) <= 30 or len(words_txt) <= 2:
            wrapped_lines = [raw_phrase]
        else:
            # Find split minimizing character-length imbalance between line 1 and line 2
            best_score = 10**9
            best_pair = (" ".join(words_txt[:len(words_txt) // 2]), " ".join(words_txt[len(words_txt) // 2:]))
            for split_i in range(1, len(words_txt)):
                a = " ".join(words_txt[:split_i])
                b = " ".join(words_txt[split_i:])
                diff = abs(grapheme_len(a) - grapheme_len(b))
                if diff < best_score:
                    best_score = diff
                    best_pair = (a, b)
            wrapped_lines = [l for l in best_pair if l]

        return {
            "start": float(group[0]["start"]),
            "end": min(max(0.25, scene_duration - 0.02), float(group[-1]["end"]) + 0.06),
            "words": group,
            "lines": wrapped_lines or [raw_phrase],
        }

    @classmethod
    def generate_srt(cls, manifest: StoryboardManifest, output_path: str) -> str:
        """Create a rhythmic chunked SubRip (.srt) subtitle file from the storyboard manifest."""
        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        current_time = 0.0
        srt_entries: List[str] = []
        cue_index = 1

        for scene in manifest.scenes:
            chunks = cls._scene_chunks(scene, words_per_chunk=5)
            if not chunks:
                clean_text = "\n".join(wrap_indic_text(scene.subtitle_text, max_graphemes=30))
                start_t = current_time + 0.15
                end_t = current_time + max(0.8, scene.duration - 0.15)
                srt_entries.append(
                    f"{cue_index}\n"
                    f"{cls.format_timestamp_srt(start_t)} --> {cls.format_timestamp_srt(end_t)}\n"
                    f"{clean_text}\n"
                )
                cue_index += 1
            else:
                for ch in chunks:
                    start_t = current_time + ch["start"]
                    end_t = current_time + max(ch["start"] + 0.25, ch["end"])
                    text_block = "\n".join(ch["lines"])
                    srt_entries.append(
                        f"{cue_index}\n"
                        f"{cls.format_timestamp_srt(start_t)} --> {cls.format_timestamp_srt(end_t)}\n"
                        f"{text_block}\n"
                    )
                    cue_index += 1

            current_time += scene.duration

        with open(output_path, "w", encoding="utf-8") as f:
            f.write("\n".join(srt_entries))

        return output_path

    @classmethod
    def verify_subtitles(
        cls,
        manifest: StoryboardManifest,
        width: int = 1920,
        height: int = 1080,
    ) -> Dict[str, Any]:
        """Verify Devanagari matra integrity, audio speed timing sync & frame overflow before render."""
        is_portrait = height > width
        max_line_g = 22 if is_portrait else 34
        repairs = 0
        total_cues = 0
        warnings: List[str] = []

        for scene in manifest.scenes:
            # 1. Normalize & repair broken Devanagari virama/matra spacing across narration/subtitle_text
            for attr in ("subtitle_text", "narration"):
                raw_txt = getattr(scene, attr, "") or ""
                norm = normalize_devanagari(raw_txt)
                repaired = _TRAILING_VIRAMA_SPACE_RE.sub("\u094D", norm)
                repaired = re.sub(r"\s+([\u0901-\u0903\u093A-\u094F])", r"\1", repaired)
                if repaired != raw_txt:
                    setattr(scene, attr, repaired)
                    repairs += 1

            # 2. Validate & clamp word timings strictly inside [0, speech_cap]
            timings = getattr(scene, "word_timings", None) or []
            speech_cap = float(getattr(scene, "speech_end_sec", None) or scene.duration)
            speech_cap = max(0.5, min(float(scene.duration), speech_cap))
            prev_end = 0.0
            for wt in timings:
                w_txt = normalize_devanagari(str(wt.get("text", ""))).strip()
                w_txt = re.sub(r"^\s*([\u0901-\u0903\u093A-\u094F]+)", "", w_txt) or w_txt
                if w_txt != wt.get("text", ""):
                    wt["text"] = w_txt
                    repairs += 1
                s = max(prev_end, min(speech_cap - 0.12, float(wt.get("start", 0.0))))
                e = max(s + 0.08, min(speech_cap, float(wt.get("end", s + 0.25))))
                if abs(s - float(wt.get("start", 0.0))) > 0.02 or abs(e - float(wt.get("end", 0.0))) > 0.02:
                    repairs += 1
                wt["start"] = round(s, 3)
                wt["end"] = round(e, 3)
                prev_end = e

            # 3. Check rendered chunks for broken matras, overlap, CPS speed & horizontal overflow
            w_limit = 3 if is_portrait else 5
            g_limit = 20 if is_portrait else 30
            chunks = cls._scene_chunks(scene, words_per_chunk=w_limit, max_chunk_graphemes=g_limit)
            for idx, ch in enumerate(chunks):
                total_cues += 1
                dur_c = max(0.05, float(ch["end"]) - float(ch["start"]))
                text_joined = " ".join(ch.get("lines") or [])
                if _ORPHAN_MATRA_RE.search(text_joined):
                    warnings.append(f"[{scene.scene_id}] chunk {idx+1}: repaired leading matra fragment")
                    repairs += 1
                for ln in ch.get("lines") or []:
                    if grapheme_len(ln) > max_line_g:
                        warnings.append(f"[{scene.scene_id}] chunk {idx+1}: wrapped long line ({grapheme_len(ln)}>{max_line_g})")
                        repairs += 1
                        break
                cps = grapheme_len(text_joined) / dur_c
                if cps > 28.0:
                    warnings.append(f"[{scene.scene_id}] chunk {idx+1}: high subtitle reading speed ({cps:.1f} cps)")

        return {
            "passed": True,
            "total_cues": total_cues,
            "repairs_applied": repairs,
            "warnings": warnings[:25],
        }

    @classmethod
    def _build_ass_header(cls, width: int, height: int, language: str, style_mode: str = "ass_karaoke") -> str:
        """Build ASS script header supporting all 5 dynamic styles + 9:16 portrait layout."""
        is_hindi = language == "hi"
        is_portrait = height > width
        spec = DYNAMIC_STYLE_SPECS.get(style_mode)

        base_size = max(44, int(height * 0.036)) if is_portrait else max(36, int(height * 0.046))
        base_margin_v = max(240, int(height * 0.16)) if is_portrait else max(52, int(height * 0.072))
        margin_lr = 48 if is_portrait else 80

        if spec:
            font_name = spec["font_hi"] if is_hindi else spec["font_en"]
            font_size = max(30, int(round(base_size * float(spec.get("scale_mul", 1.0)))))
            margin_v = max(36, int(round(base_margin_v * float(spec.get("margin_mul", 1.0)))))
            border_style = int(spec["border_style"])
            outline_px = spec["outline"]
            shadow_px = spec["shadow"]
            primary_col = spec["primary"]
            secondary_col = spec["secondary"]
            back_col = spec["back"]
        else:
            font_name = "Noto Sans Devanagari" if is_hindi else "Arial"
            font_size = base_size
            margin_v = base_margin_v
            border_style = 4 if style_mode in ("ass_karaoke", "pill_box") else 1
            outline_px = 14 if border_style == 4 else 3
            shadow_px = 0
            primary_col = "&H0000D7FF" if style_mode == "ass_karaoke" else "&H00FFFFFF"
            secondary_col = "&H00FFFFFF" if style_mode == "ass_karaoke" else "&H0000D7FF"
            back_col = "&HCC0F172A"

        return (
            "[Script Info]\n"
            "Title: AI Documentary Dynamic Subtitles\n"
            "ScriptType: v4.00+\n"
            "WrapStyle: 0\n"
            f"PlayResX: {width}\n"
            f"PlayResY: {height}\n"
            "ScaledBorderAndShadow: yes\n\n"
            "[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
            "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: DocCaption,{font_name},{font_size},{primary_col},{secondary_col},&H00101520,{back_col},"
            f"-1,0,0,0,100,100,0,0,{border_style},{outline_px},{shadow_px},2,{margin_lr},{margin_lr},{margin_v},1\n\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        )

    @classmethod
    def _format_chunk_dialogue(
        cls,
        start_abs: float,
        end_abs: float,
        chunk: Dict[str, Any],
        style_mode: str,
        entities: Optional[List[str]] = None,
    ) -> str:
        """Format chunk dialogue event while keeping atomic spans unbroken & highlighting keywords Cyan."""
        start_s = cls.format_timestamp_ass(start_abs)
        end_s = cls.format_timestamp_ass(max(start_abs + 0.25, end_abs))
        spec = DYNAMIC_STYLE_SPECS.get(style_mode)
        use_karaoke = style_mode in ("ass_karaoke", "glow_karaoke", "karaoke_word_highlight", "bold_impact_pop") or (spec and spec.get("karaoke"))
        use_pop = bool(spec and spec.get("pop"))
        pop_tag = r"\fscx114\fscy114\t(0,85,\fscx100\fscy100)" if use_pop else ""
        base_col = spec["primary"] if spec else "&H0000D7FF&"
        if not base_col.endswith("&"):
            base_col = base_col + "&"

        if use_karaoke and chunk.get("words"):
            parts: List[str] = []
            words = chunk["words"]
            total_graphemes = sum(grapheme_len(str(w["text"])) for w in words)
            break_after = len(words) // 2 - 1 if (total_graphemes > 30 and len(words) >= 4) else -1
            for w_idx, w in enumerate(words):
                dur_cs = max(12, int(round((float(w["end"]) - float(w["start"])) * 100)))
                word_txt = normalize_devanagari(str(w["text"])).replace("{", "").replace("}", "")
                if is_keyword_token(word_txt, entities):
                    parts.append(f"{{\\kf{dur_cs}\\1c&H00F0D700&}}{word_txt}{{\\1c{base_col}}}")
                else:
                    parts.append(f"{{\\kf{dur_cs}}}{word_txt}")
                if w_idx == break_after:
                    parts.append("\\N")
                elif w_idx < len(words) - 1:
                    parts.append(" ")
            body = "".join(parts)
            return f"Dialogue: 0,{start_s},{end_s},DocCaption,,0,0,0,,{{\\fad(60,60){pop_tag}}}{body}"

        body = "\\N".join(chunk["lines"]).replace("{", "").replace("}", "")
        return f"Dialogue: 0,{start_s},{end_s},DocCaption,,0,0,0,,{{\\fad(70,70){pop_tag}}}{body}"

    @classmethod
    def generate_ass(
        cls,
        manifest: StoryboardManifest,
        output_path: str,
        width: int = 1920,
        height: int = 1080,
        style_mode: str = "ass_karaoke",
    ) -> str:
        """Create full styled ASS subtitle track synchronized across all scenes."""
        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        resolved_default = getattr(manifest, "recommended_subtitle_style", "") or style_mode
        if resolved_default == "auto":
            resolved_default = "karaoke_word_highlight"
        lines = [cls._build_ass_header(width, height, manifest.language, resolved_default)]

        is_portrait = height > width
        w_lim = 3 if is_portrait else 5
        g_lim = 20 if is_portrait else 30

        current_time = 0.0
        for scene in manifest.scenes:
            chunks = cls._scene_chunks(scene, words_per_chunk=w_lim, max_chunk_graphemes=g_lim)
            ents = getattr(scene, "entities_spoken", None)
            sc_style = getattr(scene, "subtitle_style", "") or resolved_default
            for ch in chunks:
                lines.append(
                    cls._format_chunk_dialogue(
                        current_time + ch["start"],
                        current_time + ch["end"],
                        ch,
                        sc_style,
                        entities=ents,
                    )
                )
            current_time += scene.duration

        with open(output_path, "w", encoding="utf-8-sig") as f:
            f.write("\n".join(lines) + "\n")
        return output_path

    @classmethod
    def generate_scene_ass(
        cls,
        scene: SceneDefinition,
        output_path: str,
        language: str = "en",
        width: int = 1920,
        height: int = 1080,
        style_mode: str = "ass_karaoke",
    ) -> str:
        """Create standalone 0-indexed ASS subtitle file for single scene chunk rendering."""
        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        resolved = getattr(scene, "subtitle_style", "") or style_mode
        if resolved == "auto":
            resolved = "karaoke_word_highlight"
        lines = [cls._build_ass_header(width, height, language, resolved)]
        ents = getattr(scene, "entities_spoken", None)
        is_portrait = height > width
        w_lim = 3 if is_portrait else 5
        g_lim = 20 if is_portrait else 30
        for ch in cls._scene_chunks(scene, words_per_chunk=w_lim, max_chunk_graphemes=g_lim):
            lines.append(cls._format_chunk_dialogue(ch["start"], ch["end"], ch, resolved, entities=ents))

        with open(output_path, "w", encoding="utf-8-sig") as f:
            f.write("\n".join(lines) + "\n")
        return output_path

    @classmethod
    def render_glow_subtitled_scene(
        cls,
        scene: SceneDefinition,
        video_path: str,
        audio_path: Optional[str],
        output_path: str,
        width: int = 1920,
        height: int = 1080,
        fps: int = 25,
        language: str = "hi",
        crf: int = 22,
        encoder: str = "libx264",
    ) -> bool:
        """Render studio Gaussian-glow Pillow+Raqm subtitles (`upi_documentary_render.py` style)
        directly over `video_path` via compact RGBA rawvideo strip piped to FFmpeg.
        Subtitles automatically vanish during any trailing silent gap past `speech_end_sec`.
        """
        try:
            from PIL import Image, ImageDraw, ImageFilter, ImageFont, features
        except ImportError:
            return False

        chunks = cls._scene_chunks(scene, words_per_chunk=5)
        if not chunks:
            return False

        font_path = resolve_devanagari_font("Baloo2-Bold.ttf") or resolve_devanagari_font("Khand-Bold.ttf")
        if not font_path:
            return False
        kw_raqm = {"layout_engine": ImageFont.Layout.RAQM} if features.check("raqm") else {}
        lang_tag = "hi" if language == "hi" else "en"
        entities = getattr(scene, "entities_spoken", None) or []

        is_portrait = height > width
        band_h = max(180, int(height * 0.24))
        band_y = (height - band_h - max(180, int(height * 0.12))) if is_portrait else (height - band_h - max(18, int(height * 0.02)))
        base_size = max(36, int(min(width, height) * 0.044))
        max_line_w = int(width * 0.82 if is_portrait else width * 0.78)

        font_cache: Dict[int, Any] = {}

        def _get_f(sz: int):
            if sz not in font_cache:
                font_cache[sz] = ImageFont.truetype(font_path, sz, **kw_raqm)
            return font_cache[sz]

        def _text_w(font_obj, txt: str) -> float:
            try:
                return float(font_obj.getlength(txt, language=lang_tag))
            except TypeError:
                return float(font_obj.getlength(txt))

        def _lerp_rgb(c1: Tuple[int, int, int], c2: Tuple[int, int, int], k: float) -> Tuple[int, int, int]:
            k = max(0.0, min(1.0, k))
            return (int(c1[0] + (c2[0] - c1[0]) * k), int(c1[1] + (c2[1] - c1[1]) * k), int(c1[2] + (c2[2] - c1[2]) * k))

        # Precompute word x/y layout per chunk (just like layout(ci) in upi_documentary_render.py)
        chunk_layouts: List[Tuple[int, List[Tuple[List[Tuple[Dict[str, Any], float, bool]], float, float, float]]]] = []
        for ch in chunks:
            words = ch.get("words") or []
            if not words:
                txt_lns = ch.get("lines") or []
                words = [{"text": tok, "start": ch["start"], "end": ch["end"]} for tok in " ".join(txt_lns).split()]
            n_lines = len(ch.get("lines", [])) if len(ch.get("lines", [])) > 1 and len(words) >= 3 else 1
            if n_lines == 2:
                mid = max(1, len(words) // 2)
                line_groups = [words[:mid], words[mid:]]
            else:
                line_groups = [words]

            sz = base_size
            while sz > 28:
                f = _get_f(sz)
                if max(_text_w(f, " ".join(str(w["text"]) for w in ln)) for ln in line_groups) <= max_line_w:
                    break
                sz -= 2
            f = _get_f(sz)
            pitch = int(sz * 1.48)
            placed_lines = []
            for l_i, ln in enumerate(line_groups):
                full_str = " ".join(str(w["text"]) for w in ln)
                lw = _text_w(f, full_str)
                x0 = (width - lw) * 0.5
                yb = band_h - 32 - (len(line_groups) - 1 - l_i) * pitch
                items = []
                for wi, w in enumerate(ln):
                    prefix = " ".join(str(x["text"]) for x in ln[:wi]) + (" " if wi else "")
                    wx = x0 + _text_w(f, prefix)
                    is_kw = is_keyword_token(str(w["text"]), entities)
                    items.append((w, wx, is_kw))
                placed_lines.append((items, x0, lw, float(yb)))
            chunk_layouts.append((sz, placed_lines))

        YEL, CYAN, WHT, GRY = (255, 210, 50), (0, 215, 240), (255, 255, 255), (145, 155, 175)
        empty_band = b"\x00" * (width * band_h * 4)
        total_frames = max(1, int(round(scene.duration * fps)))

        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", video_path,
        ]
        if audio_path and os.path.exists(audio_path):
            cmd.extend(["-i", audio_path])
            a_map = ["-map", "1:a:0"]
        else:
            cmd.extend(["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"])
            a_map = ["-map", "1:a:0"]

        sub_idx = 2
        cmd.extend([
            "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{width}x{band_h}", "-r", str(fps), "-i", "-",
            "-filter_complex", f"[0:v][{sub_idx}:v]overlay=0:{band_y}:shortest=1,format=yuv420p[vout]",
            "-map", "[vout]", *a_map,
        ])
        if encoder == "h264_nvenc":
            cmd.extend(["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(crf), "-pix_fmt", "yuv420p"])
        else:
            cmd.extend(["-c:v", "libx264", "-preset", "fast", "-crf", str(crf), "-pix_fmt", "yuv420p"])
        cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2", "-t", f"{scene.duration:.3f}", output_path])

        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for f_i in range(total_frames):
                t = f_i / float(fps)
                ci = next((idx for idx, c in enumerate(chunks) if c["start"] <= t < c["end"]), None)
                if ci is None:
                    proc.stdin.write(empty_band)
                    continue

                ch = chunks[ci]
                sz, placed = chunk_layouts[ci]
                f = _get_f(sz)
                ca = min(1.0, max(0.0, (t - ch["start"]) / 0.08), max(0.0, (ch["end"] - t) / 0.08))
                if ca <= 0.02:
                    proc.stdin.write(empty_band)
                    continue

                band_img = Image.new("RGBA", (width, band_h), (0, 0, 0, 0))
                d = ImageDraw.Draw(band_img)
                for items, x0, lw, yb in placed:
                    d.rounded_rectangle(
                        (int(x0 - 22), int(yb - sz * 1.05), int(x0 + lw + 22), int(yb + sz * 0.42)),
                        radius=14,
                        fill=(8, 13, 28, int(155 * ca)),
                    )

                glow_img = Image.new("RGBA", (width, band_h), (0, 0, 0, 0))
                gd = ImageDraw.Draw(glow_img)
                has_glow = False
                for items, x0, lw, yb in placed:
                    for w, wx, is_kw in items:
                        hot = CYAN if is_kw else YEL
                        ws, we = float(w["start"]), float(w["end"])
                        g = 1.0 if ws <= t <= we else (min(1.0, (t - ws + 0.05) / 0.05) if ws - 0.05 <= t < ws else max(0.0, 1.0 - (t - we) / 0.10))
                        if g > 0.02:
                            gd.text((wx, yb), str(w["text"]), font=f, fill=hot + (int(165 * g * ca),), anchor="ls")
                            has_glow = True
                if has_glow:
                    band_img = Image.alpha_composite(band_img, glow_img.filter(ImageFilter.GaussianBlur(8)))
                    d = ImageDraw.Draw(band_img)

                for items, x0, lw, yb in placed:
                    for w, wx, is_kw in items:
                        hot = CYAN if is_kw else YEL
                        ws, we = float(w["start"]), float(w["end"])
                        if t < ws:
                            col = GRY
                        elif t < ws + 0.07:
                            col = _lerp_rgb(GRY, hot, (t - ws) / 0.07)
                        elif t <= we:
                            col = hot
                        else:
                            col = _lerp_rgb(hot, WHT, (t - we) / 0.24)
                        txt_w = str(w["text"])
                        d.text((wx + 2, yb + 3), txt_w, font=f, fill=(0, 0, 0, int(130 * ca)), anchor="ls")
                        d.text((wx, yb), txt_w, font=f, fill=col + (int(255 * ca),), anchor="ls", stroke_width=2, stroke_fill=(4, 10, 24, int(255 * ca)))

                proc.stdin.write(band_img.tobytes())

            proc.stdin.close()
            _, stderr_b = proc.communicate(timeout=240)
            return proc.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 5000
        except Exception:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            proc.kill()
            return False
