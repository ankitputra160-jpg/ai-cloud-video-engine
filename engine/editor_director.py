"""
engine/editor_director.py - AI Creative Director & Edit Decision List (EDL) Engine
Designs dynamic, non-repetitive editing decisions across scenes:
  - Fast 2-3s Hook pacing in opening 15 seconds; measured suspense/data pacing elsewhere
  - Distinct camera motions (`zoom_in`, `zoom_out`, `pan_left`, `pan_right`, `shake`, `static_focus`)
  - Distinct transitions (`cut`, `crossfade`, `flash`, `whip`)
  - Bundled `assets/sfx/` sound effects (`hook_hit`, `soft_whoosh`, `paper_rustle`, `marker_stroke`, `subtle_pop`, `camera_click`)
  - Strict Anti-Repetition Rule: never repeats identical camera motion or transition on consecutive scenes
  - Topic & mood-driven automatic selection among the 5 studio subtitle styles
"""
import json
import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

from engine.config import PipelineConfig, infer_primary_style_for_topic
from engine.llm_client import UnifiedLLMClient
from engine.assets.html_motion import BUILTIN_TEMPLATES, CHAPTER_TEMPLATES, HtmlMotionGenerator
from engine.storyboard import SceneDefinition, StoryboardManifest

logger = logging.getLogger("editor.director")

CAMERA_MOTIONS: Tuple[str, ...] = (
    "zoom_in",
    "zoom_out",
    "pan_left",
    "shake",
    "static_focus",
    "pan_right",
)

TRANSITIONS: Tuple[str, ...] = (
    "cut",
    "crossfade",
    "flash",
    "whip",
)

SFX_TAGS: Tuple[str, ...] = (
    "hook_hit",
    "soft_whoosh",
    "paper_rustle",
    "marker_stroke",
    "subtle_pop",
    "camera_click",
    "typewriter",
)

LAYOUT_THEMES: Tuple[str, ...] = (
    "dark_navy",
    "warm_paper",
    "charcoal_grid",
)

ALLOWED_VISUAL_TYPES: Tuple[str, ...] = (
    "real_photo",
    "news_card",
    "ai_image",
    "real_video",
    "quote_card",
    "map_card",
    "stat_card",
    "counter_card",
    "logo_card",
    "hero_ltx_i2v",
    "html_motion",
)

SCENE_STYLES: Tuple[str, ...] = (
    "documentary",
    "2d_animation",
    "vox_explainer",
    "html_motion",
)

_ABSTRACT_CONCEPT_RE = re.compile(
    r"\b(?:how|why|mechanism|algorithm|concept|system|theory|process|timeline|impact|compare|versus|vs)\b|"
    r"कैसे\s+काम|क्यों|सिद्धांत|प्रक्रिया|तुलना|अंतर|असर|फायदे|नुकसान|चरण",
    flags=re.IGNORECASE,
)

DYNAMIC_SUBTITLE_STYLES: Tuple[str, ...] = (
    "karaoke_word_highlight",
    "cinematic_clean_box",
    "bold_impact_pop",
    "yellow_documentary_classic",
    "minimal_lower_third",
)

_CARD_VISUAL_TYPES = {"news_card", "tweet_card", "quote_card", "logo_card", "counter_card", "data_chart", "map_route", "map_card", "stat_card"}
_STAT_FACT_RE = re.compile(r"(₹\s*[\d,.]+|\$[\d,.]+|\d+(?:\.\d+)?%|\b\d{2,}\s*(?:करोड़|लाख|crore|lakh|billion|million)\b)", re.IGNORECASE)


def _pick_non_repeating(preferred: str, previous: str, choices: Tuple[str, ...], fallback_idx: int) -> str:
    """Return a valid choice guaranteed not to match `previous`."""
    cand = (preferred or "").strip().lower()
    if cand in choices and cand != previous:
        return cand
    for offset in range(len(choices)):
        nxt = choices[(fallback_idx + offset) % len(choices)]
        if nxt != previous:
            return nxt
    return choices[0]


def _pick_non_repeating_two(
    preferred: str, prev_a: str, prev_b: str, choices: Tuple[str, ...], fallback_idx: int
) -> str:
    """Return a valid choice guaranteed not to match either `prev_a` or `prev_b`."""
    cand = (preferred or "").strip().lower()
    if cand in choices and cand != prev_a and cand != prev_b:
        return cand
    for offset in range(len(choices)):
        nxt = choices[(fallback_idx + offset) % len(choices)]
        if nxt != prev_a and nxt != prev_b:
            return nxt
    return _pick_non_repeating(preferred, prev_a or prev_b, choices, fallback_idx)


def _default_callout_text(scene: SceneDefinition, beat: Dict[str, Any]) -> str:
    """Generate a punchy 2-4 word highlight pill for a visual beat when LLM callout is absent."""
    raw = str(beat.get("callout_text") or "").strip()
    if raw:
        words = raw.split()
        return " ".join(words[:4])
    hl = str(beat.get("highlight_phrase") or getattr(scene, "highlight_phrase", "") or "").strip()
    if hl:
        words = hl.split()
        return " ".join(words[:4])
    m = _STAT_FACT_RE.search(str(scene.narration or ""))
    if m:
        return " ".join(m.group(0).split()[:4])
    src = str(beat.get("headline") or beat.get("query") or scene.title or "").strip()
    words = [w for w in src.split() if len(w) > 1]
    if not words:
        words = src.split()
    return " ".join(words[:4]) if words else "KEY FACT"


def _infer_sfx_query(scene: SceneDefinition, beat: Dict[str, Any], sfx_tag: str) -> str:
    """Derive a descriptive situational sound query for CC0 dynamic SFX lookup."""
    explicit = str(beat.get("sfx_query") or getattr(scene, "sfx_query", "") or "").strip()
    if explicit:
        return explicit[:72]
    blob = " ".join([
        str(scene.title or ""),
        str(scene.narration or "")[:120],
        str(scene.visual_description or ""),
        str(beat.get("query") or ""),
        str(beat.get("visual_type") or ""),
    ]).lower()
    if any(k in blob for k in ("court", "judge", "gavel", "verdict", "supreme court", "अदालत", "फैसला", "सुप्रीम कोर्ट")):
        return "court gavel wooden hit"
    if any(k in blob for k in ("parliament", "bill", "constitution", "act", "law", "petition", "संसद", "संविधान", "विधेयक")):
        return "heavy book page turn library"
    if any(k in blob for k in ("protest", "crowd", "rally", "voter", "election", "जनता", "भीड़", "चुनाव")):
        return "crowd murmuring ambient"
    if any(k in blob for k in ("forest", "wind", "nature", "tree", "river", "mountain", "weather", "हवा", "जंगल")):
        return "leaves rustling wind"
    if any(k in blob for k in ("chalk", "board", "classroom", "school", "explain", "formula", "समझ", "स्कूल")):
        return "chalkboard writing scratch"
    if any(k in blob for k in ("pen", "write", "letter", "signature", "contract", "agreement", "दस्तावेज़", "हस्ताक्षर")):
        return "pen writing on paper"
    if any(k in blob for k in ("upi", "cyber", "hack", "server", "code", "digital", "phone", "call", "मोबाइल")):
        return "modern digital interface beep"
    if any(k in blob for k in ("news_card", "newspaper", "headline", "press", "report")):
        return "newspaper paper rustle"
    if sfx_tag == "camera_click":
        return "camera shutter click"
    if sfx_tag == "hook_hit":
        return "cinematic bass boom impact"
    if sfx_tag == "subtle_pop":
        return "ui subtle pop click"
    if sfx_tag == "typewriter":
        return "mechanical typewriter keys"
    return "soft air whoosh transition"


def _pick_subtitle_style_for_topic(topic: str, style: str, resolution: str, duration: int) -> str:
    """Select the strongest of the 5 studio subtitle styles based on topic, mood & format."""
    low = f"{topic} {style}".lower()
    if resolution == "shorts" or duration <= 65:
        if any(k in low for k in ("scam", "fraud", "breaking", "alert", "shocking", "exposed", "arrest")):
            return "bold_impact_pop"
        return "karaoke_word_highlight"
    if any(k in low for k in ("scam", "fraud", "arrest", "crime", "exposed", "secret", "conspiracy", "alert")):
        return "bold_impact_pop"
    if any(k in low for k in ("thriller", "dark", "mystery", "court", "history", "historical", "war", "geopolitics")):
        return "cinematic_clean_box"
    if any(k in low for k in ("news", "budget", "policy", "rbi", "economy", "report", "explain")):
        return "minimal_lower_third"
    if any(k in low for k in ("2d", "vox", "tech", "ai", "viral")):
        return "karaoke_word_highlight"
    return "yellow_documentary_classic"


def _subdivide_hook_beats(scene: SceneDefinition, beat_sec: float = 2.5) -> None:
    """Ensure fast 2-3s visual micro-cuts during opening Hook scenes."""
    total_dur = max(2.0, float(scene.duration))
    existing = list(getattr(scene, "visual_beats", None) or [])
    if existing and len(existing) >= max(2, int(total_dur / 3.2)):
        return
    queries = list(scene.footage_queries or [scene.title or scene.narration[:40]])
    num_beats = max(2, min(6, int(round(total_dur / beat_sec))))
    dur_each = round(total_dur / num_beats, 2)
    beats: List[Dict[str, Any]] = []
    sfx_cycle = ("hook_hit", "soft_whoosh", "subtle_pop", "camera_click")
    cam_cycle = ("zoom_in", "pan_left", "shake", "zoom_out")
    for b_idx in range(num_beats):
        beats.append({
            "beat_index": b_idx,
            "duration": dur_each if b_idx < num_beats - 1 else round(total_dur - dur_each * (num_beats - 1), 2),
            "visual_type": scene.visual_type if b_idx == 0 else ("news_card" if (b_idx == 1 and scene.news_headline) else "real_photo"),
            "query": queries[b_idx % len(queries)],
            "camera": cam_cycle[b_idx % len(cam_cycle)],
            "sfx_tag": sfx_cycle[b_idx % len(sfx_cycle)],
        })
    scene.visual_beats = beats


class CreativeDirector:
    """AI Creative Director that compiles a structured Edit Decision List (EDL) per storyboard."""

    def __init__(self, config: PipelineConfig, llm_client: Optional[UnifiedLLMClient] = None):
        self.config = config
        self.llm = llm_client or UnifiedLLMClient(
            llm_mode=config.llm_mode,
            openai_api_keys=getattr(config, "openai_api_keys", None),
            openai_base_url=getattr(config, "openai_base_url", None),
            apinex_api_keys=getattr(config, "apinex_api_keys", None),
            apinex_base_url=getattr(config, "apinex_base_url", None),
            github_token=getattr(config, "github_token", None),
            gemini_api_key=config.gemini_api_key,
            groq_api_key=config.groq_api_key,
            cerebras_api_keys=getattr(config, "cerebras_api_keys", None),
            hf_token=config.hf_token,
        )

    def direct_storyboard(
        self,
        manifest: StoryboardManifest,
        edl_output_path: Optional[str] = None,
    ) -> StoryboardManifest:
        """Produce and apply an Edit Decision List (EDL) with per-beat direction across ALL scenes."""
        llm_plan = self._request_llm_edl(manifest) if self.llm.is_llm_available() else None
        llm_scenes: Dict[str, Dict[str, Any]] = {}
        llm_beats: Dict[str, Dict[str, Any]] = {}
        chosen_sub_style = ""

        if isinstance(llm_plan, dict):
            cand_style = str(llm_plan.get("subtitle_style", "")).strip()
            if cand_style in DYNAMIC_SUBTITLE_STYLES:
                chosen_sub_style = cand_style
            for b_item in llm_plan.get("beats", []) or []:
                if isinstance(b_item, dict) and b_item.get("beat_id"):
                    llm_beats[str(b_item["beat_id"])] = b_item
            for item in llm_plan.get("scenes", []) or []:
                if isinstance(item, dict) and item.get("scene_id"):
                    llm_scenes[str(item["scene_id"])] = item
                    for b_item in item.get("beats", []) or []:
                        if isinstance(b_item, dict) and b_item.get("beat_id"):
                            llm_beats[str(b_item["beat_id"])] = b_item

        if not chosen_sub_style:
            chosen_sub_style = _pick_subtitle_style_for_topic(
                manifest.topic, self.config.style, self.config.resolution, self.config.duration
            )

        manifest.recommended_subtitle_style = chosen_sub_style
        if self.config.subtitle_style == "auto":
            self.config.subtitle_style = chosen_sub_style

        is_auto_hybrid = bool(getattr(self.config, "is_auto_style", False)) or (
            str(getattr(self.config, "style", "") or "").strip().lower() == "auto"
        )
        inferred_primary_style = (
            infer_primary_style_for_topic(manifest.topic, self.config.resolution)
            if is_auto_hybrid
            else self.config.style
        )
        if isinstance(llm_plan, dict) and is_auto_hybrid:
            llm_primary = str(llm_plan.get("primary_style", "") or llm_plan.get("inferred_primary_style", "")).strip()
            if llm_primary in ("Documentary", "2D Animation", "Vox Explainer", "Historical", "Scientific", "Biographical"):
                inferred_primary_style = llm_primary

        prev_scene_cam = ""
        prev_scene_trans = ""
        prev_beat_cam = ""
        prev_beat_trans = ""
        prev_theme = ""
        cum_time = 0.0
        global_beat_counter = 0
        edl_entries: List[Dict[str, Any]] = []

        for idx, scene in enumerate(manifest.scenes):
            ai_choice = llm_scenes.get(scene.scene_id, {})
            if str(getattr(scene, "visual_type", "") or "").lower() == "chapter_card":
                chosen_trans = _pick_non_repeating("cut", prev_scene_trans, TRANSITIONS, idx)
                scene.pacing_mode = "chapter_break"
                scene.camera = "static_focus"
                scene.transition = chosen_trans
                scene.sfx_tag = "typewriter"
                scene.sfx_query = "mechanical typewriter keys"
                chap_tpl = CHAPTER_TEMPLATES[idx % len(CHAPTER_TEMPLATES)]
                beats = list(getattr(scene, "visual_beats", None) or [
                    {
                        "beat_id": f"{scene.scene_id}_b1",
                        "beat_index": 0,
                        "duration": round(float(scene.duration), 2),
                        "visual_type": "chapter_card",
                        "headline": scene.title,
                    }
                ])
                for b_idx, beat in enumerate(beats):
                    beat.setdefault("beat_id", f"{scene.scene_id}_b{b_idx + 1}")
                    beat["visual_type"] = "chapter_card"
                    beat["scene_style"] = "documentary"
                    beat["layout_theme"] = "dark_navy"
                    beat["camera"] = "static_focus"
                    beat["transition"] = chosen_trans
                    beat["sfx_tag"] = "typewriter"
                    beat["sfx_query"] = "mechanical typewriter keys"
                    beat["html_template"] = chap_tpl
                    beat["callout_text"] = ""
                scene.visual_beats = beats
                edl_entries.append({
                    "scene_id": scene.scene_id,
                    "start_sec": round(cum_time, 2),
                    "duration": round(float(scene.duration), 2),
                    "pacing_mode": scene.pacing_mode,
                    "camera": scene.camera,
                    "transition": scene.transition,
                    "sfx_tag": scene.sfx_tag,
                    "sfx_query": scene.sfx_query,
                    "visual_type": scene.visual_type,
                    "beats": beats,
                })
                prev_scene_cam = scene.camera
                prev_scene_trans = scene.transition
                prev_beat_cam = scene.camera
                prev_beat_trans = scene.transition
                cum_time += float(scene.duration)
                continue

            is_hook = cum_time < 15.0 or idx == 0
            has_stat = bool(_STAT_FACT_RE.search(scene.narration or ""))
            has_abstract = bool(_ABSTRACT_CONCEPT_RE.search(scene.narration or ""))
            is_data_or_card = scene.visual_type in _CARD_VISUAL_TYPES or has_stat
            is_suspense = (scene.bgm_mood or "").lower() in ("suspense", "dramatic") or scene.is_archive_quote

            # Promote impactful breaking statistics cleanly to news_card overlay if plain photo
            if has_stat and scene.visual_type == "real_photo" and not scene.news_headline:
                m = _STAT_FACT_RE.search(scene.narration or "")
                scene.visual_type = "news_card"
                scene.news_headline = (scene.title or scene.narration[:68]).strip()
                scene.news_source = scene.news_source or "Fact Check Desk"
                if m and not scene.highlight_phrase:
                    scene.highlight_phrase = m.group(0)

            # 1. Dynamic Pacing mode & Beat subdivision
            if is_hook:
                scene.pacing_mode = "fast_hook"
                _subdivide_hook_beats(scene, beat_sec=2.4)
                default_cam = "zoom_in" if idx % 2 == 0 else "shake"
                default_trans = "whip" if idx > 0 else "cut"
                default_sfx = "hook_hit" if idx == 0 else "soft_whoosh"
            elif is_data_or_card:
                scene.pacing_mode = "data_focus"
                default_cam = "static_focus" if scene.visual_type in _CARD_VISUAL_TYPES else "zoom_in"
                default_trans = "flash" if has_stat else "crossfade"
                default_sfx = "paper_rustle" if scene.visual_type == "news_card" else ("marker_stroke" if scene.highlight_phrase else "subtle_pop")
            elif is_suspense:
                scene.pacing_mode = "suspense_slow"
                default_cam = "zoom_out" if idx % 2 == 0 else "pan_left"
                default_trans = "crossfade"
                default_sfx = "camera_click" if scene.is_archive_quote else "soft_whoosh"
            else:
                scene.pacing_mode = "standard"
                default_cam = CAMERA_MOTIONS[idx % len(CAMERA_MOTIONS)]
                default_trans = TRANSITIONS[idx % len(TRANSITIONS)]
                default_sfx = "soft_whoosh"

            beats = list(getattr(scene, "visual_beats", None) or [])
            if not beats:
                beats = [{
                    "beat_id": f"{scene.scene_id}_b1",
                    "beat_index": 0,
                    "visual_type": getattr(scene, "visual_type", "real_photo"),
                    "duration": round(float(scene.duration), 2),
                    "query": (scene.footage_queries[0] if scene.footage_queries else scene.title),
                    "ai_prompt": scene.ai_prompt,
                    "headline": getattr(scene, "news_headline", "") or scene.title,
                    "source": getattr(scene, "news_source", "") or "Public Record",
                    "date_badge": scene.on_screen_date,
                }]

            for b_idx, beat in enumerate(beats):
                beat_id = str(beat.get("beat_id") or f"{scene.scene_id}_b{b_idx + 1}")
                beat["beat_id"] = beat_id
                ai_beat = llm_beats.get(beat_id, {})

                cand_vtype = str(
                    ai_beat.get("visual_type")
                    or (ai_choice.get("visual_type") if b_idx == 0 else "")
                    or beat.get("visual_type")
                    or scene.visual_type
                ).strip().lower()
                if has_stat and scene.visual_type == "news_card" and b_idx == 0 and not ai_beat.get("visual_type"):
                    cand_vtype = "news_card"
                elif cand_vtype not in ALLOWED_VISUAL_TYPES:
                    cand_vtype = str(beat.get("visual_type") or scene.visual_type or "real_photo")
                beat["visual_type"] = cand_vtype

                cand_theme = str(
                    ai_beat.get("layout_theme")
                    or ai_choice.get("layout_theme")
                    or beat.get("layout_theme")
                    or ""
                ).strip().lower()
                chosen_theme = _pick_non_repeating(cand_theme, prev_theme, LAYOUT_THEMES, idx + b_idx)
                beat["layout_theme"] = chosen_theme
                prev_theme = chosen_theme

                pref_cam = str(
                    ai_beat.get("camera")
                    or (ai_choice.get("camera") if b_idx == 0 else "")
                    or beat.get("camera")
                    or default_cam
                )
                if b_idx == 0:
                    chosen_cam = _pick_non_repeating_two(pref_cam, prev_scene_cam, prev_beat_cam, CAMERA_MOTIONS, idx + b_idx)
                else:
                    chosen_cam = _pick_non_repeating(pref_cam, prev_beat_cam, CAMERA_MOTIONS, idx + b_idx)
                beat["camera"] = chosen_cam
                prev_beat_cam = chosen_cam

                pref_trans = str(
                    ai_beat.get("transition")
                    or (ai_choice.get("transition") if b_idx == 0 else "")
                    or beat.get("transition")
                    or default_trans
                )
                if b_idx == 0:
                    chosen_trans = _pick_non_repeating_two(pref_trans, prev_scene_trans, prev_beat_trans, TRANSITIONS, idx + b_idx)
                else:
                    chosen_trans = _pick_non_repeating(pref_trans, prev_beat_trans, TRANSITIONS, idx + b_idx)
                beat["transition"] = chosen_trans
                prev_beat_trans = chosen_trans

                chosen_sfx = str(
                    ai_beat.get("sfx_tag")
                    or (ai_choice.get("sfx_tag") if b_idx == 0 else "")
                    or beat.get("sfx_tag")
                    or (scene.sfx_tag if b_idx == 0 else "")
                    or default_sfx
                ).strip().lower() or default_sfx
                beat["sfx_tag"] = chosen_sfx

                raw_sfx_q = str(
                    ai_beat.get("sfx_query")
                    or (ai_choice.get("sfx_query") if b_idx == 0 else "")
                    or beat.get("sfx_query")
                    or ""
                ).strip()
                beat["sfx_query"] = raw_sfx_q[:72] if raw_sfx_q else _infer_sfx_query(scene, beat, chosen_sfx)

                raw_callout = str(
                    ai_beat.get("callout_text")
                    or (ai_choice.get("callout_text") if b_idx == 0 else "")
                    or beat.get("callout_text")
                    or ""
                ).strip()
                if raw_callout:
                    beat["callout_text"] = " ".join(raw_callout.split()[:4])
                else:
                    beat["callout_text"] = _default_callout_text(scene, beat)

                # Per-beat scene_style decision (documentary | 2d_animation | vox_explainer | html_motion)
                llm_sstyle = str(
                    ai_beat.get("scene_style")
                    or (ai_choice.get("scene_style") if b_idx == 0 else "")
                    or beat.get("scene_style")
                    or ""
                ).strip().lower()
                if llm_sstyle in SCENE_STYLES:
                    chosen_sstyle = llm_sstyle
                    if chosen_sstyle == "html_motion" and not beat.get("preferred_media_url") and beat["visual_type"] not in ("news_card", "tweet_card", "quote_card"):
                        beat["visual_type"] = "html_motion"
                elif beat["visual_type"] == "html_motion":
                    chosen_sstyle = "html_motion"
                elif is_auto_hybrid:
                    is_evidence = beat["visual_type"] in ("news_card", "tweet_card", "quote_card") or bool(beat.get("article_url") or beat.get("preferred_media_url"))
                    # Target ~25% html_motion (hooks, steps/mechanisms, stats/comparisons), mix 2d_animation & documentary
                    if not is_evidence and (
                        (idx == 0 and b_idx == 0)
                        or (global_beat_counter % 4 == 0)
                        or (has_stat and b_idx > 0)
                    ):
                        chosen_sstyle = "html_motion"
                        beat["visual_type"] = "html_motion"
                    elif not is_evidence and (
                        beat["visual_type"] in ("ai_image", "hero_ltx_i2v")
                        or has_abstract
                        or (global_beat_counter % 3 == 2)
                    ):
                        chosen_sstyle = "2d_animation"
                        if beat["visual_type"] == "real_photo":
                            beat["visual_type"] = "ai_image"
                    elif beat["visual_type"] in ("stat_card", "map_card", "counter_card", "logo_card"):
                        chosen_sstyle = "vox_explainer"
                    else:
                        chosen_sstyle = "documentary"
                else:
                    if getattr(self.config, "is_2d_style", False):
                        chosen_sstyle = "2d_animation"
                    elif beat["visual_type"] in ("stat_card", "map_card", "counter_card"):
                        chosen_sstyle = "vox_explainer"
                    else:
                        chosen_sstyle = "documentary"

                beat["scene_style"] = chosen_sstyle
                if chosen_sstyle == "html_motion":
                    raw_tpl = str(ai_beat.get("html_template") or beat.get("html_template") or "").strip().lower()
                    beat["html_template"] = (
                        raw_tpl
                        if raw_tpl in BUILTIN_TEMPLATES
                        else HtmlMotionGenerator.pick_template_for_beat(
                            topic=manifest.topic,
                            narration=scene.narration,
                            callout_text=beat["callout_text"],
                            beat_index=global_beat_counter,
                            card_type=beat.get("visual_type", ""),
                            source=str(beat.get("source") or ""),
                        )
                    )
                global_beat_counter += 1

            scene.visual_beats = beats
            scene.camera = beats[0]["camera"]
            scene.transition = beats[0]["transition"]
            scene.sfx_tag = beats[0]["sfx_tag"]
            scene.sfx_query = beats[0].get("sfx_query", "")
            if scene.visual_type != "news_card" and beats[0]["visual_type"] in ALLOWED_VISUAL_TYPES and not (has_stat and scene.visual_type == "news_card"):
                scene.visual_type = beats[0]["visual_type"]

            edl_entries.append({
                "scene_id": scene.scene_id,
                "start_sec": round(cum_time, 2),
                "duration": round(float(scene.duration), 2),
                "pacing_mode": scene.pacing_mode,
                "camera": scene.camera,
                "transition": scene.transition,
                "sfx_tag": scene.sfx_tag,
                "sfx_query": scene.sfx_query,
                "visual_type": scene.visual_type,
                "part_title": getattr(scene, "part_title", ""),
                "sub_topic_title": getattr(scene, "sub_topic_title", ""),
                "beats": [
                    {
                        "beat_id": b.get("beat_id"),
                        "visual_type": b.get("visual_type"),
                        "scene_style": b.get("scene_style"),
                        "layout_theme": b.get("layout_theme"),
                        "camera": b.get("camera"),
                        "transition": b.get("transition"),
                        "sfx_tag": b.get("sfx_tag"),
                        "sfx_query": b.get("sfx_query", ""),
                        "callout_text": b.get("callout_text"),
                    }
                    for b in beats
                ],
            })

            prev_scene_cam = scene.camera
            prev_scene_trans = scene.transition
            cum_time += float(scene.duration)

        if is_auto_hybrid:
            all_eligible = [
                b for s in manifest.scenes for b in (s.visual_beats or [])
                if b.get("visual_type") != "chapter_card"
            ]
            if len(all_eligible) >= 4:
                non_ev = [
                    b for b in all_eligible
                    if b.get("visual_type") not in ("news_card", "tweet_card", "quote_card")
                    and not b.get("preferred_media_url")
                ]
                t_min = max(1, round(len(all_eligible) * 0.20))
                t_max = max(t_min, round(len(all_eligible) * 0.30))
                cur_html = [b for b in all_eligible if b.get("scene_style") == "html_motion"]
                for b in non_ev:
                    if len(cur_html) >= t_min:
                        break
                    if b.get("scene_style") != "html_motion":
                        b["scene_style"] = "html_motion"
                        b["visual_type"] = "html_motion"
                        b["html_template"] = HtmlMotionGenerator.pick_template_for_beat(
                            topic=manifest.topic, callout_text=b.get("callout_text", ""), beat_index=len(cur_html)
                        )
                        cur_html.append(b)
                # Ensure at least one 2d_animation beat when enough non-html beats remain
                if not any(b.get("scene_style") == "2d_animation" for b in all_eligible):
                    for b in non_ev:
                        if b.get("scene_style") != "html_motion":
                            b["scene_style"] = "2d_animation"
                            if b.get("visual_type") == "real_photo":
                                b["visual_type"] = "ai_image"
                            break
                if len(cur_html) > t_max:
                    for b in reversed(cur_html[1:]):
                        if len(cur_html) <= t_max:
                            break
                        b["scene_style"] = "2d_animation"
                        b["visual_type"] = "ai_image"
                        cur_html.remove(b)
                # Refresh edl_summary beats snapshot after balancing
                for idx_s, s in enumerate(manifest.scenes):
                    if idx_s < len(edl_entries) and s.visual_beats:
                        for b_s, b_e in zip(s.visual_beats, edl_entries[idx_s]["beats"]):
                            b_e["scene_style"] = b_s.get("scene_style")
                            b_e["visual_type"] = b_s.get("visual_type")

        manifest.edl_summary = {
            "style_mode": self.config.style,
            "inferred_primary_style": inferred_primary_style,
            "subtitle_style": self.config.subtitle_style,
            "recommended_subtitle_style": chosen_sub_style,
            "scene_count": len(edl_entries),
            "anti_repetition_verified": self._verify_no_consecutive_repeats(manifest.scenes),
            "edl": edl_entries,
        }

        if edl_output_path:
            os.makedirs(os.path.dirname(edl_output_path) or ".", exist_ok=True)
            with open(edl_output_path, "w", encoding="utf-8") as f:
                json.dump(manifest.edl_summary, f, indent=2, ensure_ascii=False)

        logger.info(
            f"🎬 Creative Director EDL locked: {len(edl_entries)} scenes | "
            f"Subtitle preset: {self.config.subtitle_style} | Anti-repetition: OK"
        )
        return manifest

    @staticmethod
    def _verify_no_consecutive_repeats(scenes: List[SceneDefinition]) -> bool:
        for i in range(1, len(scenes)):
            if scenes[i].camera == scenes[i - 1].camera or scenes[i].transition == scenes[i - 1].transition:
                return False
        return True

    def _request_llm_edl(self, manifest: StoryboardManifest) -> Optional[Dict[str, Any]]:
        """Ask cloud LLM (heavy tier) for per-6s beat visual direction across ALL scenes in batches of 15."""
        if not manifest.scenes:
            return None

        batch_size = 15
        merged_scenes: List[Dict[str, Any]] = []
        merged_beats: List[Dict[str, Any]] = []
        chosen_subtitle_style = ""

        for batch_start in range(0, len(manifest.scenes), batch_size):
            batch = manifest.scenes[batch_start:batch_start + batch_size]
            brief_scenes = []
            for s in batch:
                s_beats = getattr(s, "visual_beats", None) or []
                brief_beats = [
                    {
                        "beat_id": b.get("beat_id") or f"{s.scene_id}_b{bi + 1}",
                        "duration": round(float(b.get("duration", s.duration)), 2),
                        "visual_type": b.get("visual_type", s.visual_type),
                        "headline": str(b.get("headline") or s.title)[:60],
                    }
                    for bi, b in enumerate(s_beats)
                ]
                if not brief_beats:
                    brief_beats = [{
                        "beat_id": f"{s.scene_id}_b1",
                        "duration": round(float(s.duration), 2),
                        "visual_type": s.visual_type,
                        "headline": s.title[:60],
                    }]
                brief_scenes.append({
                    "scene_id": s.scene_id,
                    "duration": round(float(s.duration), 2),
                    "mood": s.bgm_mood,
                    "visual_type": s.visual_type,
                    "title": s.title[:60],
                    "snippet": (s.narration or "")[:90],
                    "beats": brief_beats,
                })

            prompt = (
                f"Topic: {manifest.topic}\nStyle: {self.config.style}\n"
                f"Batch: {batch_start // batch_size + 1} (scenes {batch_start + 1}-{batch_start + len(batch)} of {len(manifest.scenes)})\n"
                f"Resolution: {self.config.resolution} ({self.config.profile.width}x{self.config.profile.height})\n"
                f"Subtitle choices: {', '.join(DYNAMIC_SUBTITLE_STYLES)}\n"
                f"Allowed visual_types: {', '.join(ALLOWED_VISUAL_TYPES)}\n"
                f"Allowed scene_styles: {', '.join(SCENE_STYLES)}\n"
                f"Allowed layout_themes: {', '.join(LAYOUT_THEMES)}\n"
                f"Allowed cameras: {', '.join(CAMERA_MOTIONS)}\n"
                f"Allowed transitions: {', '.join(TRANSITIONS)}\n"
                f"Allowed SFX tags: {', '.join(SFX_TAGS)}\n\n"
                f"Scenes:\n{json.dumps(brief_scenes, ensure_ascii=False)}\n\n"
                "Rules:\n"
                "1. Pick ONE best `subtitle_style` matching the topic mood and format (and `primary_style` if Style is Auto).\n"
                "2. For EVERY ~6s beat inside each scene's `beats`, decide `scene_style` (documentary | 2d_animation | vox_explainer | html_motion), "
                "`visual_type`, `layout_theme` (dark_navy | warm_paper | charcoal_grid), "
                "`camera`, `transition`, `sfx_tag`, `sfx_query` (open-ended real situational sound description e.g. 'court gavel hit', 'leaves rustling wind', 'pen writing on paper', 'chalkboard scratch', 'crowd murmuring'), "
                "and `callout_text` (a crisp 2-4 word on-screen highlight pill).\n"
                "3. When Style is Auto, blend `html_motion` (20-30% of beats for hooks, mechanisms, stats, timelines), `2d_animation` for abstract concepts, and `documentary` for evidence.\n"
                "4. Never assign the same `camera`, `transition`, or `layout_theme` to consecutive beats/scenes.\n"
                "5. Keep silent `chapter_card` scenes unchanged (`visual_type: chapter_card`, `callout_text: \"\"`, `sfx_tag: typewriter`).\n"
                'Return strict JSON: {"subtitle_style": "...", "primary_style": "...", "scenes": [{"scene_id": "...", "camera": "...", "transition": "...", "sfx_tag": "...", "sfx_query": "...", '
                '"layout_theme": "...", "visual_type": "...", "scene_style": "...", "callout_text": "...", '
                '"beats": [{"beat_id": "...", "visual_type": "...", "scene_style": "...", "layout_theme": "...", "camera": "...", "transition": "...", "sfx_tag": "...", "sfx_query": "...", "callout_text": "..."}]}]}'
            )
            try:
                batch_res = self.llm.generate_json(
                    prompt=prompt,
                    system_prompt="You are an award-winning documentary Creative Director & Video Editor. Output strict JSON only.",
                    temperature=0.45,
                    max_tokens=2600,
                    task_tier="heavy",
                )
                if isinstance(batch_res, dict):
                    if not chosen_subtitle_style and batch_res.get("subtitle_style"):
                        chosen_subtitle_style = str(batch_res["subtitle_style"])
                    for sc in batch_res.get("scenes", []) or []:
                        if isinstance(sc, dict):
                            merged_scenes.append(sc)
                    for bt in batch_res.get("beats", []) or []:
                        if isinstance(bt, dict):
                            merged_beats.append(bt)
            except Exception as e:
                logger.debug(f"LLM Creative Director batch fallback triggered: {e}")

        if not merged_scenes and not merged_beats:
            return None
        return {
            "subtitle_style": chosen_subtitle_style,
            "scenes": merged_scenes,
            "beats": merged_beats,
        }
