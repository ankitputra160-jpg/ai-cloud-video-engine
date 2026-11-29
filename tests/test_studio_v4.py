"""
tests/test_studio_v4.py - Comprehensive Tests for Studio v4.0 Architecture:
  1. Structure-First Visual-Anchored Scriptwriting (tweet_card / news_card / logo_card / counter_card)
  2. 2-Step Human Voice (--script-only export + ExternalAudioProcessor silence-cut & pause gap injection)
  3. Subtitle Hide During Visual Silence Gaps + Resume Exactness (`speech_end_sec` lock)
  4. Python-to-Video Animated Proof Cards (tweet_card, focused highlighter + zoom, logo_card, counter_card)
  5. Glow Karaoke Keyword Subtitles (`glow_karaoke`) & Zero-Drift `tpad + xfade` Scene Transitions
"""
import math
import os
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave
from unittest.mock import patch

from engine.assets.news_card import InvestigativeCardGenerator
from engine.config import PipelineConfig
from engine.pipeline import DocumentaryPipeline
from engine.renderer.editor import VideoEditor
from engine.renderer.ffmpeg_utils import get_duration
from engine.research import ResearchDossier
from engine.scriptwriter import ScriptWriter
from engine.storyboard import SceneDefinition, StoryboardEngine, StoryboardManifest
from engine.voice.audio_cutter import ExternalAudioProcessor, detect_silence_gaps
from engine.voice.subtitles import SubtitleGenerator, is_keyword_token


def _write_two_burst_voice_wav(path: str, sr: int = 24000):
    """Create 5.4s audio: [0.0..2.3s speech tone] + [2.3..2.9s silence] + [2.9..5.4s speech tone]."""
    total_s = 5.4
    n = int(sr * total_s)
    buf = bytearray()
    for i in range(n):
        t = i / sr
        if 2.30 <= t <= 2.90:
            amp = 0.0
        else:
            amp = 0.45 * math.sin(2 * math.pi * 220.0 * t)
        buf.extend(struct.pack("<h", int(amp * 32767)))
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(bytes(buf))


class TestStudioV4(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_structure_first_visual_anchored_scriptwriting(self):
        dossier = ResearchDossier(
            topic="UPI & Digital Payments",
            title="UPI क्रांति",
            english_title="UPI Digital Payments",
            summary="NPCI ने भारत में ₹500 Cr के तुरंत पेमेंट को संभव बनाया।",
            key_facts=[
                "UPI और NPCI ने डिजिटल पेमेंट को बदल दिया।",
                "सिर्फ एक सेकंड में ₹500 Cr से ज़्यादा ट्रांजेक्शन होते हैं।",
                "RBI इसकी सुरक्षा नियमों की निगरानी करता है।",
            ],
            timeline=[{"year": "2025", "event": "Milestone"}],
            entities=["UPI", "NPCI", "RBI"],
            verified_quotes=[{"speaker": "Elon Musk", "quote": "India digital payment infrastructure is remarkable."}],
            news_items=[{"headline": "RBI tightens UPI fraud monitoring rules", "source": "The Hindu", "date": "Sep 2025"}],
        )
        plan = StoryboardEngine.plan_structure(dossier, target_duration=75)
        self.assertTrue(len(plan) >= 4)
        self.assertTrue(any(p["visual_type"] == "tweet_card" for p in plan))
        self.assertTrue(any(p["visual_type"] == "news_card" and p["target_seconds"] >= 5.0 for p in plan))

        writer = ScriptWriter(language="hi", llm_mode="deterministic")
        script = writer.generate_script(dossier, target_duration=75, planned_structure=plan)
        tweet_ch = next(ch for ch in script.chapters if ch.visual_type == "tweet_card")
        # Narration must explicitly reference the locked tweet speaker!
        self.assertIn("Elon Musk", tweet_ch.narration)
        self.assertEqual(tweet_ch.quote_handle, "@elonmusk")
        self.assertTrue(len(tweet_ch.highlight_phrase) > 0)

        vo_txt = script.to_voiceover_script_txt()
        self.assertIn("[VISUAL GAP:", vo_txt)
        self.assertIn("tweet_card", vo_txt)

    def test_script_only_mode_and_external_audio_silent_gap_subtitle_sync(self):
        cfg = PipelineConfig(
            topic="UPI Payments",
            language="hi",
            duration=10,
            work_dir=os.path.join(self.tmp, "ws_so"),
            llm_mode="deterministic",
            script_only=True,
        )
        mock_dossier = ResearchDossier(
            topic="UPI Payments",
            title="UPI पेमेंट",
            english_title="UPI Payments",
            summary="UPI कैसे काम करता है।",
            key_facts=["यह बैंक-टू-बैंक तुरंत पैसा भेजता है।", "NPCI इसे चलाता है।"],
        )
        with patch("engine.research.ResearchEngine.search_topic", return_value=mock_dossier):
            res = DocumentaryPipeline(cfg).run()
        self.assertTrue(res["success"])
        self.assertTrue(res.get("script_only"))
        self.assertTrue(os.path.exists(res["voiceover_script_txt"]))

        # Test ExternalAudioProcessor cutting + appending 1.5s visual-only silence gap after Scene 1
        ext_wav = os.path.join(self.tmp, "take_a.wav")
        _write_two_burst_voice_wav(ext_wav)
        gaps = detect_silence_gaps(ext_wav, noise_db=-35.0, min_silence_dur=0.14)
        self.assertTrue(any(2.2 <= mid <= 3.0 for _, _, mid in gaps))

        manifest = StoryboardManifest(
            topic="UPI",
            language="hi",
            target_duration=7,
            scenes=[
                SceneDefinition(
                    scene_id="scene_01",
                    chapter_index=1,
                    title="Hook",
                    narration="क्या आपने सोचा है पैसा कैसे जाता है",
                    visual_description="Phone",
                    footage_queries=["upi"],
                    ai_prompt="upi",
                    duration=2.5,
                    transition="dissolve",
                    bgm_mood="curious",
                    sfx_tag="soft_whoosh",
                    subtitle_text="क्या आपने सोचा है पैसा कैसे जाता है",
                    pause_after_sec=1.5,
                ),
                SceneDefinition(
                    scene_id="scene_02",
                    chapter_index=2,
                    title="NPCI",
                    narration="NPCI इसे एक सेकंड में जोड़ता है",
                    visual_description="Network",
                    footage_queries=["network"],
                    ai_prompt="network",
                    duration=2.5,
                    transition="fade",
                    bgm_mood="focused",
                    sfx_tag="subtle_pop",
                    subtitle_text="NPCI इसे एक सेकंड में जोड़ता है",
                    pause_after_sec=0.0,
                ),
            ],
        )
        proc = ExternalAudioProcessor(voice_dir=os.path.join(self.tmp, "vcuts"), language="hi", fps=25)
        out_m = proc.process_external_audio(ext_wav, manifest)
        s1, s2 = out_m.scenes[0], out_m.scenes[1]

        # Scene 1 speech ended near 2.6s, then +1.5s visual silence added -> duration ~ 4.1s
        self.assertLess(s1.speech_end_sec, 3.2)
        self.assertGreater(s1.duration - s1.speech_end_sec, 1.1)

        # Subtitles for Scene 1 MUST stop at/before speech_end_sec and NEVER bleed into silence!
        max_s1_sub_end = max(w["end"] for w in s1.word_timings)
        self.assertLessEqual(max_s1_sub_end, s1.speech_end_sec + 0.05)

        srt_p = os.path.join(self.tmp, "gap_sync.srt")
        SubtitleGenerator.generate_srt(out_m, srt_p)
        with open(srt_p, "r", encoding="utf-8") as f:
            srt_txt = f.read()
        self.assertIn("NPCI", srt_txt)

    def test_studio_animated_cards_tweet_logo_counter_and_news_zoom(self):
        gen = InvestigativeCardGenerator(width=640, height=360, fps=25)

        tweet_mp4 = os.path.join(self.tmp, "tweet.mp4")
        res_t = gen.render_card_video(
            tweet_mp4,
            card_type="tweet_card",
            headline="21 सितंबर 2025 को नया नियम लागू हुआ और ₹500 Cr की जांच शुरू हुई",
            source="Elon Musk",
            quote_handle="@elonmusk",
            date_badge="21 Sep 2025",
            highlight_phrase="₹500 Cr की जांच शुरू हुई",
            duration=2.5,
        )
        self.assertIsNotNone(res_t)
        self.assertAlmostEqual(get_duration(tweet_mp4), 2.5, delta=0.25)

        logo_mp4 = os.path.join(self.tmp, "logo.mp4")
        res_l = gen.render_card_video(
            logo_mp4,
            card_type="logo_card",
            headline="YouTube पर डिजिटल डॉक्यूमेंट्री क्रांति",
            source="YouTube",
            entities=["YouTube"],
            date_badge="STEP 1/2",
            duration=2.0,
        )
        self.assertIsNotNone(res_l)
        self.assertAlmostEqual(get_duration(logo_mp4), 2.0, delta=0.25)

        cnt_mp4 = os.path.join(self.tmp, "counter.mp4")
        res_c = gen.render_card_video(
            cnt_mp4,
            card_type="counter_card",
            headline="देश में हर महीने डिजिटल पेमेंट",
            stat_value="₹500 Cr",
            date_badge="DATA PROOF",
            duration=2.0,
        )
        self.assertIsNotNone(res_c)
        self.assertAlmostEqual(get_duration(cnt_mp4), 2.0, delta=0.25)

    def test_glow_karaoke_and_zero_drift_xfade_transitions(self):
        self.assertTrue(is_keyword_token("UPI"))
        self.assertTrue(is_keyword_token("₹500"))
        self.assertFalse(is_keyword_token("नमस्ते"))

        v1 = os.path.join(self.tmp, "bg1.mp4")
        v2 = os.path.join(self.tmp, "bg2.mp4")
        a1 = os.path.join(self.tmp, "a1.wav")
        a2 = os.path.join(self.tmp, "a2.wav")
        for vp, col in ((v1, "#1e293b"), (v2, "#0f172a")):
            subprocess.run([
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", f"color=c={col}:s=640x360:r=25:d=3.0",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", vp,
            ], check=True)
        for ap in (a1, a2):
            subprocess.run([
                "ffmpeg", "-y", "-loglevel", "error",
                "-f", "lavfi", "-i", "sine=frequency=180:duration=3.0",
                "-ar", "44100", "-ac", "2", ap,
            ], check=True)

        cfg = PipelineConfig(
            topic="Xfade Glow Test",
            language="hi",
            resolution="720p",
            subtitle_style="glow_karaoke",
            output_path=os.path.join(self.tmp, "final_xfade.mp4"),
            work_dir=os.path.join(self.tmp, "ed_ws"),
            enable_xfade=True,
        )
        cfg.profile.width = 640
        cfg.profile.height = 360

        manifest = StoryboardManifest(
            topic="UPI",
            language="hi",
            target_duration=6,
            scenes=[
                SceneDefinition(
                    scene_id="scene_01",
                    chapter_index=1,
                    title="Intro",
                    narration="UPI भारत में चमत्कार है",
                    visual_description="UPI",
                    footage_queries=["upi"],
                    ai_prompt="upi",
                    duration=3.0,
                    speech_end_sec=2.2,
                    transition="dissolve",
                    bgm_mood="curious",
                    sfx_tag="soft_whoosh",
                    subtitle_text="UPI भारत में चमत्कार है",
                    video_asset_path=v1,
                    voice_asset_path=a1,
                ),
                SceneDefinition(
                    scene_id="scene_02",
                    chapter_index=2,
                    title="Scale",
                    narration="NPCI इसे सुरक्षित रखता है",
                    visual_description="NPCI",
                    footage_queries=["npci"],
                    ai_prompt="npci",
                    duration=3.0,
                    speech_end_sec=2.8,
                    transition="fade",
                    bgm_mood="focused",
                    sfx_tag="subtle_pop",
                    subtitle_text="NPCI इसे सुरक्षित रखता है",
                    video_asset_path=v2,
                    voice_asset_path=a2,
                ),
            ],
        )

        editor = VideoEditor(cfg)
        out_mp4 = editor.assemble_documentary(manifest)
        self.assertIsNotNone(out_mp4)
        self.assertTrue(os.path.exists(out_mp4))
        # Exact zero-drift total duration across xfade (3.0 + 3.0 = 6.0s)
        self.assertAlmostEqual(get_duration(out_mp4), 6.0, delta=0.35)


if __name__ == "__main__":
    unittest.main()
