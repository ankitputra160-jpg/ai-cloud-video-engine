"""
engine/storyboard.py - Module 2: HookAndBeatArchitect & Multi-Cut Storyboard Schema
Splits audio-stable 12-16s scenes into 3-5s fast-cut visual micro-beats following the
45% Real Photos : 25% Playwright Motion Cards : 25% FLUX AI Images : 5% Hero LTX I2V ratio.
Preserves full JSON backward compatibility with earlier storyboards.
"""
import json
import re
from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional

from engine.scriptwriter import (
    ANTI_VIRTUAL_NEGATIVE_PROMPT,
    ANTI_VIRTUAL_PROMPT_SUFFIX,
    DocumentaryScript,
    ScriptChapter,
)


@dataclass
class SceneDefinition:
    scene_id: str
    chapter_index: int
    title: str
    narration: str
    visual_description: str
    footage_queries: List[str]
    ai_prompt: str
    duration: float
    transition: str
    bgm_mood: str
    sfx_tag: str
    subtitle_text: str

    # 2D & Motion Direction metadata
    layout: str = "hero"
    camera: str = "push_in"
    on_screen_date: str = ""
    preferred_media_url: Optional[str] = None

    # v3.0 Expressive Prosody, Speak/Show Sync & 3-5s Sub-Beats
    tagged_narration: str = ""
    tts_text: str = ""
    speak_words: List[str] = field(default_factory=list)
    display_spans: List[Dict[str, Any]] = field(default_factory=list)
    visual_type: str = "real_photo"
    negative_prompt: str = ANTI_VIRTUAL_NEGATIVE_PROMPT
    is_pattern_interrupt: bool = False
    is_archive_quote: bool = False
    news_headline: str = ""
    news_source: str = ""
    news_url: str = ""
    quote_speaker: str = ""
    quote_handle: str = ""
    highlight_phrase: str = ""
    stat_value: str = ""
    entities_spoken: List[str] = field(default_factory=list)
    speech_end_sec: Optional[float] = None
    pause_after_sec: float = 0.0
    visual_beats: List[Dict[str, Any]] = field(default_factory=list)

    # Hierarchical narrative outline + situational SFX metadata
    part_number: int = 0
    part_title: str = ""
    sub_topic_title: str = ""
    question_to_answer: str = ""
    sfx_query: str = ""

    # Asset & Word-Timing tracking populated during Audio-First & Visual stages
    subtitle_style: str = ""
    pacing_mode: str = "standard"
    video_asset_path: Optional[str] = None
    voice_asset_path: Optional[str] = None
    sfx_asset_path: Optional[str] = None
    asset_source: Optional[str] = None
    word_timings: List[Dict[str, Any]] = field(default_factory=list)


@dataclass
class StoryboardManifest:
    topic: str
    language: str
    target_duration: int
    scenes: List[SceneDefinition] = field(default_factory=list)
    style: str = "Documentary"
    thumbnail_hook: str = ""
    recommended_subtitle_style: str = ""
    edl_summary: Dict[str, Any] = field(default_factory=dict)

    @property
    def total_duration(self) -> float:
        return sum(s.duration for s in self.scenes)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "topic": self.topic,
            "language": self.language,
            "style": self.style,
            "thumbnail_hook": self.thumbnail_hook,
            "recommended_subtitle_style": self.recommended_subtitle_style,
            "edl_summary": self.edl_summary,
            "target_duration": self.target_duration,
            "total_duration": self.total_duration,
            "scene_count": len(self.scenes),
            "scenes": [asdict(s) for s in self.scenes],
        }

    def save_json(self, filepath: str):
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2, ensure_ascii=False)

    @classmethod
    def load_json(cls, filepath: str) -> "StoryboardManifest":
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
        valid_fields = SceneDefinition.__dataclass_fields__.keys()
        scenes = [
            SceneDefinition(**{k: v for k, v in s.items() if k in valid_fields})
            for s in data["scenes"]
        ]
        return cls(
            topic=data["topic"],
            language=data["language"],
            target_duration=data["target_duration"],
            style=data.get("style", "Documentary"),
            thumbnail_hook=data.get("thumbnail_hook", ""),
            recommended_subtitle_style=data.get("recommended_subtitle_style", ""),
            edl_summary=data.get("edl_summary", {}),
            scenes=scenes,
        )


class StoryboardEngine:
    """HookAndBeatArchitect: plans 3-5s hybrid visual beats inside stable 12-16s scenes."""

    TRANSITIONS = ["fade", "dissolve", "crossfade", "wipeleft", "slideup"]
    SFX_POOL = {
        "mysterious": "deep_sub_hit",
        "curious": "soft_whoosh",
        "intense": "deep_sub_hit",
        "focused": "subtle_pop",
        "inspiring": "soft_whoosh",
        "epic": "deep_sub_hit",
    }

    # Strict 45 : 25 : 25 : 5 cadence pattern across every 20 beats + Tweet/Logo/Counter studio cards
    HYBRID_BEAT_CYCLE = (
        "hero_ltx_i2v",   # 1 (5% hero)
        "real_photo",     # 2
        "news_card",      # 3
        "logo_card",      # 4 (brand/entity recognition)
        "real_photo",     # 5
        "tweet_card",     # 6 (authentic X/social proof card)
        "real_photo",     # 7
        "ai_image",       # 8
        "counter_card",   # 9 (big stat counter)
        "real_photo",     # 10
        "real_photo",     # 11
        "ai_image",       # 12
        "news_card",      # 13
        "real_photo",     # 14
        "map_card",       # 15
        "real_photo",     # 16
        "quote_card",     # 17
        "real_photo",     # 18
        "ai_image",       # 19
        "real_photo",     # 20
    )

    @staticmethod
    def compute_scene_count(target_duration: int) -> int:
        if target_duration <= 15:
            return 2
        if target_duration <= 35:
            return 3
        if target_duration <= 90:
            return max(4, round(target_duration / 15))
        return min(120, max(6, round(target_duration / 13)))

    @classmethod
    def plan_structure(
        cls,
        dossier: Any,
        target_duration: int,
        num_scenes: Optional[int] = None,
        outline: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        """Structure-First Beat Planner driven by StoryOutlinePlanner (Main Parts + Sub-Topics)."""
        facts = getattr(dossier, "key_facts", None) or [getattr(dossier, "summary", "")]
        news_items = getattr(dossier, "news_items", None) or []
        quotes = getattr(dossier, "verified_quotes", None) or []
        timeline = getattr(dossier, "timeline", None) or []
        entities = getattr(dossier, "entities", None) or [getattr(dossier, "english_title", "") or getattr(dossier, "topic", "")]

        if outline is None and num_scenes is None:
            from engine.outline import StoryOutlinePlanner
            from engine.text.devanagari import contains_devanagari

            sample_txt = " ".join([str(getattr(dossier, "title", "")), str(facts[0] if facts else "")])
            lang_guess = "hi" if contains_devanagari(sample_txt) else "en"
            outline = StoryOutlinePlanner(language=lang_guess).plan_outline(dossier, target_duration)

        if outline is not None and getattr(outline, "main_parts", None) and num_scenes is None:
            plan: List[Dict[str, Any]] = []
            parts = list(outline.main_parts)
            total_sub = sum(len(p.sub_topics) for p in parts) or 1
            base_sec = target_duration / max(1, total_sub)
            beat_seq = 0
            placed_tweet = False
            placed_news = False

            for p_idx, part in enumerate(parts):
                if target_duration >= 45:
                    plan.append({
                        "index": len(plan),
                        "visual_type": "chapter_card",
                        "target_seconds": 2.8,
                        "date_badge": "",
                        "entity": str(entities[p_idx % len(entities)] if entities else ""),
                        "headline": part.part_title,
                        "source": "Chapter Break",
                        "news_url": "",
                        "quote_speaker": "",
                        "quote_handle": "",
                        "highlight_phrase": "",
                        "stat_value": "",
                        "pause_after_sec": 0.0,
                        "is_archive_quote": False,
                        "part_number": part.part_number,
                        "part_title": part.part_title,
                        "sub_topic_title": "",
                        "question_to_answer": "",
                        "mood": part.visual_mood or "focused",
                    })

                for s_idx, sub in enumerate(part.sub_topics):
                    fact = str(facts[beat_seq % len(facts)] if facts else "")
                    entity = str(entities[beat_seq % len(entities)] if entities else "")
                    date_tag = str(timeline[beat_seq % len(timeline)].get("year", "") if (timeline and beat_seq % 2 == 1) else "")
                    stat_match = re.search(
                        r"(₹\s*[\d,.]+\s*(?:Cr|Lakh|करोड़|लाख)?|\$[\d,.]+\s*[BMK]?|\d+(?:\.\d+)?%|\d{4})",
                        fact,
                        re.IGNORECASE,
                    )
                    stat_val = stat_match.group(0).strip() if stat_match else ""

                    visual_type = str(getattr(sub, "suggested_visual_type", "") or "real_photo").strip().lower()
                    if beat_seq == 0:
                        visual_type = "hero_ltx_i2v"
                    elif quotes and not placed_tweet and (visual_type == "tweet_card" or beat_seq >= 1):
                        visual_type = "tweet_card"
                        placed_tweet = True
                    elif news_items and not placed_news and (visual_type == "news_card" or beat_seq >= 2):
                        visual_type = "news_card"
                        placed_news = True

                    headline = ""
                    source = ""
                    news_url = ""
                    speaker = ""
                    handle = ""
                    highlight_phrase = ""
                    pause_after = 0.0

                    if visual_type in ("tweet_card", "quote_card") and quotes:
                        q = quotes[beat_seq % len(quotes)]
                        speaker = str(q.get("speaker") or entity or "Verified Source")
                        clean_sp = re.sub(r"[^a-zA-Z0-9]", "", speaker.lower())[:16] or "official"
                        handle = f"@{clean_sp}"
                        headline = str(q.get("quote") or fact)
                        highlight_phrase = " ".join(headline.split()[:6])
                        source = "X (Twitter)" if visual_type == "tweet_card" else speaker
                        pause_after = 1.2 if max(base_sec, float(sub.target_sec)) >= 8.0 else 0.0
                    elif visual_type == "news_card" and news_items:
                        ni = news_items[beat_seq % len(news_items)]
                        headline = str(ni.get("headline") or fact)
                        source = str(ni.get("source") or "Press Record")
                        news_url = str(ni.get("url") or "")
                        date_tag = str(ni.get("date") or date_tag)
                        highlight_phrase = " ".join(headline.split()[:6])
                        pause_after = 1.1 if max(base_sec, float(sub.target_sec)) >= 8.0 else 0.0
                    elif visual_type == "counter_card":
                        if not stat_val:
                            stat_val = "100%"
                        headline = fact
                        highlight_phrase = stat_val
                    elif visual_type == "logo_card":
                        headline = fact
                    else:
                        headline = sub.sub_title or fact

                    target_s = float(getattr(sub, "target_sec", 0.0) or base_sec)
                    if visual_type in ("tweet_card", "news_card", "quote_card") and target_duration >= 25:
                        target_s = max(target_s, 5.5)

                    plan.append({
                        "index": len(plan),
                        "visual_type": visual_type,
                        "target_seconds": round(target_s, 3),
                        "date_badge": date_tag,
                        "entity": entity,
                        "headline": headline,
                        "source": source,
                        "news_url": news_url,
                        "quote_speaker": speaker,
                        "quote_handle": handle,
                        "highlight_phrase": highlight_phrase or (" ".join(fact.split()[:5]) if fact else ""),
                        "stat_value": stat_val,
                        "pause_after_sec": pause_after,
                        "is_archive_quote": visual_type in ("tweet_card", "quote_card"),
                        "part_number": part.part_number,
                        "part_title": part.part_title,
                        "sub_topic_title": sub.sub_title,
                        "question_to_answer": sub.question_to_answer,
                        "mood": part.visual_mood or "curious",
                    })
                    beat_seq += 1

            # Normalize non-chapter-card durations cleanly to match target_duration
            sum_s = sum(p["target_seconds"] for p in plan) or target_duration
            if abs(sum_s - target_duration) > 0.5:
                fixed_s = sum(p["target_seconds"] for p in plan if p.get("visual_type") == "chapter_card")
                flex_s = sum(p["target_seconds"] for p in plan if p.get("visual_type") != "chapter_card") or target_duration
                rem_target = max(flex_s * 0.5, target_duration - fixed_s)
                ratio = rem_target / flex_s
                for p in plan:
                    if p.get("visual_type") != "chapter_card":
                        p["target_seconds"] = round(max(2.5, p["target_seconds"] * ratio), 3)
            return plan

        n = num_scenes or cls.compute_scene_count(target_duration)
        base_sec = target_duration / max(1, n)

        plan: List[Dict[str, Any]] = []
        for idx in range(n):
            fact = str(facts[idx % len(facts)] if facts else "")
            entity = str(entities[idx % len(entities)] if entities else "")
            date_tag = str(timeline[idx % len(timeline)].get("year", "") if (timeline and idx % 2 == 1) else "")
            stat_match = re.search(r"(₹\s*[\d,.]+\s*(?:Cr|Lakh|करोड़|लाख)?|\$[\d,.]+\s*[BMK]?|\d+(?:\.\d+)?%|\d{4})", fact, re.IGNORECASE)
            stat_val = stat_match.group(0).strip() if stat_match else ""

            visual_type = "real_photo"
            headline = ""
            source = ""
            news_url = ""
            speaker = ""
            handle = ""
            highlight_phrase = ""
            pause_after = 0.0

            is_chapter_break = (
                target_duration >= 90
                and n >= 8
                and idx in (5, 11, 17, 23, 29, 35, 41, 47, 53, 59, 65, 71, 77, 83, 89)
            )
            if is_chapter_break:
                part_num = (idx // 6) + 2
                visual_type = "chapter_card"
                headline = f"भाग {part_num}: {(entity or fact[:32]).strip()}"
                plan.append({
                    "index": idx,
                    "visual_type": "chapter_card",
                    "target_seconds": 2.8,
                    "date_badge": date_tag,
                    "entity": entity,
                    "headline": headline,
                    "source": "Chapter Break",
                    "news_url": "",
                    "quote_speaker": "",
                    "quote_handle": "",
                    "highlight_phrase": "",
                    "stat_value": "",
                    "pause_after_sec": 0.0,
                    "is_archive_quote": False,
                })
                continue

            if idx == 0 or idx % 12 == 0:
                visual_type = "hero_ltx_i2v"
            elif quotes and (idx % 5 == 2 or (n >= 4 and idx == 2)):
                visual_type = "tweet_card"
                q = quotes[idx % len(quotes)]
                speaker = str(q.get("speaker") or entity or "Verified Source")
                clean_sp = re.sub(r"[^a-zA-Z0-9]", "", speaker.lower())[:16] or "official"
                handle = f"@{clean_sp}"
                headline = str(q.get("quote") or fact)
                highlight_phrase = " ".join(headline.split()[:6])
                source = "X (Twitter)"
                pause_after = 1.2 if base_sec >= 8.0 else 0.0
            elif news_items and idx % 4 == 1:
                visual_type = "news_card"
                ni = news_items[idx % len(news_items)]
                headline = str(ni.get("headline") or fact)
                source = str(ni.get("source") or "Press Record")
                news_url = str(ni.get("url") or "")
                date_tag = str(ni.get("date") or date_tag)
                highlight_phrase = " ".join(headline.split()[:6])
                pause_after = 1.1 if base_sec >= 8.0 else 0.0
            elif stat_val and idx % 6 == 4:
                visual_type = "counter_card"
                headline = fact
                highlight_phrase = stat_val
            elif entity and idx % 6 == 3:
                visual_type = "logo_card"
                headline = fact

            # Enforce human-readable hold duration (>= 5.5s) on evidence cards when overall pacing permits
            target_s = base_sec
            if visual_type in ("tweet_card", "news_card", "quote_card") and target_duration >= 25:
                target_s = max(base_sec, 5.5)

            plan.append({
                "index": idx,
                "visual_type": visual_type,
                "target_seconds": round(target_s, 3),
                "date_badge": date_tag,
                "entity": entity,
                "headline": headline,
                "source": source,
                "news_url": news_url,
                "quote_speaker": speaker,
                "quote_handle": handle,
                "highlight_phrase": highlight_phrase or (" ".join(fact.split()[:5]) if fact else ""),
                "stat_value": stat_val,
                "pause_after_sec": pause_after,
                "is_archive_quote": visual_type in ("tweet_card", "quote_card"),
            })

        # Normalize planned durations smoothly to match target_duration (keep chapter cards locked at 2.5-3.0s)
        sum_s = sum(p["target_seconds"] for p in plan) or target_duration
        if abs(sum_s - target_duration) > 0.5:
            fixed_s = sum(p["target_seconds"] for p in plan if p.get("visual_type") == "chapter_card")
            flex_s = sum(p["target_seconds"] for p in plan if p.get("visual_type") != "chapter_card") or target_duration
            rem_target = max(flex_s * 0.5, target_duration - fixed_s)
            ratio = rem_target / flex_s
            for p in plan:
                if p.get("visual_type") != "chapter_card":
                    p["target_seconds"] = round(max(2.5, p["target_seconds"] * ratio), 3)
        return plan

    def generate_storyboard(self, script: DocumentaryScript) -> StoryboardManifest:
        """Transform narrative chapters into executable multi-beat documentary scenes."""
        scenes: List[SceneDefinition] = []
        base_subject = (script.english_title or script.topic).strip()
        pad_width = 3 if len(script.chapters) >= 100 else 2
        beat_counter = 0

        for idx, chapter in enumerate(script.chapters):
            scene_num = idx + 1
            scene_id = f"scene_{scene_num:0{pad_width}d}"

            queries = self._generate_search_queries(base_subject, chapter, idx)
            ai_prompt = chapter.visual_prompt_2d or (
                f"Cinematic documentary visual of {base_subject}, {chapter.visual_intent}, {ANTI_VIRTUAL_PROMPT_SUFFIX}"
            )

            if str(getattr(chapter, "visual_type", "")).lower() == "chapter_card":
                card_dur = round(max(2.5, min(3.0, float(chapter.target_seconds or 2.8))), 3)
                chap_title = chapter.part_title or chapter.news_headline or chapter.title
                p_num = int(getattr(chapter, "part_number", 0) or 0)
                scenes.append(SceneDefinition(
                    scene_id=scene_id,
                    chapter_index=chapter.chapter_index,
                    title=chap_title,
                    narration="",
                    visual_description=f"Silent chapter title break: {chap_title}",
                    footage_queries=queries,
                    ai_prompt=ai_prompt,
                    duration=card_dur,
                    transition="cut",
                    bgm_mood=chapter.mood,
                    sfx_tag="typewriter",
                    sfx_query="mechanical typewriter keys",
                    subtitle_text="",
                    layout="title_card",
                    camera="static_focus",
                    on_screen_date=chapter.on_screen_date or (f"PART {p_num}" if p_num else ""),
                    tagged_narration="",
                    tts_text="",
                    speak_words=[],
                    display_spans=[],
                    visual_type="chapter_card",
                    negative_prompt=ANTI_VIRTUAL_NEGATIVE_PROMPT,
                    news_headline=chap_title,
                    news_source="Chapter Break",
                    part_number=p_num,
                    part_title=chap_title,
                    sub_topic_title="",
                    question_to_answer="",
                    visual_beats=[{
                        "beat_id": f"{scene_id}_b1",
                        "visual_type": "chapter_card",
                        "layout_theme": "dark_navy",
                        "duration": card_dur,
                        "camera": "static_focus",
                        "transition": "cut",
                        "sfx_tag": "typewriter",
                        "sfx_query": "mechanical typewriter keys",
                        "callout_text": "",
                        "headline": chap_title,
                        "part_number": p_num,
                        "part_title": chap_title,
                        "sub_topic_title": "",
                        "source": "Chapter Break",
                        "date_badge": chapter.on_screen_date or (f"PART {p_num}" if p_num else ""),
                        "asset_path": None,
                    }],
                ))
                continue

            transition = self.TRANSITIONS[idx % len(self.TRANSITIONS)]
            sfx = self._sfx_for_visual(chapter.visual_type, chapter.mood, is_hook=(idx == 0))

            # Dhruv Rathee readability hold: evidence proof cards need >= 5.5s to establish, highlight, and zoom!
            is_evidence_card = chapter.visual_type in ("tweet_card", "news_card", "quote_card", "counter_card", "logo_card")
            if is_evidence_card and chapter.target_seconds <= 8.5:
                n_sub = 1
            elif is_evidence_card:
                n_sub = 2
            else:
                n_sub = max(1, min(4, int(round(max(3.5, chapter.target_seconds) / 4.2))))

            sub_beats: List[Dict[str, Any]] = []
            for b in range(n_sub):
                if is_evidence_card and n_sub == 2:
                    sub_dur = round(max(5.5, chapter.target_seconds * 0.62) if b == 0 else max(2.2, chapter.target_seconds * 0.38), 3)
                else:
                    sub_dur = round(chapter.target_seconds / n_sub, 3)

                cycle_type = self.HYBRID_BEAT_CYCLE[beat_counter % len(self.HYBRID_BEAT_CYCLE)]
                if idx == 0 and b == 0:
                    cycle_type = "hero_ltx_i2v"
                elif b == 0 and chapter.visual_type != "real_photo":
                    cycle_type = chapter.visual_type

                beat_sfx = self._sfx_for_visual(cycle_type, chapter.mood, is_hook=(idx == 0 and b == 0))
                sub_beats.append({
                    "beat_id": f"{scene_id}_b{b + 1}",
                    "visual_type": cycle_type,
                    "duration": sub_dur,
                    "camera": ("push_in" if b % 2 == 0 else "pan_right"),
                    "query": queries[b % len(queries)],
                    "ai_prompt": f"{ai_prompt}, dynamic angle variation {b + 1}",
                    "sfx_tag": beat_sfx,
                    "headline": chapter.news_headline or chapter.title,
                    "source": chapter.news_source or "Archival Desk",
                    "article_url": getattr(chapter, "news_url", ""),
                    "quote_speaker": chapter.quote_speaker,
                    "quote_handle": getattr(chapter, "quote_handle", ""),
                    "highlight_phrase": getattr(chapter, "highlight_phrase", ""),
                    "stat_value": getattr(chapter, "stat_value", ""),
                    "entities": list(getattr(chapter, "entities_spoken", [])),
                    "date_badge": chapter.on_screen_date,
                    "part_number": int(getattr(chapter, "part_number", 0) or 0),
                    "part_title": str(getattr(chapter, "part_title", "") or ""),
                    "sub_topic_title": str(getattr(chapter, "sub_topic_title", "") or ""),
                    "question_to_answer": str(getattr(chapter, "question_to_answer", "") or ""),
                    "asset_path": None,
                })
                beat_counter += 1

            scenes.append(SceneDefinition(
                scene_id=scene_id,
                chapter_index=chapter.chapter_index,
                title=chapter.title,
                narration=chapter.narration,
                visual_description=chapter.visual_intent,
                footage_queries=queries,
                ai_prompt=ai_prompt,
                duration=round(chapter.target_seconds, 3),
                transition=transition,
                bgm_mood=chapter.mood,
                sfx_tag=sfx,
                subtitle_text=chapter.narration,
                layout=chapter.layout,
                camera=chapter.camera,
                on_screen_date=chapter.on_screen_date,
                tagged_narration=chapter.tagged_narration or chapter.narration,
                tts_text=chapter.tts_text or chapter.narration,
                speak_words=list(chapter.speak_words),
                display_spans=list(chapter.display_spans),
                visual_type=chapter.visual_type,
                negative_prompt=ANTI_VIRTUAL_NEGATIVE_PROMPT,
                is_pattern_interrupt=chapter.is_pattern_interrupt,
                is_archive_quote=chapter.is_archive_quote,
                news_headline=chapter.news_headline,
                news_source=chapter.news_source,
                news_url=getattr(chapter, "news_url", ""),
                quote_speaker=chapter.quote_speaker,
                quote_handle=getattr(chapter, "quote_handle", ""),
                highlight_phrase=getattr(chapter, "highlight_phrase", ""),
                stat_value=getattr(chapter, "stat_value", ""),
                entities_spoken=list(getattr(chapter, "entities_spoken", [])),
                pause_after_sec=float(getattr(chapter, "pause_after_sec", 0.0)),
                part_number=int(getattr(chapter, "part_number", 0) or 0),
                part_title=str(getattr(chapter, "part_title", "") or ""),
                sub_topic_title=str(getattr(chapter, "sub_topic_title", "") or ""),
                question_to_answer=str(getattr(chapter, "question_to_answer", "") or ""),
                visual_beats=sub_beats,
            ))

        return StoryboardManifest(
            topic=script.topic,
            language=script.language,
            target_duration=script.target_duration,
            style=script.style,
            scenes=scenes,
        )

    @classmethod
    def _sfx_for_visual(cls, visual_type: str, mood: str, is_hook: bool = False) -> str:
        if visual_type == "chapter_card":
            return "typewriter"
        if is_hook or visual_type == "hero_ltx_i2v":
            return "deep_sub_hit"
        if visual_type == "news_card":
            return "paper_rustle"
        if visual_type in ("stat_card", "map_card", "counter_card", "logo_card"):
            return "subtle_pop"
        if visual_type in ("quote_card", "tweet_card"):
            return "camera_click"
        return cls.SFX_POOL.get(mood, "soft_whoosh")

    def _generate_search_queries(self, subject: str, chapter: ScriptChapter, idx: int = 0) -> List[str]:
        """Derive distinct, topic-grounded visual search queries for each scene."""
        stop = {"the", "secrets", "history", "story", "mystery", "and", "for", "with", "from"}
        tokens = [w for w in re.findall(r"[A-Za-z0-9]+", subject) if w.lower() not in stop and len(w) > 2]
        core = " ".join(tokens[:4]) or subject

        entity_match = re.search(r"featuring\s+(.+)$", chapter.visual_intent, re.IGNORECASE)
        entity = entity_match.group(1).strip() if entity_match else ""

        modifiers = [
            "press photograph archive",
            "documentary scene landscape",
            "government official building",
            "crowd public demonstration",
            "editorial news photo",
            "vintage historical diagram",
        ]
        mod = modifiers[idx % len(modifiers)]

        queries = []
        if entity and entity.lower() not in core.lower() and re.match(r"^[A-Za-z0-9\s\-]+$", entity):
            queries.append(f"{entity} {core}")
            queries.append(entity)
        queries.append(f"{core} {mod}")
        queries.append(core)
        return queries
