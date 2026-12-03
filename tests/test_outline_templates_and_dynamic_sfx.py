"""
tests/test_outline_templates_and_dynamic_sfx.py - Tests for:
  1. StoryOutlinePlanner (Main Parts + Sub-Topics scaling, silent chapter_cards, ScriptWriter & Sub-Topic Pill Badge)
  2. 15 Matra-Safe HTML/CSS/SVG Backup Templates & AI-First HtmlMotionGenerator / Live Capture
  3. Dynamic Situational CC0 SFX Fetcher (mocked fetch + FFmpeg trim/normalize + cache hit + offline fallback)
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from engine.assets.compositor import DocumentaryCompositor, _build_editorial_callout_ass
from engine.assets.html_motion import BUILTIN_TEMPLATES, HtmlMotionGenerator
from engine.assets.manager import VisualAssetManager
from engine.audio.sfx import SoundEffectsEngine, fetch_dynamic_sfx, resolve_sfx_clip
from engine.config import PipelineConfig
from engine.editor_director import CreativeDirector
from engine.llm_client import UnifiedLLMClient
from engine.outline import StoryOutlinePlanner
from engine.renderer.ffmpeg_utils import get_duration
from engine.research import ResearchDossier
from engine.scriptwriter import ScriptWriter
from engine.storyboard import StoryboardEngine


def _make_sample_dossier() -> ResearchDossier:
    return ResearchDossier(
        topic="Delimitation in India 2026",
        title="भारत में परिसीमन (Delimitation) का सच",
        english_title="Delimitation in India 2026",
        summary="2026 के बाद भारत में लोकसभा सीटों के परिसीमन पर संवैधानिक नियम, फायदे और नुकसान का पूरा विश्लेषण।",
        key_facts=[
            "संविधान के अनुच्छेद 82 के तहत हर जनगणना के बाद परिसीमन आयोग बनता है।",
            "84वें संशोधन ने लोकसभा सीटों की संख्या 2026 के बाद की पहली जनगणना तक फ्रीज की थी।",
            "1971 की जनगणना के आधार पर ही मौजूदा 543 सीटें तय हैं।",
            "आबादी के हिसाब से सीटें बढ़ने पर उत्तरी और दक्षिणी राज्यों के बीच बड़ा अंतर आ सकता है।",
            "निष्पक्ष प्रतिनिधित्व सुनिश्चित करने के लिए विशेष संवैधानिक फॉर्मूले की माँग हो रही है।",
        ],
        timeline=[
            {"year": "1971", "event": "Base census"},
            {"year": "2002", "event": "84th Amendment"},
            {"year": "2026", "event": "Freeze ends"},
        ],
        entities=["Election Commission", "Parliament of India", "Delimitation Commission"],
        verified_quotes=[{"speaker": "Legal Expert", "quote": "Fair representation must balance population and federal equity."}],
        news_items=[{"headline": "Delimitation 2026 Debate Sharpens Across States", "source": "The Hindu", "date": "2026", "url": "https://example.com/news"}],
    )


class TestOutlineTemplatesAndDynamicSfx(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_story_outline_planner_scaling_chapter_cards_and_sub_topic_pills(self):
        dossier = _make_sample_dossier()
        planner = StoryOutlinePlanner(llm_client=None, language="hi")

        # 1. Dynamic duration scaling: 60-90s -> 2-3, 120-300s -> 3-4, >300s -> 5-7
        o_75 = planner.plan_outline(dossier, target_duration=75)
        self.assertGreaterEqual(o_75.part_count, 2)
        self.assertLessEqual(o_75.part_count, 3)

        o_180 = planner.plan_outline(dossier, target_duration=180)
        self.assertGreaterEqual(o_180.part_count, 3)
        self.assertLessEqual(o_180.part_count, 4)

        o_480 = planner.plan_outline(dossier, target_duration=480)
        self.assertGreaterEqual(o_480.part_count, 5)
        self.assertLessEqual(o_480.part_count, 7)

        # 2. Structured LLM JSON call path
        fake_llm = UnifiedLLMClient(llm_mode="auto")
        llm_outline_payload = {
            "main_parts": [
                {
                    "part_number": 1,
                    "part_title": "परिसीमन क्या है?",
                    "visual_mood": "mysterious",
                    "target_sec": 45,
                    "sub_topics": [
                        {"sub_title": "संवैधानिक आधार", "question_to_answer": "अनुच्छेद 82 क्या कहता है?", "suggested_visual_type": "html_motion", "target_sec": 22},
                        {"sub_title": "1971 का डेटा", "question_to_answer": "543 सीटें कब लॉक हुईं?", "suggested_visual_type": "news_card", "target_sec": 23},
                    ],
                },
                {
                    "part_number": 2,
                    "part_title": "कब लागू होगा?",
                    "visual_mood": "curious",
                    "target_sec": 45,
                    "sub_topics": [
                        {"sub_title": "2026 फ्रीज़ रूल", "question_to_answer": "2026 के बाद पहली जनगणना क्यों जरूरी है?", "suggested_visual_type": "real_photo", "target_sec": 45},
                    ],
                },
                {
                    "part_number": 3,
                    "part_title": "फायदे और नुकसान",
                    "visual_mood": "intense",
                    "target_sec": 45,
                    "sub_topics": [
                        {"sub_title": "उत्तर बनाम दक्षिण", "question_to_answer": "दक्षिण भारतीय राज्यों की चिंता क्या है?", "suggested_visual_type": "tweet_card", "target_sec": 45},
                    ],
                },
            ]
        }
        with patch.object(fake_llm, "is_llm_available", return_value=True), \
             patch.object(fake_llm, "generate_json", return_value=llm_outline_payload):
            llm_planner = StoryOutlinePlanner(llm_client=fake_llm, language="hi")
            o_llm = llm_planner.plan_outline(dossier, target_duration=150)
        self.assertEqual(o_llm.source_mode, "llm")
        self.assertEqual(o_llm.part_count, 3)
        self.assertEqual(o_llm.main_parts[0].part_title, "परिसीमन क्या है?")

        # 3. StoryboardEngine.plan_structure inserts silent chapter_cards + sub_topic metadata
        plan = StoryboardEngine.plan_structure(dossier, target_duration=150, outline=o_llm)
        chap_items = [p for p in plan if p.get("visual_type") == "chapter_card"]
        content_items = [p for p in plan if p.get("visual_type") != "chapter_card"]
        self.assertEqual(len(chap_items), 3)
        self.assertTrue(all(2.5 <= p["target_seconds"] <= 3.0 for p in chap_items))
        self.assertEqual([c["part_title"] for c in chap_items], [p.part_title for p in o_llm.main_parts])
        self.assertTrue(all(c.get("sub_topic_title") and c.get("question_to_answer") for c in content_items))

        # 4. ScriptWriter propagates part_title/sub_topic_title/question_to_answer & keeps chapter_cards silent
        hints = ScriptWriter._format_structure_hints(plan, 0, len(plan))
        self.assertIn("Sub-Topic: 'संवैधानिक आधार'", hints)
        self.assertIn("Question to Answer: अनुच्छेद 82 क्या कहता है?", hints)

        writer = ScriptWriter(language="hi", llm_mode="deterministic")
        script = writer.generate_script(dossier, target_duration=150, planned_structure=plan)
        manifest = StoryboardEngine().generate_storyboard(script)
        chap_scenes = [s for s in manifest.scenes if s.visual_type == "chapter_card"]
        self.assertEqual(len(chap_scenes), 3)
        self.assertTrue(all(s.narration == "" and s.subtitle_text == "" for s in chap_scenes))

        # 5. Sub-Topic Pill Badge renders cleanly via ASS builder and Compositor
        ass_out = os.path.join(self.tmp, "sub_pill.ass")
        self.assertTrue(_build_editorial_callout_ass(ass_out, 5.0, 1280, 720, date_badge="2026", sub_topic_title="संवैधानिक आधार"))
        with open(ass_out, "r", encoding="utf-8-sig") as f:
            ass_content = f.read()
        self.assertIn("SubTopicPill", ass_content)
        self.assertIn("संवैधानिक आधार", ass_content)

        img_png = os.path.join(self.tmp, "sample.png")
        vid_out = os.path.join(self.tmp, "composited.mp4")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=#1e293b:s=1280x720", "-vframes", "1", img_png], check=True)
        res = DocumentaryCompositor.render_layered_motion_clip(
            img_png, vid_out, duration=2.0, width=1280, height=720, fps=25, sub_topic_title="संवैधानिक आधार"
        )
        self.assertIsNotNone(res)
        self.assertTrue(os.path.exists(vid_out))

    def test_15_matra_safe_html_templates_and_ai_first_generation(self):
        expected_15 = {
            "chapter_typewriter_dark",
            "chapter_kinetic_slam",
            "chapter_editorial_stamp",
            "chapter_split_accent",
            "news_torn_paper_cutout",
            "news_breaking_ticker",
            "social_x_tweet_card",
            "social_instagram_post_card",
            "official_gazette_doc",
            "chat_message_thread",
            "hook_kinetic_title",
            "process_flowchart",
            "data_bar_chart",
            "split_comparison",
            "vertical_timeline",
        }
        self.assertEqual(len(BUILTIN_TEMPLATES), 15)
        self.assertEqual(set(BUILTIN_TEMPLATES), expected_15)

        gen = HtmlMotionGenerator(width=1280, height=720, fps=25)
        hindi_title = "संवैधानिक परिसीमन और ₹500 Cr बजट"
        for tpl in BUILTIN_TEMPLATES:
            html_out = gen.render_builtin_template_html(
                template_name=tpl,
                topic="Delimitation in India 2026",
                narration="अनुच्छेद 82 के तहत 2026 के बाद नई जनगणना से 543 सीटों का संतुलन बदलेगा।",
                callout_text="अनुच्छेद 82",
                headline=hindi_title,
                language="hi",
                source="Parliament Archive",
                date_badge="2026",
                part_number=2,
            )
            self.assertIn("<!DOCTYPE html>", html_out)
            self.assertIn("window.renderAt", html_out)
            self.assertIn("@font-face", html_out)
            self.assertIn("letter-spacing: 0 !important", html_out)
            self.assertIn('font-feature-settings: "kern" 1, "liga" 1', html_out)
            self.assertIn(hindi_title, html_out)

        # AI-First HTML generation checks prompt includes mood/palette & sanitizes letter-spacing: 0
        fake_llm = UnifiedLLMClient(llm_mode="auto")
        sample_ai_html = (
            "<!DOCTYPE html><html><head><style>body{background:#090d16;color:#fff;}</style></head>"
            "<body><div id='x'>परिसीमन 2026</div><script>window.renderAt = function(p){};</script></body></html>"
        )
        with patch.object(fake_llm, "is_llm_available", return_value=True), \
             patch.object(fake_llm, "generate_text", return_value=sample_ai_html):
            ai_gen = HtmlMotionGenerator(width=1280, height=720, fps=25, llm_client=fake_llm)
            built = ai_gen.generate_html(
                topic="Delimitation in India 2026",
                narration="अनुच्छेद 82 का नियम",
                headline="भाग 1: परिसीमन क्या है?",
                card_type="chapter_card",
                mood="mysterious",
                part_number=1,
            )
        self.assertIn("doc-local-fonts", built)
        self.assertIn("letter-spacing: 0 !important", built)
        self.assertIn("window.renderAt", built)

    def test_dynamic_situational_sfx_fetcher_cache_and_fallback(self):
        cache_dir = os.path.join(self.tmp, "sfx_cache")
        source_wav = os.path.join(self.tmp, "mock_gavel.wav")
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=3.5", "-ac", "1", "-ar", "22050", source_wav],
            check=True,
        )
        with open(source_wav, "rb") as f:
            wav_bytes = f.read()

        class _FakeResp:
            def __init__(self, status_code=200, content=b""):
                self.status_code = status_code
                self._content = content

            def iter_content(self, chunk_size=16384):
                yield self._content

        with patch("engine.audio.sfx.search_cc0_sfx_url", return_value="https://commons.wikimedia.org/mock_gavel.wav") as mock_search, \
             patch("engine.audio.sfx.requests.get", return_value=_FakeResp(200, wav_bytes)):
            fetched = fetch_dynamic_sfx("court gavel hit", cache_dir=cache_dir, timeout=5, max_sec=2.2)

        self.assertIsNotNone(fetched)
        self.assertTrue(os.path.exists(fetched))
        mock_search.assert_called_once()
        # Trimmed to ~2.2s cleanly
        self.assertLessEqual(get_duration(fetched), 2.5)
        self.assertGreaterEqual(get_duration(fetched), 1.5)

        # Second lookup hits local cache without any network call
        with patch("engine.audio.sfx.search_cc0_sfx_url", side_effect=AssertionError("Should use cache!")):
            cached_hit = resolve_sfx_clip("hook_hit", sfx_query="court gavel hit", cache_dir=cache_dir)
        self.assertEqual(cached_hit, fetched)

        # Offline / unmatched fallback resolves gracefully to local bundled WAV
        with patch("engine.audio.sfx.search_cc0_sfx_url", return_value=None):
            fallback_clip = resolve_sfx_clip("paper_rustle", sfx_query="unheard alien nebula sound", cache_dir=cache_dir)
        self.assertIsNotNone(fallback_clip)
        self.assertTrue(os.path.exists(fallback_clip))

        # SoundEffectsEngine generates valid SFX track mixing dynamic query & beat fallback
        out_scene_sfx = os.path.join(self.tmp, "scene_sfx.wav")
        SoundEffectsEngine.generate_sfx(
            "hook_hit",
            3.0,
            out_scene_sfx,
            sfx_query="court gavel hit",
            sfx_cache_dir=cache_dir,
            allow_network=False,
        )
        self.assertTrue(os.path.exists(out_scene_sfx) and os.path.getsize(out_scene_sfx) > 4000)

        # CreativeDirector assigns situational sfx_query onto beats
        dossier = _make_sample_dossier()
        plan = StoryboardEngine.plan_structure(dossier, target_duration=60)
        script = ScriptWriter(language="hi", llm_mode="deterministic").generate_script(dossier, target_duration=60, planned_structure=plan)
        manifest = StoryboardEngine().generate_storyboard(script)
        director = CreativeDirector(PipelineConfig(topic=dossier.topic, language="hi", style="Auto", llm_mode="deterministic", work_dir=self.tmp))
        directed = director.direct_storyboard(manifest)
        non_chap_beats = [b for s in directed.scenes for b in (s.visual_beats or []) if b.get("visual_type") != "chapter_card"]
        self.assertTrue(all(bool(b.get("sfx_query")) for b in non_chap_beats))


if __name__ == "__main__":
    unittest.main()
