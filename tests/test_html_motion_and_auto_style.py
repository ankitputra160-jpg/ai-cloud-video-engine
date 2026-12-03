"""
tests/test_html_motion_and_auto_style.py - Verification for:
  1. Auto (Hybrid) Style Mode & per-beat scene_style mixing (documentary, 2d_animation, vox_explainer, html_motion)
  2. Dynamic Python + HTML/CSS/SVG-to-Video Generator (window.renderAt, @font-face bilingual fonts,
     16:9 & 9:16 viewports, HTML sanitization, Playwright fallback)
"""
import os
import tempfile
import unittest
from unittest.mock import patch

from engine.assets.html_motion import BUILTIN_TEMPLATES, HtmlMotionGenerator
from engine.assets.manager import VisualAssetManager
from engine.config import PipelineConfig, SUPPORTED_STYLES, infer_primary_style_for_topic
from engine.editor_director import CreativeDirector
from engine.llm_client import UnifiedLLMClient
from engine.storyboard import SceneDefinition, StoryboardManifest


class TestHtmlMotionAndAutoStyle(unittest.TestCase):
    def test_auto_style_config_acceptance_and_topic_inference(self):
        self.assertIn("Auto", SUPPORTED_STYLES)

        cfg = PipelineConfig(topic="Delimitation Bill क्या है इसके फायदे और नुकसान", style="Auto")
        self.assertEqual(cfg.style, "Auto")
        self.assertTrue(cfg.is_auto_style)
        self.assertFalse(cfg.is_2d_style)
        self.assertIn(cfg.resolved_primary_style, ("Historical", "Vox Explainer", "Documentary"))

        cfg_lower = PipelineConfig(topic="ISRO Space Rocket Quantum Mission", style="auto", resolution="shorts")
        self.assertEqual(cfg_lower.style, "Auto")
        self.assertEqual(infer_primary_style_for_topic(cfg_lower.topic, "1080p"), "Scientific")
        self.assertEqual((cfg_lower.profile.width, cfg_lower.profile.height), (1080, 1920))

    def test_creative_director_auto_mode_mixes_scene_styles(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = PipelineConfig(
                topic="Delimitation Bill 2026 Explained",
                style="Auto",
                resolution="1080p",
                subtitle_style="auto",
                llm_mode="deterministic",
                work_dir=tmp,
            )
            scenes = [
                SceneDefinition(
                    scene_id=f"scene_{i+1:02d}",
                    chapter_index=i + 1,
                    title=f"Beat {i+1}",
                    narration=(
                        "संसद सीटों का यह बदलाव 1971 की जनगणना और ₹500 करोड़ बजट प्रक्रिया को समझें।"
                        if i % 3 == 0
                        else "कैसे काम करता है यह पूरा सिस्टम और इसके फायदे व नुकसान।"
                    ),
                    visual_description="Editorial documentary visual",
                    footage_queries=["parliament india"],
                    ai_prompt="documentary courtroom",
                    duration=6.0,
                    transition="cut",
                    bgm_mood="curious",
                    sfx_tag="soft_whoosh",
                    subtitle_text=f"दृश्य {i+1}",
                    visual_type="news_card" if i == 2 else "real_photo",
                    news_headline="SC Review" if i == 2 else "",
                    visual_beats=[
                        {
                            "beat_id": f"scene_{i+1:02d}_b1",
                            "visual_type": "news_card" if i == 2 else "real_photo",
                            "duration": 6.0,
                            "query": "parliament india",
                            "headline": f"Point {i+1}",
                        }
                    ],
                )
                for i in range(10)
            ]
            manifest = StoryboardManifest(topic=cfg.topic, language="hi", target_duration=60, style="Auto", scenes=scenes)
            director = CreativeDirector(cfg)
            directed = director.direct_storyboard(manifest)

            all_beats = [b for s in directed.scenes for b in s.visual_beats]
            assigned_styles = {b.get("scene_style") for b in all_beats}

            self.assertIn("html_motion", assigned_styles)
            self.assertIn("2d_animation", assigned_styles)
            self.assertIn("documentary", assigned_styles)

            html_ratio = sum(1 for b in all_eligible_beats(directed) if b.get("scene_style") == "html_motion") / len(all_beats)
            self.assertGreaterEqual(html_ratio, 0.20)
            self.assertLessEqual(html_ratio, 0.35)
            self.assertIn("inferred_primary_style", directed.edl_summary)

    def test_html_motion_bilingual_templates_sanitization_and_fallback(self):
        # 1. Both 16:9 and 9:16 generate valid bilingual HTML with window.renderAt & local @font-face
        for (w, h) in ((1920, 1080), (1080, 1920)):
            gen = HtmlMotionGenerator(width=w, height=h, fps=25)
            for tpl in BUILTIN_TEMPLATES:
                html_doc = gen.generate_html(
                    topic="Delimitation Bill 2026",
                    narration="₹500 Cr बजट और Article 82 के 3 चरण: पहले vs अब।",
                    callout_text="₹500 Cr बजट",
                    headline="भाग 1: Article 82 Comparison",
                    language="hi",
                    duration=6.0,
                    template_hint=tpl,
                )
                self.assertIn("window.renderAt", html_doc)
                self.assertIn("@font-face", html_doc)
                self.assertIn("Baloo2-Bold.ttf", html_doc)
                self.assertIn("Khand-Bold.ttf", html_doc)
                self.assertIn("NotoSansDevanagari-Bold.ttf", html_doc)
                self.assertIn(f"width: {w}px; height: {h}px", html_doc)
                self.assertIn("₹500 Cr", html_doc)

        # 2. Validate & sanitize bad LLM HTML (external CDN script rejected, missing renderAt rejected)
        gen = HtmlMotionGenerator(width=1920, height=1080, fps=25)
        self.assertIsNone(gen.validate_and_sanitize_html("<html><body><script src='https://cdn.evil/x.js'></script><script>window.renderAt=p=>{}</script></body></html>"))
        self.assertIsNone(gen.validate_and_sanitize_html("<html><body><div>No frame stepper</div></body></html>"))

        mock_llm = UnifiedLLMClient(llm_mode="groq", groq_api_key="dummy-key")
        with patch.object(mock_llm, "is_llm_available", return_value=True), \
             patch.object(mock_llm, "generate_text", return_value="<html><body>Broken no renderAt</body></html>"):
            gen_llm = HtmlMotionGenerator(width=1920, height=1080, fps=25, llm_client=mock_llm)
            fallback_html = gen_llm.generate_html(
                topic="Delimitation Bill",
                narration="प्रक्रिया और चरण",
                callout_text="Article 82",
                language="hi",
            )
            # Cleanly fell back to built-in template with renderAt & @font-face!
            self.assertIn("window.renderAt", fallback_html)
            self.assertIn("Baloo2-Bold.ttf", fallback_html)

        # 3. Playwright unavailable fallback produces valid MP4 via fallback provider without crashing
        with tempfile.TemporaryDirectory() as tmp:
            cfg = PipelineConfig(topic="Article 82", language="hi", style="Auto", llm_mode="deterministic", work_dir=tmp)
            mgr = VisualAssetManager(cfg)
            out_mp4 = os.path.join(tmp, "html_motion_fb.mp4")
            with patch.object(HtmlMotionGenerator, "_has_playwright", return_value=False):
                res = mgr.html_motion_gen.render_motion_clip(
                    out_mp4,
                    topic=cfg.topic,
                    narration="अनुच्छेद 82 और 2026 का पूरा विश्लेषण",
                    callout_text="Article 82",
                    headline="Article 82 Analysis",
                    language="hi",
                    duration=2.5,
                    card_gen=mgr.card_gen,
                    motion_gen=mgr.motion_gen,
                )
            self.assertIsNotNone(res)
            self.assertTrue(os.path.exists(res) and os.path.getsize(res) > 4000)


def all_eligible_beats(manifest: StoryboardManifest):
    return [b for s in manifest.scenes for b in (s.visual_beats or []) if b.get("visual_type") != "chapter_card"]


if __name__ == "__main__":
    unittest.main()
