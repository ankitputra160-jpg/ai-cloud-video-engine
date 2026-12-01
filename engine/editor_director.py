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

from engine.config import PipelineConfig
from engine.llm_client import UnifiedLLMClient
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
)

DYNAMIC_SUBTITLE_STYLES: Tuple[str, ...] = (
    "karaoke_word_highlight",
    "cinematic_clean_box",
    "bold_impact_pop",
    "yellow_documentary_classic",
    "minimal_lower_third",
)

_CARD_VISUAL_TYPES = {"news_card", "tweet_card", "quote_card", "logo_card", "counter_card", "data_chart", "map_route"}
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
        """Produce and apply an Edit Decision List (EDL) with anti-repetition & dynamic pacing."""
        llm_plan = self._request_llm_edl(manifest) if self.llm.is_llm_available() else None
        llm_scenes: Dict[str, Dict[str, Any]] = {}
        chosen_sub_style = ""

        if isinstance(llm_plan, dict):
            cand_style = str(llm_plan.get("subtitle_style", "")).strip()
            if cand_style in DYNAMIC_SUBTITLE_STYLES:
                chosen_sub_style = cand_style
            for item in llm_plan.get("scenes", []) or []:
                if isinstance(item, dict) and item.get("scene_id"):
                    llm_scenes[str(item["scene_id"])] = item

        if not chosen_sub_style:
            chosen_sub_style = _pick_subtitle_style_for_topic(
                manifest.topic, self.config.style, self.config.resolution, self.config.duration
            )

        manifest.recommended_subtitle_style = chosen_sub_style
        if self.config.subtitle_style == "auto":
            self.config.subtitle_style = chosen_sub_style

        prev_cam = ""
        prev_trans = ""
        cum_time = 0.0
        edl_entries: List[Dict[str, Any]] = []

        for idx, scene in enumerate(manifest.scenes):
            ai_choice = llm_scenes.get(scene.scene_id, {})
            is_hook = cum_time < 15.0 or idx == 0
            has_stat = bool(_STAT_FACT_RE.search(scene.narration or ""))
            is_data_or_card = scene.visual_type in _CARD_VISUAL_TYPES or has_stat
            is_suspense = (scene.bgm_mood or "").lower() in ("suspense", "dramatic") or scene.is_archive_quote

            # 1. Dynamic Pacing mode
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

            # 2. Enforce strict Anti-Repetition across consecutive scenes
            chosen_cam = _pick_non_repeating(
                str(ai_choice.get("camera", "") or default_cam),
                prev_cam,
                CAMERA_MOTIONS,
                idx,
            )
            chosen_trans = _pick_non_repeating(
                str(ai_choice.get("transition", "") or default_trans),
                prev_trans,
                TRANSITIONS,
                idx,
            )
            chosen_sfx = str(ai_choice.get("sfx_tag", "") or scene.sfx_tag or default_sfx).strip().lower()
            if not chosen_sfx:
                chosen_sfx = default_sfx

            scene.camera = chosen_cam
            scene.transition = chosen_trans
            scene.sfx_tag = chosen_sfx

            # 3. Promote impactful breaking statistics cleanly to news_card overlay if plain photo
            if has_stat and scene.visual_type == "real_photo" and not scene.news_headline:
                m = _STAT_FACT_RE.search(scene.narration or "")
                scene.visual_type = "news_card"
                scene.news_headline = (scene.title or scene.narration[:68]).strip()
                scene.news_source = scene.news_source or "Fact Check Desk"
                if m and not scene.highlight_phrase:
                    scene.highlight_phrase = m.group(0)

            edl_entries.append({
                "scene_id": scene.scene_id,
                "start_sec": round(cum_time, 2),
                "duration": round(float(scene.duration), 2),
                "pacing_mode": scene.pacing_mode,
                "camera": scene.camera,
                "transition": scene.transition,
                "sfx_tag": scene.sfx_tag,
                "visual_type": scene.visual_type,
            })

            prev_cam = scene.camera
            prev_trans = scene.transition
            cum_time += float(scene.duration)

        manifest.edl_summary = {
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
        """Ask cloud LLM (heavy tier) for creative subtitle preset & scene-by-scene pacing."""
        try:
            brief_scenes = [
                {
                    "scene_id": s.scene_id,
                    "duration": round(float(s.duration), 2),
                    "mood": s.bgm_mood,
                    "visual_type": s.visual_type,
                    "title": s.title[:60],
                    "snippet": (s.narration or "")[:90],
                }
                for s in manifest.scenes[:28]
            ]
            prompt = (
                f"Topic: {manifest.topic}\nStyle: {self.config.style}\n"
                f"Resolution: {self.config.resolution} ({self.config.profile.width}x{self.config.profile.height})\n"
                f"Subtitle choices: {', '.join(DYNAMIC_SUBTITLE_STYLES)}\n"
                f"Allowed cameras: {', '.join(CAMERA_MOTIONS)}\n"
                f"Allowed transitions: {', '.join(TRANSITIONS)}\n"
                f"Allowed SFX tags: {', '.join(SFX_TAGS)}\n\n"
                f"Scenes:\n{json.dumps(brief_scenes, ensure_ascii=False)}\n\n"
                "Rules:\n"
                "1. Pick ONE best `subtitle_style` matching the topic mood and format.\n"
                "2. Never assign the same `camera` or `transition` to two consecutive scenes.\n"
                "3. Keep first 15s aggressive/fast (`zoom_in`, `shake`, `whip`, `hook_hit`), slow down on suspense/quotes.\n"
                'Return strict JSON: {"subtitle_style": "...", "scenes": [{"scene_id": "...", "camera": "...", "transition": "...", "sfx_tag": "..."}]}'
            )
            return self.llm.generate_json(
                prompt=prompt,
                system_prompt="You are an award-winning documentary Creative Director & Video Editor. Output strict JSON only.",
                temperature=0.45,
                max_tokens=1800,
                task_tier="heavy",
            )
        except Exception as e:
            logger.debug(f"LLM Creative Director fallback triggered: {e}")
            return None
