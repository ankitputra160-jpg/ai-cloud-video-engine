"""
tests/test_zero_touch_v6.py - Tests for Phases 1-6:
  - 3-Tier Multi-API Key Rotation & Explicit GitHub Models (gpt-4o/DeepSeek-R1/Llama-3.3 & gpt-4o-mini/Mistral)
  - AI Creative Director EDL, Anti-Repetition & 9:16 Shorts Profile
  - Smart Devanagari Subtitle Verification & 5 Dynamic Subtitle Styles
  - Hybrid VoiceStudio + edge-tts Instant Fallback
  - Zero-Touch Telegram Bot Security Lock, Commands, Offset Ack & Pipeline Auto-Cleanup
"""
import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from engine.assets.compositor import DocumentaryCompositor
from engine.config import PipelineConfig, PROFILES, VOICE_CONFIGS
from engine.editor_director import CreativeDirector, DYNAMIC_SUBTITLE_STYLES
from engine.llm_client import (
    GITHUB_MODELS_FAST,
    GITHUB_MODELS_HEAVY,
    UnifiedLLMClient,
    parse_api_keys,
)
from engine.pipeline import DocumentaryPipeline
from engine.storyboard import SceneDefinition, StoryboardManifest
from engine.voice.subtitles import SubtitleGenerator
from engine.voice.tts import VoiceEngine
from scripts.telegram_bot import get_authorized_chat_ids, handle_command, poll_once


class _FakeHTTPResp:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestZeroTouchV6(unittest.TestCase):
    def test_multi_key_rotation_and_github_models_failover(self):
        self.assertEqual(GITHUB_MODELS_HEAVY, ("gpt-4o", "DeepSeek-R1", "Meta-Llama-3.3-70B-Instruct"))
        self.assertEqual(GITHUB_MODELS_FAST, ("gpt-4o-mini", "Mistral-Large-2411"))
        self.assertEqual(parse_api_keys("k1, k2\nk1;k3"), ["k1", "k2", "k3"])

        calls = []

        def fake_urlopen(req, timeout=50):
            url = req.full_url
            auth = req.get_header("Authorization") or ""
            body = json.loads(req.data.decode("utf-8"))
            calls.append((url, auth, body["model"]))

            # Force OpenAI keys and ApiNex key to hit 429 Rate Limit -> auto-failover to GitHub Models!
            if "api.openai.com" in url or "apinex.bond" in url:
                raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, io.BytesIO(b""))
            if "models.inference.ai.azure.com" in url and body["model"] == "gpt-4o":
                raise urllib.error.HTTPError(url, 429, "Rate limit", {}, io.BytesIO(b""))
            return _FakeHTTPResp({
                "choices": [{"message": {"content": '<think>reasoning trace</think>{"ok": true, "provider": "github"}'}}]
            })

        client = UnifiedLLMClient(
            llm_mode="auto",
            openai_api_keys="dummy-oa-1,dummy-oa-2",
            apinex_api_keys="dummy-apx-1",
            github_token="dummy-gh-token",
        )
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            parsed = client.generate_json("Return JSON", task_tier="heavy")

        self.assertEqual(parsed, {"ok": True, "provider": "github"})
        used_urls = [u for u, _, _ in calls]
        used_models = [m for _, _, m in calls]
        self.assertTrue(any("api.openai.com" in u for u in used_urls))
        self.assertTrue(any("apinex.bond" in u for u in used_urls))
        self.assertTrue(any("models.inference.ai.azure.com" in u for u in used_urls))
        # Verify DeepSeek-R1 was tried right after gpt-4o failed on GitHub Models heavy tier
        self.assertIn("DeepSeek-R1", used_models)

    def test_creative_director_edl_anti_repetition_and_shorts(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = PipelineConfig(
                topic="UPI Cyber Scam Exposed",
                resolution="9:16",
                subtitle_style="auto",
                llm_mode="deterministic",
                work_dir=tmp,
                output_path=os.path.join(tmp, "short.mp4"),
            )
            self.assertEqual(cfg.resolution, "shorts")
            self.assertEqual((cfg.profile.width, cfg.profile.height), (1080, 1920))

            scenes = [
                SceneDefinition(
                    scene_id=f"sc_{i}",
                    chapter_index=i,
                    title=f"Beat {i}",
                    narration="इस घोटाले में ₹500 करोड़ से ज्यादा की ठगी हुई थी।" if i == 2 else f"Scene narration number {i}.",
                    visual_description="News studio",
                    footage_queries=["cyber crime india"],
                    ai_prompt="cinematic scene",
                    duration=4.5,
                    transition="fade",
                    bgm_mood="suspense" if i == 3 else "tense",
                    sfx_tag="",
                    subtitle_text="इस घोटाले में ₹500 करोड़ की ठगी।",
                    camera="zoom_in",
                )
                for i in range(6)
            ]
            manifest = StoryboardManifest(
                topic=cfg.topic,
                language="hi",
                target_duration=27,
                style="Vox Explainer",
                scenes=scenes,
            )
            edl_file = os.path.join(tmp, "edl.json")
            director = CreativeDirector(cfg)
            directed = director.direct_storyboard(manifest, edl_output_path=edl_file)

            self.assertIn(cfg.subtitle_style, DYNAMIC_SUBTITLE_STYLES)
            self.assertEqual(cfg.subtitle_style, "bold_impact_pop")
            self.assertTrue(os.path.exists(edl_file))
            self.assertTrue(CreativeDirector._verify_no_consecutive_repeats(directed.scenes))
            # Stat scene auto-promoted to news_card overlay
            self.assertEqual(directed.scenes[2].visual_type, "news_card")
            # Hook scene got micro-cut beats
            self.assertGreaterEqual(len(directed.scenes[0].visual_beats), 2)

    def test_subtitle_verification_and_all_5_dynamic_styles(self):
        with tempfile.TemporaryDirectory() as tmp:
            scene = SceneDefinition(
                scene_id="sc_sub",
                chapter_index=0,
                title="Devanagari Check",
                narration="प्रौद्योगिकी और ₹250 करोड़ का बड़ा बदलाव हुआ।",
                visual_description="Tech grid",
                footage_queries=["india tech"],
                ai_prompt="tech",
                duration=6.0,
                speech_end_sec=4.0,
                transition="cut",
                bgm_mood="neutral",
                sfx_tag="soft_whoosh",
                subtitle_text="प्र ौद्योगिकी और ₹250 करोड़ का बड़ा बदलाव।",
                word_timings=[
                    {"text": "प्रौद्योगिकी", "start": 0.1, "end": 0.9},
                    {"text": "और", "start": 0.95, "end": 1.3},
                    {"text": "₹250", "start": 1.35, "end": 2.1},
                    {"text": "करोड़", "start": 2.2, "end": 5.8},  # overflows speech_end_sec=4.0 -> clamped!
                ],
            )
            manifest = StoryboardManifest(topic="India Tech", language="hi", target_duration=6, scenes=[scene])
            report = SubtitleGenerator.verify_subtitles(manifest, width=1080, height=1920)
            self.assertTrue(report["passed"])
            self.assertGreaterEqual(report["repairs_applied"], 1)
            self.assertLessEqual(scene.word_timings[-1]["end"], 4.0)

            for style_name in DYNAMIC_SUBTITLE_STYLES:
                ass_out = os.path.join(tmp, f"{style_name}.ass")
                SubtitleGenerator.generate_ass(manifest, ass_out, width=1080, height=1920, style_mode=style_name)
                with open(ass_out, "r", encoding="utf-8-sig") as f:
                    content = f.read()
                self.assertIn("PlayResX: 1080", content)
                self.assertIn("PlayResY: 1920", content)
                self.assertIn("Dialogue:", content)

    def test_hindi_topic_sanitization_duration_and_compositor_preview(self):
        raw_hi = "भारत रत्न क्या है अब तक कितने लोगों को भारत रत्न मिला है"
        self.assertEqual(PipelineConfig.sanitize_topic(raw_hi), raw_hi)
        self.assertGreaterEqual(VOICE_CONFIGS["hi"]["words_per_minute"], 145)

        with tempfile.TemporaryDirectory() as tmp:
            prev_png = os.path.join(tmp, "sub_prev.png")
            out_png = SubtitleGenerator.render_subtitle_preview_image(
                prev_png, sample_text="भारत रत्न Bharat सच", style_mode="karaoke_word_highlight", width=640, height=360
            )
            self.assertTrue(out_png and os.path.exists(out_png) and os.path.getsize(out_png) > 3000)

            import subprocess
            raw_img = os.path.join(tmp, "frame.png")
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:duration=1", "-frames:v", "1", raw_img],
                check=True,
            )
            comp_mp4 = os.path.join(tmp, "comp.mp4")
            res = DocumentaryCompositor.render_layered_motion_clip(
                raw_img, comp_mp4, duration=2.0, width=640, height=360, camera="zoom_in",
                date_badge="1954", callout_text="भारत रत्न",
            )
            self.assertTrue(res and os.path.exists(res) and os.path.getsize(res) > 5000)

    def test_voicestudio_offline_falls_back_cleanly_to_edge_tts(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = PipelineConfig(
                topic="Voice Test",
                language="hi",
                voice_engine="voicestudio",
                voicestudio_api_url="http://127.0.0.1:59999",
                work_dir=tmp,
                output_path=os.path.join(tmp, "out.mp4"),
            )
            ve = VoiceEngine(cfg)
            with patch.object(ve, "_generate_edge_speech", return_value=(False, [])) as mock_edge:
                ok_vs = ve._generate_voicestudio_speech("नमस्ते भारत", os.path.join(tmp, "vs.wav"))
                self.assertFalse(ok_vs)
                # Confirm full synthesis path calls edge fallback when voicestudio unreachable
                manifest = StoryboardManifest(
                    topic="Voice Test",
                    language="hi",
                    target_duration=4,
                    scenes=[
                        SceneDefinition(
                            scene_id="s1",
                            chapter_index=0,
                            title="S1",
                            narration="नमस्ते भारत।",
                            visual_description="India",
                            footage_queries=["india"],
                            ai_prompt="india",
                            duration=3.0,
                            transition="cut",
                            bgm_mood="neutral",
                            sfx_tag="soft_whoosh",
                            subtitle_text="नमस्ते भारत।",
                        )
                    ],
                )
                out_m = ve.synthesize_storyboard_narration(manifest)
                self.assertTrue(mock_edge.called)
                self.assertTrue(os.path.exists(out_m.scenes[0].voice_asset_path))

    def test_telegram_security_commands_offset_and_cleanup(self):
        allowed = get_authorized_chat_ids("8915917343,8146265514")
        self.assertEqual(allowed, {"8915917343", "8146265514"})

        sent_messages = []
        dispatched_inputs = []

        def fake_send(token, chat_id, text):
            sent_messages.append((chat_id, text))
            return True

        def fake_trigger(repo, gh_token, inputs, ref="main"):
            dispatched_inputs.append(inputs)
            return True, "https://github.com/test/actions"

        with patch("scripts.telegram_bot.send_telegram_text", side_effect=fake_send), \
             patch("scripts.telegram_bot.trigger_github_workflow", side_effect=fake_trigger):
            # Unauthorized chat ID must be ignored completely
            blocked = handle_command("/make Hack Test", "9999999", "tok", "gh", "o/r", allowed)
            self.assertIsNone(blocked)
            self.assertEqual(len(dispatched_inputs), 0)

            # /short command dispatches 9:16 shorts
            res_short = handle_command("/short AI Mystery", "8915917343", "tok", "gh", "o/r", allowed)
            self.assertIn("9:16 Shorts Triggered", res_short)
            self.assertEqual(dispatched_inputs[-1]["resolution"], "shorts")

            # /auto command dispatches auto topic discovery
            res_auto = handle_command("/auto", "8146265514", "tok", "gh", "o/r", allowed)
            self.assertIn("Auto-Trending", res_auto)
            self.assertEqual(dispatched_inputs[-1]["topic"], "auto")

            # Natural language intent (Groq/OpenAI Brain): vertical short in English with bold_impact_pop
            fake_llm = UnifiedLLMClient(llm_mode="groq", groq_api_key="dummy-groq-nl")
            with patch.object(fake_llm, "is_llm_available", return_value=True), \
                 patch.object(
                     fake_llm,
                     "generate_json",
                     return_value={
                         "intent": "make_short",
                         "topic": "Cyber Arrest Scam",
                         "language": "en",
                         "duration": 45,
                         "style": "Vox Explainer",
                         "subtitle_style": "bold_impact_pop",
                         "voice_engine": "auto",
                         "reply": "Starting short!",
                     },
                 ):
                nl_res = handle_command(
                    "Make a 45s vertical reel on Cyber Arrest Scam in English with bold impact subtitles",
                    "8915917343",
                    "tok",
                    "gh",
                    "o/r",
                    allowed,
                    llm_client=fake_llm,
                )
                self.assertIn("9:16 Shorts", nl_res)
                self.assertEqual(dispatched_inputs[-1]["resolution"], "shorts")
                self.assertEqual(dispatched_inputs[-1]["language"], "en")
                self.assertEqual(dispatched_inputs[-1]["subtitle_style"], "bold_impact_pop")

            # Natural language pure chat question must NOT dispatch a video workflow
            before_count = len(dispatched_inputs)
            with patch.object(fake_llm, "is_llm_available", return_value=True), \
                 patch.object(
                     fake_llm,
                     "generate_json",
                     return_value={"intent": "chat", "reply": "हम 5 डायनामिक सबटाइटल स्टाइल सपोर्ट करते हैं।"},
                 ):
                chat_res = handle_command("कौन से सबटाइटल उपलब्ध हैं?", "8146265514", "tok", "gh", "o/r", allowed, llm_client=fake_llm)
                self.assertIn("5 डायनामिक", chat_res)
                self.assertEqual(len(dispatched_inputs), before_count)

        # Verify poll_once acknowledges max_update_id + 1
        tg_calls = []

        def fake_tg_api(token, method, payload=None, timeout=35):
            tg_calls.append((method, payload))
            if payload and "offset" in payload:
                return {"ok": True, "result": []}
            return {
                "ok": True,
                "result": [
                    {"update_id": 500, "message": {"chat": {"id": 8915917343}, "text": "/help"}},
                ],
            }

        with patch("scripts.telegram_bot.telegram_api_request", side_effect=fake_tg_api):
            handled = poll_once("tok", "gh", "o/r", allowed)
        self.assertEqual(handled, 1)
        self.assertEqual(tg_calls[-1][1].get("offset"), 501)

        # Verify Pipeline auto-cleanup removes heavy scratch folders cleanly
        with tempfile.TemporaryDirectory() as tmp:
            heavy = os.path.join(tmp, "rendered_scenes")
            os.makedirs(heavy, exist_ok=True)
            dummy_clip = os.path.join(heavy, "clip.mp4")
            with open(dummy_clip, "wb") as f:
                f.write(b"0" * 4096)
            cfg = PipelineConfig(topic="Cleanup", work_dir=tmp, output_path=os.path.join(tmp, "final.mp4"))
            pipe = DocumentaryPipeline(cfg)
            pipe._cleanup_heavy_temp_files()
            self.assertFalse(os.path.exists(heavy))


if __name__ == "__main__":
    unittest.main()
