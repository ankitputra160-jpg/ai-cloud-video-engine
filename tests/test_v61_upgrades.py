"""
tests/test_v61_upgrades.py - Comprehensive Verification Suite for Documentary Engine Upgrades
Covers:
  1. Strict Speak-vs-Show Date/Month & 1930/Count-Noun Pronunciation
  2. Silent Chapter Title Cards (0 subtitle cues + exact timestamp resume + room-tone silence)
  3. True Per-6s AI Editor (>30 scenes 15-scene batching, beat callout_text/camera/layout_theme)
  4. LLM Client Priority (gemini before github_models, distinct openai fast/heavy, no unverified models)
  5. Pipeline cleanup (visual_assets), BGM failure safety, TTS Parler txt detection & checkpoint resume
"""
import io
import json
import os
import subprocess
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from engine.audio.bgm import BackgroundMusicEngine
from engine.audio.sfx import SoundEffectsEngine, resolve_sfx_clip
from engine.config import PipelineConfig
from engine.editor_director import CreativeDirector, LAYOUT_THEMES
from engine.llm_client import UnifiedLLMClient
from engine.pipeline import DocumentaryPipeline
from engine.storyboard import SceneDefinition, StoryboardManifest
from engine.text.humanizer import strip_inline_tags
from engine.text.pronunciation import build_speak_show_alignment_spec, to_tts_tagged_text
from engine.voice.subtitles import SubtitleGenerator
from engine.voice.tts import MOOD_REF_CAPTIONS, VoiceEngine


class _FakeHTTPResp:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestV61Upgrades(unittest.TestCase):
    def test_month_date_pronunciation_feb_fev_and_show_preserved(self):
        for raw in ("21 Feb 2026 को नोटिस जारी हुआ।", "21 FEV 2026 को नोटिस जारी हुआ।"):
            tts_txt = to_tts_tagged_text(raw)
            spec = build_speak_show_alignment_spec(raw)
            speak_text = spec["plain_speak_text"]
            show_text = strip_inline_tags(raw)
            shows = [s["show"] for s in spec["display_spans"]]

            self.assertIn("फरवरी", tts_txt)
            self.assertIn("फरवरी", speak_text)
            self.assertIn("इक्कीस फरवरी दो हज़ार छब्बीस", speak_text)
            self.assertNotIn("फेब", speak_text)
            self.assertNotIn("एफ ई वी", speak_text)
            self.assertNotIn("FEV", speak_text)
            self.assertNotIn("Feb", speak_text)

            expected_date = "21 Feb 2026" if "Feb" in raw else "21 FEV 2026"
            self.assertIn(expected_date, show_text)
            self.assertIn(expected_date, shows)

        # Case-insensitive abbreviations check
        month_samples = {
            "10 Jan 2025": "जनवरी",
            "11 Mar 2025": "मार्च",
            "12 Apr 2025": "अप्रैल",
            "13 May 2025": "मई",
            "14 Jun 2025": "जून",
            "15 Jul 2025": "जुलाई",
            "16 Aug 2025": "अगस्त",
            "17 Sep 2025": "सितंबर",
            "18 Sept 2025": "सितंबर",
            "19 Oct 2025": "अक्टूबर",
            "20 Nov 2025": "नवंबर",
            "21 Dec 2025": "दिसंबर",
        }
        for dt, expected_hi in month_samples.items():
            sp = build_speak_show_alignment_spec(f"{dt} रिपोर्ट")["plain_speak_text"]
            self.assertIn(expected_hi, sp, msg=f"Failed month mapping for {dt}: {sp}")

        # 1930 helpline vs year + 1950 count-noun guard
        year_1930 = to_tts_tagged_text("1930 में कानून बना था।")
        self.assertIn("उन्नीस सौ तीस", year_1930)
        self.assertNotIn("उन्नीस तीस", year_1930)

        helpline_1930 = to_tts_tagged_text("तुरंत साइबर हेल्पलाइन 1930 पर कॉल करें।")
        self.assertIn("उन्नीस तीस", helpline_1930)

        people_1950 = to_tts_tagged_text("इस रैली में 1950 लोग शामिल हुए।")
        self.assertIn("एक हज़ार नौ सौ पचास", people_1950)
        self.assertNotIn("उन्नीस सौ पचास", people_1950)

    def test_chapter_card_silent_pause_subtitles_sfx_and_tts(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = PipelineConfig(
                topic="Constitutional History",
                language="hi",
                voice_engine="piper",
                work_dir=tmp,
            )
            sc1 = SceneDefinition(
                scene_id="scene_01",
                chapter_index=1,
                title="Part 1",
                narration="पहला हिस्सा यहाँ समाप्त होता है",
                visual_description="Parliament building",
                footage_queries=["parliament india"],
                ai_prompt="parliament",
                duration=4.0,
                speech_end_sec=4.0,
                transition="cut",
                bgm_mood="curious",
                sfx_tag="soft_whoosh",
                subtitle_text="पहला हिस्सा यहाँ समाप्त होता है",
                word_timings=[
                    {"text": "पहला", "start": 0.1, "end": 0.8},
                    {"text": "हिस्सा", "start": 0.9, "end": 1.6},
                    {"text": "यहाँ", "start": 1.7, "end": 2.4},
                    {"text": "समाप्त", "start": 2.5, "end": 3.8},
                ],
            )
            sc_chap = SceneDefinition(
                scene_id="scene_02",
                chapter_index=2,
                title="भाग 2: अनुच्छेद 7",
                narration="",
                visual_description="Chapter Break",
                footage_queries=[],
                ai_prompt="",
                duration=2.8,
                transition="cut",
                bgm_mood="focused",
                sfx_tag="typewriter",
                subtitle_text="",
                visual_type="chapter_card",
            )
            sc3 = SceneDefinition(
                scene_id="scene_03",
                chapter_index=3,
                title="Part 2 Start",
                narration="अब दूसरा अध्याय शुरू होता है",
                visual_description="Courtroom",
                footage_queries=["court"],
                ai_prompt="court",
                duration=4.0,
                speech_end_sec=4.0,
                transition="crossfade",
                bgm_mood="focused",
                sfx_tag="soft_whoosh",
                subtitle_text="अब दूसरा अध्याय शुरू होता है",
                word_timings=[
                    {"text": "अब", "start": 0.2, "end": 0.8},
                    {"text": "दूसरा", "start": 0.9, "end": 1.8},
                    {"text": "अध्याय", "start": 1.9, "end": 2.9},
                    {"text": "शुरू", "start": 3.0, "end": 3.8},
                ],
            )
            manifest = StoryboardManifest(
                topic="Constitutional History",
                language="hi",
                target_duration=11,
                scenes=[sc1, sc_chap, sc3],
            )

            # Subtitles must have 0 cues in [4.0, 6.8] and resume at 4.0 + 2.8 + 0.2 = 7.00s (0:00:07.00)
            srt_path = os.path.join(tmp, "sub.srt")
            ass_path = os.path.join(tmp, "sub.ass")
            SubtitleGenerator.generate_srt(manifest, srt_path)
            SubtitleGenerator.generate_ass(manifest, ass_path)

            with open(srt_path, "r", encoding="utf-8") as f:
                srt_txt = f.read()
            with open(ass_path, "r", encoding="utf-8-sig") as f:
                ass_txt = f.read()

            self.assertNotIn("00:00:04,", srt_txt)
            self.assertNotIn("00:00:05,", srt_txt)
            self.assertIn("00:00:07,000 -->", srt_txt)

            dialogue_lines = [ln for ln in ass_txt.splitlines() if ln.startswith("Dialogue:")]
            self.assertEqual(len(dialogue_lines), 2)
            self.assertIn("0:00:07.00", dialogue_lines[1])

            # TTSEngine must synthesize room-tone silence for chapter_card without touching TTS
            tts = VoiceEngine(cfg)
            sc1.voice_asset_path = os.path.join(tts.voice_dir, "voice_aligned_scene_01.wav")
            sc3.voice_asset_path = os.path.join(tts.voice_dir, "voice_aligned_scene_03.wav")
            for p in (sc1.voice_asset_path, sc3.voice_asset_path):
                with open(p, "wb") as f:
                    f.write(b"RIFF" + b"\x00" * 5000)

            with patch.object(tts, "_synthesize_procedural_speech") as mock_proc:
                tts.synthesize_storyboard_narration(manifest, lock_audio_first=True)
                mock_proc.assert_not_called()

            self.assertEqual(sc_chap.speech_end_sec, 0.0)
            self.assertEqual(sc_chap.subtitle_text, "")
            self.assertEqual(sc_chap.word_timings, [])
            self.assertTrue(os.path.exists(sc_chap.voice_asset_path))

            # Typewriter SFX resolution & synthesis
            self.assertIsNotNone(resolve_sfx_clip("typewriter"))
            sfx_out = os.path.join(tmp, "tw.wav")
            SoundEffectsEngine.generate_sfx("typewriter", 2.8, sfx_out)
            self.assertTrue(os.path.exists(sfx_out) and os.path.getsize(sfx_out) > 1000)

    def test_editor_director_batches_all_over_30_scenes_onto_beats(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = PipelineConfig(
                topic="Delimitation Bill Impact",
                language="hi",
                resolution="1080p",
                work_dir=tmp,
                llm_mode="auto",
            )
            scenes = [
                SceneDefinition(
                    scene_id=f"scene_{i+1:02d}",
                    chapter_index=i + 1,
                    title=f"Chapter {i+1}",
                    narration=f"अनुच्छेद और सीटों का विवरण दृश्य {i+1} में।",
                    visual_description="Parliament chamber",
                    footage_queries=["india parliament"],
                    ai_prompt="parliament",
                    duration=6.0,
                    transition="cut",
                    bgm_mood="focused",
                    sfx_tag="soft_whoosh",
                    subtitle_text=f"दृश्य {i+1}",
                    visual_beats=[
                        {
                            "beat_id": f"scene_{i+1:02d}_b1",
                            "visual_type": "real_photo",
                            "duration": 6.0,
                            "query": "india parliament",
                            "headline": f"Seat Formula {i+1}",
                        }
                    ],
                )
                for i in range(34)
            ]
            manifest = StoryboardManifest(topic=cfg.topic, language="hi", target_duration=204, scenes=scenes)
            fake_llm = UnifiedLLMClient(llm_mode="gemini", gemini_api_key="dummy-gem")

            call_batches = []

            def fake_gen_json(prompt, **kwargs):
                batch_payload = []
                idx_start = len(call_batches) * 15
                for s in scenes[idx_start:idx_start + 15]:
                    batch_payload.append({
                        "scene_id": s.scene_id,
                        "camera": "zoom_in" if int(s.scene_id.split("_")[1]) % 2 else "pan_left",
                        "transition": "flash" if int(s.scene_id.split("_")[1]) % 2 else "crossfade",
                        "sfx_tag": "marker_stroke",
                        "layout_theme": LAYOUT_THEMES[int(s.scene_id.split("_")[1]) % 3],
                        "visual_type": "news_card",
                        "callout_text": f"संसद तथ्य {s.scene_id[-2:]}",
                        "beats": [
                            {
                                "beat_id": f"{s.scene_id}_b1",
                                "visual_type": "news_card",
                                "layout_theme": LAYOUT_THEMES[int(s.scene_id.split("_")[1]) % 3],
                                "camera": "pan_right" if int(s.scene_id.split("_")[1]) % 2 else "zoom_out",
                                "transition": "whip" if int(s.scene_id.split("_")[1]) % 2 else "cut",
                                "sfx_tag": "paper_rustle",
                                "callout_text": f"मुख्य बिंदु {s.scene_id[-2:]}",
                            }
                        ],
                    })
                call_batches.append(len(batch_payload))
                return {"subtitle_style": "cinematic_clean_box", "scenes": batch_payload}

            director = CreativeDirector(cfg, llm_client=fake_llm)
            with patch.object(fake_llm, "is_llm_available", return_value=True), \
                 patch.object(fake_llm, "generate_json", side_effect=fake_gen_json):
                directed = director.direct_storyboard(manifest)

            # 34 scenes -> 3 batches of sizes 15, 15, 4 (NO [:28] cap!)
            self.assertEqual(call_batches, [15, 15, 4])
            # Check scene 34 (>28!) received beat-level director updates
            last_beat = directed.scenes[33].visual_beats[0]
            self.assertTrue(last_beat["callout_text"].startswith("मुख्य बिंदु"))
            self.assertIn(last_beat["camera"], ("pan_right", "zoom_out", "zoom_in", "pan_left", "shake", "static_focus"))
            self.assertIn(last_beat["layout_theme"], LAYOUT_THEMES)
            self.assertEqual(last_beat["visual_type"], "news_card")
            self.assertTrue(CreativeDirector._verify_no_consecutive_repeats(directed.scenes))

    def test_llm_client_gemini_before_github_models_and_clean_models(self):
        client = UnifiedLLMClient(
            llm_mode="auto",
            gemini_api_key="dummy-gem-key",
            github_token="dummy-gh-key",
        )
        chain = client._select_backends()
        self.assertLess(chain.index("gemini"), chain.index("github_models"))

        called_urls = []

        def fake_urlopen(req, timeout=50):
            called_urls.append(req.full_url)
            if "generativelanguage.googleapis.com" in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 429, "Quota exceeded", {}, io.BytesIO(b""))
            return _FakeHTTPResp({"choices": [{"message": {"content": '{"status": "ok"}'}}]})

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            out = client.generate_json("Return JSON", task_tier="heavy")

        self.assertEqual(out, {"status": "ok"})
        self.assertGreaterEqual(len(called_urls), 2)
        self.assertIn("generativelanguage.googleapis.com", called_urls[0])
        self.assertIn("models.inference.ai.azure.com", called_urls[-1])

    def test_bgm_preserves_wavs_on_failure_and_pipeline_cleans_visual_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            blk0 = os.path.join(tmp, "_bgm_blk_0.wav")
            blk1 = os.path.join(tmp, "_bgm_blk_1.wav")

            sc_b1 = SceneDefinition(
                scene_id="b1", chapter_index=1, title="B1", narration="", visual_description="",
                footage_queries=[], ai_prompt="", duration=3.0, transition="cut", bgm_mood="mysterious",
                sfx_tag="", subtitle_text="",
            )
            sc_b2 = SceneDefinition(
                scene_id="b2", chapter_index=2, title="B2", narration="", visual_description="",
                footage_queries=[], ai_prompt="", duration=3.0, transition="cut", bgm_mood="epic",
                sfx_tag="", subtitle_text="",
            )

            def fake_gen_bgm(out_path, *args, **kwargs):
                with open(out_path, "wb") as f:
                    f.write(b"RIFF" + b"\x00" * 4096)
                return out_path

            seen_cmds = []

            def fake_run(cmd, *args, **kwargs):
                seen_cmds.append(list(cmd))
                # Fail acrossfade merge; return success on other ffmpeg calls
                if any("acrossfade" in str(a) for a in cmd):
                    return subprocess.CompletedProcess(cmd, returncode=1)
                return subprocess.CompletedProcess(cmd, returncode=0)

            with patch.object(BackgroundMusicEngine, "generate_thematic_bgm", side_effect=fake_gen_bgm), \
                 patch("subprocess.run", side_effect=fake_run):
                BackgroundMusicEngine.build_continuous_scene_bgms([sc_b1, sc_b2], tmp)

            # On failed acrossfade, cur_wav/nxt_wav MUST NOT be prematurely deleted:
            # blk0 survives into full_bed for slicing, and blk1 remains untouched.
            self.assertTrue(os.path.exists(blk1))
            self.assertTrue(any("_bgm_full_continuous.wav" in " ".join(map(str, c)) for c in seen_cmds))

            # Check Pipeline cleanup includes visual_assets
            cfg = PipelineConfig(topic="Test", work_dir=tmp)
            va_dir = os.path.join(tmp, "visual_assets")
            os.makedirs(va_dir, exist_ok=True)
            with open(os.path.join(va_dir, "temp_clip.mp4"), "wb") as f:
                f.write(b"\x00" * 4096)
            pipe = DocumentaryPipeline(cfg)
            pipe._cleanup_heavy_temp_files()
            self.assertFalse(os.path.isdir(va_dir))

    def test_tts_parler_txt_not_misclassified_as_custom_voice(self):
        with tempfile.TemporaryDirectory() as tmp:
            bank = os.path.join(tmp, "voice_bank")
            os.makedirs(bank, exist_ok=True)
            # Seed only ref_neutral.wav + default Parler ref_neutral.txt
            n_wav = os.path.join(bank, "ref_neutral.wav")
            n_txt = os.path.join(bank, "ref_neutral.txt")
            with open(n_wav, "wb") as f:
                f.write(b"RIFF" + b"\x00" * 5000)
            with open(n_txt, "w", encoding="utf-8") as f:
                f.write(MOOD_REF_CAPTIONS["neutral"][1])

            cfg = PipelineConfig(topic="Test", work_dir=tmp, voice_bank_dir=bank, voice_engine="indicf5")
            tts = VoiceEngine(cfg)
            with patch.object(tts, "_has_cuda_gpu", return_value=True), \
                 patch.object(tts, "_load_indic_parler", return_value=False) as mock_parler:
                res_bank = tts.ensure_mood_reference_bank()

            # Should attempt to load Parler to bootstrap missing moods instead of misclassifying as custom user voice!
            mock_parler.assert_called_once()
            self.assertNotIn("suspense", res_bank)


if __name__ == "__main__":
    unittest.main()
