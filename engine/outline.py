"""
engine/outline.py - Intelligent Narrative Outline Planner (Main Parts + Sub-Topics)
Runs AFTER Stage A (Research) and BEFORE Stage B (Structure Planning & Scriptwriting).
Produces a structured hierarchical narrative roadmap (`main_parts` -> `sub_topics`)
scaled dynamically by target documentary duration, with a single structured LLM call
and a deterministic topic-aware fallback when offline.
"""
import json
import logging
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from engine.llm_client import UnifiedLLMClient
from engine.research import ResearchDossier
from engine.text.devanagari import normalize_devanagari

logger = logging.getLogger("outline.planner")

ALLOWED_OUTLINE_VISUALS: Tuple[str, ...] = (
    "real_photo",
    "news_card",
    "tweet_card",
    "quote_card",
    "counter_card",
    "logo_card",
    "map_card",
    "stat_card",
    "html_motion",
    "ai_image",
    "hero_ltx_i2v",
)


@dataclass
class SubTopicItem:
    sub_title: str
    question_to_answer: str
    suggested_visual_type: str = "real_photo"
    target_sec: float = 12.0


@dataclass
class MainPartOutline:
    part_number: int
    part_title: str
    visual_mood: str = "curious"
    target_sec: float = 30.0
    sub_topics: List[SubTopicItem] = field(default_factory=list)


@dataclass
class StoryOutline:
    topic: str
    language: str
    target_duration: int
    main_parts: List[MainPartOutline] = field(default_factory=list)
    source_mode: str = "deterministic"

    @property
    def part_count(self) -> int:
        return len(self.main_parts)

    @property
    def total_sub_topics(self) -> int:
        return sum(len(p.sub_topics) for p in self.main_parts)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "topic": self.topic,
            "language": self.language,
            "target_duration": self.target_duration,
            "source_mode": self.source_mode,
            "part_count": self.part_count,
            "total_sub_topics": self.total_sub_topics,
            "main_parts": [asdict(p) for p in self.main_parts],
        }

    def save_json(self, filepath: str) -> None:
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(self.to_dict(), f, indent=2, ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "StoryOutline":
        parts: List[MainPartOutline] = []
        for idx, p in enumerate(data.get("main_parts", []) or []):
            subs = [
                SubTopicItem(
                    sub_title=str(s.get("sub_title") or f"Point {j + 1}"),
                    question_to_answer=str(s.get("question_to_answer") or ""),
                    suggested_visual_type=str(s.get("suggested_visual_type") or "real_photo"),
                    target_sec=float(s.get("target_sec") or 12.0),
                )
                for j, s in enumerate(p.get("sub_topics", []) or [])
                if isinstance(s, dict)
            ]
            parts.append(
                MainPartOutline(
                    part_number=int(p.get("part_number") or (idx + 1)),
                    part_title=str(p.get("part_title") or f"Part {idx + 1}"),
                    visual_mood=str(p.get("visual_mood") or "curious"),
                    target_sec=float(p.get("target_sec") or 20.0),
                    sub_topics=subs,
                )
            )
        return cls(
            topic=str(data.get("topic") or ""),
            language=str(data.get("language") or "hi"),
            target_duration=int(data.get("target_duration") or 60),
            main_parts=parts,
            source_mode=str(data.get("source_mode") or "deterministic"),
        )


class StoryOutlinePlanner:
    """Decomposes a ResearchDossier into Main Parts and Sub-Topics before scripting."""

    def __init__(
        self,
        llm_client: Optional[UnifiedLLMClient] = None,
        language: str = "hi",
    ):
        self.llm = llm_client
        self.language = (language or "hi").strip().lower()

    @staticmethod
    def compute_part_range(target_duration: int) -> Tuple[int, int]:
        """Return (min_parts, max_parts) scaled strictly by target documentary duration."""
        dur = max(10, int(target_duration))
        if dur < 45:
            return (1, 1) if dur <= 22 else (1, 2)
        if dur <= 90:
            return (2, 3)
        if dur <= 300:
            return (3, 4)
        return (5, 7)

    @staticmethod
    def compute_default_part_count(target_duration: int) -> int:
        """Choose an exact target Main Part count inside compute_part_range(target_duration)."""
        dur = max(10, int(target_duration))
        lo, hi = StoryOutlinePlanner.compute_part_range(dur)
        if dur < 45:
            return lo if dur <= 22 else hi
        if dur <= 70:
            return 2
        if dur <= 90:
            return 3
        if dur <= 165:
            return 3
        if dur <= 300:
            return 4
        if dur <= 540:
            return 5
        if dur <= 840:
            return 6
        return hi

    def plan_outline(
        self,
        dossier: ResearchDossier,
        target_duration: int,
        style: str = "Auto",
    ) -> StoryOutline:
        """Build a hierarchical Main Parts -> Sub-Topics outline via 1 LLM call or clean fallback."""
        dur = max(10, int(target_duration))
        min_parts, max_parts = self.compute_part_range(dur)
        ideal_parts = self.compute_default_part_count(dur)

        if self.llm and self.llm.is_llm_available():
            outline = self._request_llm_outline(
                dossier=dossier,
                target_duration=dur,
                min_parts=min_parts,
                max_parts=max_parts,
                ideal_parts=ideal_parts,
                style=style,
            )
            if outline:
                return outline

        return self._build_deterministic_outline(
            dossier=dossier,
            target_duration=dur,
            part_count=ideal_parts,
            style=style,
        )

    def _request_llm_outline(
        self,
        dossier: ResearchDossier,
        target_duration: int,
        min_parts: int,
        max_parts: int,
        ideal_parts: int,
        style: str,
    ) -> Optional[StoryOutline]:
        facts = (dossier.key_facts or [dossier.summary])[:14]
        timeline = (dossier.timeline or [])[:8]
        news_items = (dossier.news_items or [])[:6]
        entities = (dossier.entities or [])[:8]

        is_hi = self.language == "hi"
        lang_hint = (
            "Write punchy, natural spoken Hindi/Hinglish titles & sub_titles (with crisp English terms where natural)."
            if is_hi
            else "Write crisp, intriguing English titles & sub_titles."
        )
        prompt = (
            f"Topic: {dossier.topic} ({dossier.english_title or dossier.title})\n"
            f"Language: {self.language} | Style: {style} | Target Duration: {target_duration}s\n"
            f"Summary: {(dossier.summary or '')[:360]}\n"
            f"Key Facts:\n" + "\n".join(f"- {f}" for f in facts) + "\n"
            + (f"Timeline: {json.dumps(timeline, ensure_ascii=False)}\n" if timeline else "")
            + (f"News Headlines: {json.dumps(news_items[:4], ensure_ascii=False)}\n" if news_items else "")
            + (f"Entities: {', '.join(entities)}\n" if entities else "")
            + "\nTASK:\n"
            f"Design a logical documentary narrative roadmap with {min_parts} to {max_parts} Main Parts (aim for {ideal_parts}).\n"
            "Think like an investigative explainer (e.g., What Is It -> How/When It Triggers -> Real Benefits -> Risks & Verdict).\n"
            "Inside each Main Part, include 2 to 4 distinct non-overlapping `sub_topics` (or 1-2 if total duration < 60s), "
            "each with a concrete `question_to_answer` and an appropriate `suggested_visual_type` from: "
            f"{', '.join(ALLOWED_OUTLINE_VISUALS)}.\n"
            f"{lang_hint}\n"
            "Total `target_sec` across all sub_topics should sum to approximately "
            f"{target_duration}s (leave ~2.8s per Main Part when duration >= 45s for silent chapter cards).\n\n"
            'Return strict JSON ONLY: {"main_parts": [{"part_number": 1, "part_title": "...", "visual_mood": "mysterious|curious|intense|focused|inspiring|epic", '
            '"target_sec": 30, "sub_topics": [{"sub_title": "...", "question_to_answer": "...", "suggested_visual_type": "real_photo", "target_sec": 12}]}]}'
        )
        try:
            payload = self.llm.generate_json(
                prompt=prompt,
                system_prompt="You are a Lead Documentary Showrunner designing tight non-repetitive story arcs. Output valid JSON only.",
                temperature=0.4,
                max_tokens=2200,
                task_tier="heavy",
            )
            if not isinstance(payload, dict):
                return None
            raw_parts = payload.get("main_parts") or []
            if not isinstance(raw_parts, list) or not raw_parts:
                return None
            return self._normalize_outline_parts(
                raw_parts=raw_parts,
                topic=dossier.topic,
                target_duration=target_duration,
                min_parts=min_parts,
                max_parts=max_parts,
                source_mode="llm",
            )
        except Exception as e:
            logger.debug(f"LLM StoryOutlinePlanner fallback triggered cleanly: {e}")
            return None

    def _normalize_outline_parts(
        self,
        raw_parts: List[Dict[str, Any]],
        topic: str,
        target_duration: int,
        min_parts: int,
        max_parts: int,
        source_mode: str,
    ) -> Optional[StoryOutline]:
        parsed_parts: List[MainPartOutline] = []
        trimmed = raw_parts[:max_parts]
        for idx, rp in enumerate(trimmed):
            if not isinstance(rp, dict):
                continue
            p_title = normalize_devanagari(str(rp.get("part_title") or f"Part {idx + 1}")).strip()
            p_mood = str(rp.get("visual_mood") or "curious").strip().lower()
            if p_mood not in ("mysterious", "curious", "intense", "focused", "inspiring", "epic"):
                p_mood = "curious"
            raw_subs = rp.get("sub_topics") or []
            subs: List[SubTopicItem] = []
            for s_idx, rs in enumerate(raw_subs):
                if not isinstance(rs, dict):
                    continue
                vtype = str(rs.get("suggested_visual_type") or "real_photo").strip().lower()
                if vtype not in ALLOWED_OUTLINE_VISUALS:
                    vtype = "real_photo"
                subs.append(
                    SubTopicItem(
                        sub_title=normalize_devanagari(str(rs.get("sub_title") or f"Point {s_idx + 1}")).strip()[:64],
                        question_to_answer=normalize_devanagari(str(rs.get("question_to_answer") or p_title)).strip()[:180],
                        suggested_visual_type=vtype,
                        target_sec=max(4.0, float(rs.get("target_sec") or 12.0)),
                    )
                )
            if not subs:
                subs.append(
                    SubTopicItem(
                        sub_title=p_title[:56],
                        question_to_answer=f"Explain the verified facts behind {p_title}.",
                        suggested_visual_type="real_photo",
                        target_sec=max(6.0, float(rp.get("target_sec") or (target_duration / max(1, len(trimmed))))),
                    )
                )
            part_sec = round(sum(s.target_sec for s in subs), 2)
            parsed_parts.append(
                MainPartOutline(
                    part_number=idx + 1,
                    part_title=p_title[:72],
                    visual_mood=p_mood,
                    target_sec=part_sec,
                    sub_topics=subs,
                )
            )

        if len(parsed_parts) < min_parts:
            return None

        # Rescale sub-topic durations smoothly to align with target_duration
        self._rescale_durations(parsed_parts, target_duration)
        return StoryOutline(
            topic=topic,
            language=self.language,
            target_duration=target_duration,
            main_parts=parsed_parts,
            source_mode=source_mode,
        )

    def _build_deterministic_outline(
        self,
        dossier: ResearchDossier,
        target_duration: int,
        part_count: int,
        style: str = "Auto",
    ) -> StoryOutline:
        """Offline deterministic outline generating logical narrative Main Parts + Sub-Topics."""
        subj = normalize_devanagari(dossier.title or dossier.english_title or dossier.topic or "Documentary").strip()
        is_hi = self.language == "hi"
        facts = list(dossier.key_facts or [dossier.summary or subj])
        quotes = list(getattr(dossier, "verified_quotes", None) or [])
        news = list(getattr(dossier, "news_items", None) or [])
        entities = list(getattr(dossier, "entities", None) or [subj])

        if is_hi:
            arc_templates = [
                ("असली मुद्दा क्या है?", "mysterious", [
                    ("बुनियादी सच", f"{subj} की असली शुरुआत और मुख्य परिभाषा क्या है?", "hero_ltx_i2v"),
                    ("चौंकाने वाला आँकड़ा", f"{subj} से जुड़ा सबसे बड़ा डेटा या दाँव क्या है?", "counter_card" if len(facts) > 1 else "html_motion"),
                ]),
                ("कब और कैसे लागू होता है?", "curious", [
                    ("असली प्रक्रिया", f"{subj} असल ज़मीन पर कब लागू होता है और कब नहीं?", "html_motion"),
                    ("संवैधानिक व आधिकारिक पक्ष", f"सरकारी नियमों और रिपोर्ट्स में {entities[0]} की भूमिका क्या है?", "news_card" if news else "real_photo"),
                ]),
                ("इसके बड़े फायदे और दावे", "inspiring", [
                    ("सकारात्मक पक्ष", f"{subj} के मुख्य फायदे और समर्थकों के तर्क क्या हैं?", "quote_card" if quotes else "real_photo"),
                    ("डेटा की तुलना", f"पुराने और नए मॉडल के बीच मुख्य फर्क क्या है?", "html_motion"),
                ]),
                ("नुकसान, विवाद और निष्कर्ष", "intense", [
                    ("मुख्य चिंताएँ", f"{subj} से जुड़े संभावित नुकसान, भेदभाव या खतरे क्या हैं?", "tweet_card" if quotes else "news_card" if news else "real_photo"),
                    ("राजनीतिक और सामाजिक असर", f"आम नागरिकों और राज्यों पर इसका सीधा असर क्या पड़ता है?", "map_card"),
                ]),
                ("पर्दे के पीछे की टाइमलाइन", "focused", [
                    ("ऐतिहासिक मोड़", f"पिछले वर्षों में {subj} का स्वरूप कैसे बदला?", "html_motion"),
                    ("मुख्य संस्थान", f"{entities[min(1, len(entities) - 1)]} ने इस मोड़ पर क्या फैसला लिया?", "logo_card"),
                ]),
                ("दुनिया भर के उदाहरण", "curious", [
                    ("अंतरराष्ट्रीय तुलना", f"दूसरे देशों या राज्यों में ऐसे कदमों का नतीजा क्या रहा?", "real_photo"),
                    ("डेटा सत्यापन", f"विशेषज्ञों की रिपोर्ट इस तुलना पर क्या कहती है?", "stat_card"),
                ]),
                ("असली निष्कर्ष और आगे की राह", "epic", [
                    ("संतुलित समाधान", f"{subj} में पारदर्शिता और भरोसे के लिए क्या रास्ता बचता है?", "html_motion"),
                    ("अंतिम फैसला", f"आने वाले समय में दर्शकों और नागरिकों के लिए क्या मायने हैं?", "real_photo"),
                ]),
            ]
        else:
            arc_templates = [
                ("What Is Actually Happening?", "mysterious", [
                    ("Core Context", f"What is {subj} and why does it matter right now?", "hero_ltx_i2v"),
                    ("Key Number in Focus", f"What critical metric or stake defines {subj}?", "counter_card" if len(facts) > 1 else "html_motion"),
                ]),
                ("How & When It Triggers", "curious", [
                    ("Step-by-Step Mechanism", f"How and when does {subj} apply in practice?", "html_motion"),
                    ("Verified Record", f"What do official reports and press filings show about {entities[0]}?", "news_card" if news else "real_photo"),
                ]),
                ("Stated Benefits & Case For It", "inspiring", [
                    ("Core Advantages", f"What are the primary benefits and arguments supporting {subj}?", "quote_card" if quotes else "real_photo"),
                    ("Before vs After", f"How does the proposed system differ from the status quo?", "html_motion"),
                ]),
                ("Risks, Criticism & Conclusion", "intense", [
                    ("Critical Objections", f"What risks, unintended flaws, or public pushback exist around {subj}?", "tweet_card" if quotes else "news_card" if news else "real_photo"),
                    ("Regional & Systemic Impact", f"Who wins and who loses if {subj} takes effect?", "map_card"),
                ]),
                ("Historical Turning Points", "focused", [
                    ("Key Milestones", f"How did past decisions shape the current debate on {subj}?", "html_motion"),
                    ("Institutional Role", f"How did {entities[min(1, len(entities) - 1)]} intervene?", "logo_card"),
                ]),
                ("Comparative Evidence", "curious", [
                    ("Global Benchmarks", f"What do comparative records reveal about similar policies?", "real_photo"),
                    ("Hard Data Check", f"Which verified statistics settle the biggest misconception?", "stat_card"),
                ]),
                ("Final Verdict & What Comes Next", "epic", [
                    ("Balanced Path Forward", f"What safeguards could resolve the core tension in {subj}?", "html_motion"),
                    ("Takeaway", f"What should viewers watch out for next?", "real_photo"),
                ]),
            ]

        # Select narrative parts smoothly up to part_count (ensuring final part concludes cleanly)
        selected_specs = arc_templates[:part_count]
        if part_count >= 3 and len(selected_specs) < part_count:
            selected_specs = arc_templates[:part_count]

        # Compute content budget per beat & sub-topic count based on target_duration
        approx_beats = 2 if target_duration <= 20 else (3 if target_duration <= 35 else max(4, round(target_duration / 14)))
        subs_per_part = max(1, min(4, round(approx_beats / max(1, len(selected_specs)))))
        if target_duration <= 45:
            subs_per_part = max(1, min(2, approx_beats // max(1, len(selected_specs))))

        main_parts: List[MainPartOutline] = []
        fact_cursor = 0
        for p_idx, (p_title, p_mood, sub_defs) in enumerate(selected_specs):
            subs: List[SubTopicItem] = []
            for s_idx in range(subs_per_part):
                s_title, s_q, s_vis = sub_defs[s_idx % len(sub_defs)]
                if s_idx >= len(sub_defs):
                    s_title = f"{s_title} ({s_idx + 1})"
                fact_hint = normalize_devanagari(str(facts[fact_cursor % len(facts)])).strip()[:110]
                fact_cursor += 1
                q_full = s_q if not fact_hint else f"{s_q} (Fact: {fact_hint})"
                subs.append(
                    SubTopicItem(
                        sub_title=s_title,
                        question_to_answer=q_full[:200],
                        suggested_visual_type=s_vis,
                        target_sec=max(4.0, target_duration / max(1, len(selected_specs) * subs_per_part)),
                    )
                )
            main_parts.append(
                MainPartOutline(
                    part_number=p_idx + 1,
                    part_title=p_title,
                    visual_mood=p_mood,
                    target_sec=round(sum(s.target_sec for s in subs), 2),
                    sub_topics=subs,
                )
            )

        self._rescale_durations(main_parts, target_duration)
        return StoryOutline(
            topic=dossier.topic,
            language=self.language,
            target_duration=target_duration,
            main_parts=main_parts,
            source_mode="deterministic",
        )

    @staticmethod
    def _rescale_durations(parts: List[MainPartOutline], target_duration: int) -> None:
        if not parts:
            return
        chapter_card_budget = (2.8 * len(parts)) if target_duration >= 45 else 0.0
        content_target = max(6.0, float(target_duration) - chapter_card_budget)
        raw_sum = sum(s.target_sec for p in parts for s in p.sub_topics) or content_target
        ratio = content_target / raw_sum
        for p in parts:
            for s in p.sub_topics:
                s.target_sec = round(max(3.5, s.target_sec * ratio), 2)
            p.target_sec = round(sum(s.target_sec for s in p.sub_topics), 2)
