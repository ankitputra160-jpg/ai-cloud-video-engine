"""
engine/pipeline.py - Master Documentary Production Pipeline Orchestrator (v3.0)
Executes Stages A through H with:
  - Fact-Sheet Locking (Research -> fact_sheet.json)
  - 3-Pass Spontaneous Hinglish Script + blader/humanizer Anti-AI Critic + Speak/Show Span-IDs
  - Audio-First Timing Lock (Voice synthesis & CTC forced alignment BEFORE visual cutting -> Zero Drift)
  - Crash-Proof Step-Wise Checkpointing & Auto-Resume (Google Drive compatible)
  - Hybrid Visuals (45% Archival/Real : 25% Playwright News/Map Cards : 25% FLUX : 5% Hero LTX I2V)
  - Hardware NVENC Assembly + Static Devanagari Fonts + Auto-Thumbnail Export
"""
import argparse
import json
import logging
import os
import shutil
import sys
import time
from typing import Any, Dict

from engine.assets.manager import VisualAssetManager
from engine.audio.bgm import BackgroundMusicEngine, bootstrap_cc0_bgm_bank
from engine.audio.mixer import AudioProductionMixer
from engine.audio.sfx import SoundEffectsEngine
from engine.checkpoint import CheckpointManager
from engine.config import (
    PipelineConfig,
    SUPPORTED_LLM_MODES,
    SUPPORTED_SUBTITLE_STYLES,
    SUPPORTED_VOICE_ENGINES,
    load_dotenv_file,
)
from engine.editor_director import CreativeDirector
from engine.llm_client import UnifiedLLMClient
from engine.outline import StoryOutlinePlanner
from engine.qc.inspector import QCReport, QualityInspector
from engine.renderer.editor import VideoEditor
from engine.renderer.thumbnail import AutoThumbnailGenerator
from engine.research import ResearchDossier, ResearchEngine
from engine.scriptwriter import DocumentaryScript, ScriptWriter
from engine.storyboard import StoryboardEngine, StoryboardManifest
from engine.voice.subtitles import SubtitleGenerator
from engine.voice.tts import VoiceEngine
from engine.yt_skills import export_youtube_package_and_chapters

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("documentary.pipeline")


class DocumentaryPipeline:
    def __init__(self, config: PipelineConfig):
        self.config = config
        self.work_dir = config.work_dir
        os.makedirs(self.work_dir, exist_ok=True)
        self.checkpoint = CheckpointManager(self.work_dir)

    def run(self) -> Dict[str, Any]:
        """Execute end-to-end documentary pipeline cleanly with Audio-First timing & resume checkpoints."""
        start_time = time.time()
        logger.info("=" * 60)
        logger.info("🎬 Starting AI Documentary Production Engine v3.0")
        logger.info(f"📋 Topic: {self.config.topic} | Style: {self.config.style} | LLM: {self.config.llm_mode}")
        logger.info(
            f"⏱️ Target: {self.config.duration}s | Lang: {self.config.language} | "
            f"Res: {self.config.resolution} | Preview: {self.config.preview_only}"
        )
        logger.info("=" * 60)

        manifest_path = os.path.join(self.work_dir, "storyboard.json")
        dossier_path = os.path.join(self.work_dir, "research_dossier.json")
        fact_sheet_path = os.path.join(self.work_dir, "fact_sheet.json")
        script_path = os.path.join(self.work_dir, "script.json")

        llm_client = UnifiedLLMClient(
            llm_mode=self.config.llm_mode,
            openai_api_keys=getattr(self.config, "openai_api_keys", None),
            openai_base_url=getattr(self.config, "openai_base_url", None),
            apinex_api_keys=getattr(self.config, "apinex_api_keys", None),
            apinex_base_url=getattr(self.config, "apinex_base_url", None),
            github_token=getattr(self.config, "github_token", None),
            gemini_api_key=self.config.gemini_api_key,
            groq_api_key=self.config.groq_api_key,
            cerebras_api_keys=getattr(self.config, "cerebras_api_keys", None),
            hf_token=self.config.hf_token,
        )

        if str(self.config.topic).strip().lower() in ("auto", "auto_trending", "trending"):
            logger.info("🔥 Auto-Topic mode enabled: discovering trending topic in cloud...")
            discovery_engine = ResearchEngine(
                timeout=self.config.http_timeout,
                language=self.config.language,
                llm_client=llm_client,
            )
            self.config.topic = PipelineConfig.sanitize_topic(discovery_engine.discover_trending_topic())
            logger.info(f"🎯 Selected Trending Topic: {self.config.topic}")

        manifest: StoryboardManifest
        if self.config.storyboard_file and os.path.exists(self.config.storyboard_file):
            logger.info(f"\n--- STAGES A-C: Loading Curated Storyboard ({self.config.storyboard_file}) ---")
            manifest = StoryboardManifest.load_json(self.config.storyboard_file)
            manifest.save_json(manifest_path)
            self.checkpoint.mark_stage_done("storyboard", manifest_path)
        elif self.checkpoint.is_stage_done("storyboard", manifest_path):
            logger.info(f"\n--- CHECKPOINT RESUME: Loading Storyboard from {manifest_path} ---")
            manifest = StoryboardManifest.load_json(manifest_path)
        else:
            # -------------------------------------------------------------
            # STAGE A: Deep Multi-Source Research + Fact-Sheet Lock
            # -------------------------------------------------------------
            logger.info("\n--- STAGE A: Fact-Proof Multi-Source Research ---")
            if self.checkpoint.is_stage_done("research", dossier_path):
                with open(dossier_path, "r", encoding="utf-8") as f:
                    d_data = json.load(f)
                dossier = ResearchDossier(**{k: v for k, v in d_data.items() if k in ResearchDossier.__dataclass_fields__})
                logger.info(f"✅ Resumed Research Dossier: '{dossier.title}'")
            else:
                research_engine = ResearchEngine(
                    timeout=self.config.http_timeout,
                    language=self.config.language,
                    llm_client=llm_client,
                )
                dossier = research_engine.search_topic(self.config.topic)
                with open(dossier_path, "w", encoding="utf-8") as f:
                    json.dump(dossier.to_dict(), f, indent=2, ensure_ascii=False)
                dossier.save_fact_sheet(fact_sheet_path)
                self.checkpoint.mark_stage_done("research", dossier_path)
                logger.info(f"✅ Research locked: '{dossier.title}' ({len(dossier.key_facts)} facts, {len(dossier.news_items)} news items)")

            # -------------------------------------------------------------
            # STAGE B1: Intelligent Narrative Outline + Structure Blueprint
            # -------------------------------------------------------------
            logger.info("\n--- STAGE B1: StoryOutlinePlanner & Card Blueprint ---")
            outline_planner = StoryOutlinePlanner(llm_client=llm_client, language=self.config.language)
            story_outline = outline_planner.plan_outline(
                dossier, self.config.duration, style=self.config.resolved_primary_style
            )
            outline_path = os.path.join(self.work_dir, "outline.json")
            story_outline.save_json(outline_path)
            logger.info(
                f"🗺️ Story Outline locked: {story_outline.part_count} Main Parts, "
                f"{story_outline.total_sub_topics} Sub-Topics ({story_outline.source_mode})"
            )
            planned_structure = StoryboardEngine.plan_structure(
                dossier, self.config.duration, outline=story_outline
            )

            # -------------------------------------------------------------
            # STAGE B2: Visual-Anchored 3-Pass Spontaneous Script & Humanizer
            # -------------------------------------------------------------
            logger.info("\n--- STAGE B2: Visually-Anchored Script & Hindi Humanizer ---")
            writer = ScriptWriter(
                language=self.config.language,
                words_per_minute=self.config.voice_settings.get("words_per_minute", 130),
                style=self.config.resolved_primary_style,
                gemini_api_key=self.config.gemini_api_key,
                groq_api_key=self.config.groq_api_key,
                hf_token=self.config.hf_token,
                llm_mode=self.config.llm_mode,
                llm_client=llm_client,
            )
            script: DocumentaryScript = writer.generate_script(
                dossier, self.config.duration, planned_structure=planned_structure
            )

            with open(script_path, "w", encoding="utf-8") as f:
                json.dump(script.to_dict(), f, indent=2, ensure_ascii=False)
            script_md_path = os.path.join(self.work_dir, "2d_script.md")
            with open(script_md_path, "w", encoding="utf-8") as f:
                f.write(script.to_2d_markdown())
            vo_txt_path = os.path.join(self.work_dir, "voiceover_script.txt")
            with open(vo_txt_path, "w", encoding="utf-8") as f:
                f.write(script.to_voiceover_script_txt())
            self.checkpoint.mark_stage_done("script", script_path)
            logger.info(f"✅ Script composed: {len(script.chapters)} beats, {script.total_words} display words")

            # -------------------------------------------------------------
            # STAGE C: HookAndBeatArchitect + AI Creative Director EDL
            # -------------------------------------------------------------
            logger.info("\n--- STAGE C: Hook & Beat Storyboard + AI Creative Director ---")
            sb_engine = StoryboardEngine()
            manifest = sb_engine.generate_storyboard(script)
            if self.config.preview_only and len(manifest.scenes) > 3:
                logger.info("⚡ Preview mode active: slicing first 3 hook beats (~30-40s).")
                manifest.scenes = manifest.scenes[:3]
                manifest.target_duration = int(round(manifest.total_duration))

            director = CreativeDirector(self.config, llm_client=llm_client)
            manifest = director.direct_storyboard(
                manifest,
                edl_output_path=os.path.join(self.work_dir, "edl.json"),
            )
            manifest.save_json(manifest_path)
            self.checkpoint.mark_stage_done("storyboard", manifest_path)
            logger.info(f"✅ Storyboard & EDL ready: {len(manifest.scenes)} chapters, planned {manifest.total_duration:.1f}s")

        if self.config.subtitle_style == "auto":
            self.config.subtitle_style = getattr(manifest, "recommended_subtitle_style", "") or "karaoke_word_highlight"

        if getattr(self.config, "script_only", False):
            vo_txt_path = os.path.join(self.work_dir, "voiceover_script.txt")
            if not os.path.exists(vo_txt_path):
                with open(vo_txt_path, "w", encoding="utf-8") as f:
                    f.write("\n\n".join(s.narration for s in manifest.scenes))
            logger.info(f"📝 Script-Only Mode complete! Generate your audio from: {vo_txt_path}")
            return {
                "success": True,
                "script_only": True,
                "voiceover_script_txt": vo_txt_path,
                "storyboard_path": manifest_path,
                "manifest": manifest.to_dict(),
                "elapsed_seconds": time.time() - start_time,
            }

        # -------------------------------------------------------------
        # STAGE D (AUDIO-FIRST): Emotion Voice Synthesis + MMS-300M Sync + Subtitles
        # Runs BEFORE visual cutting so every clip matches exact spoken audio (Zero Drift!)
        # -------------------------------------------------------------
        logger.info("\n--- STAGE D (Audio-First): Expressive Voiceover, CTC Alignment & Subtitles ---")
        voice_engine = VoiceEngine(self.config)
        manifest = voice_engine.synthesize_storyboard_narration(manifest, lock_audio_first=True)

        sub_qc = SubtitleGenerator.verify_subtitles(
            manifest,
            width=self.config.profile.width,
            height=self.config.profile.height,
        )
        with open(os.path.join(self.work_dir, "subtitle_qc.json"), "w", encoding="utf-8") as sqf:
            json.dump(sub_qc, sqf, indent=2, ensure_ascii=False)
        logger.info(
            f"📝 Subtitle verification: {sub_qc['total_cues']} cues | {sub_qc['repairs_applied']} auto-repairs"
        )

        srt_path = os.path.join(self.work_dir, "subtitles.srt")
        ass_path = os.path.join(self.work_dir, "subtitles.ass")
        SubtitleGenerator.generate_srt(manifest, srt_path)
        SubtitleGenerator.generate_ass(
            manifest,
            ass_path,
            width=self.config.profile.width,
            height=self.config.profile.height,
            style_mode=self.config.subtitle_style,
        )
        manifest.save_json(manifest_path)
        self.checkpoint.mark_stage_done("voice_and_subtitles", manifest_path)
        logger.info(f"✅ Audio-First timing locked ({manifest.total_duration:.2f}s total) & subtitles generated.")

        # -------------------------------------------------------------
        # STAGE E: Hybrid Visual Retrieval, OpenCLIP QC, Cards, FLUX & Hero LTX I2V
        # -------------------------------------------------------------
        logger.info("\n--- STAGE E: Hybrid Visual Asset Pipeline & OpenCLIP QC ---")
        asset_manager = VisualAssetManager(self.config, llm_client=llm_client)
        manifest = asset_manager.retrieve_assets_for_storyboard(manifest)
        manifest.save_json(manifest_path)
        self.checkpoint.mark_stage_done("visual_assets", manifest_path)
        logger.info(f"✅ Visual assets verified & frame-locked to {self.config.resolution}")

        # -------------------------------------------------------------
        # STAGE F: Foley SFX Placement & Sidechain Audio Production
        # -------------------------------------------------------------
        logger.info("\n--- STAGE F: Foley SFX & Broadcast -14 LUFS LRA=6 Mixing ---")
        audio_dir = os.path.join(self.work_dir, "mastered_audio")
        voice_dir = os.path.join(self.work_dir, "voice_tracks")
        os.makedirs(audio_dir, exist_ok=True)
        bgm_bank_dir = getattr(self.config, "bgm_bank_dir", None)
        if not bgm_bank_dir or not os.path.isdir(bgm_bank_dir):
            bgm_bank_dir = bgm_bank_dir or os.path.join(self.work_dir, "bgm_bank")
            try:
                bootstrap_cc0_bgm_bank(bgm_bank_dir, timeout=self.config.http_timeout)
            except Exception as e:
                logger.warning(f"CC0 BGM auto-bootstrap skipped cleanly: {e}")
        else:
            # Ensure all 4 mood folders exist and are populated if bank dir is empty
            has_any_track = any(
                fname.lower().endswith((".mp3", ".wav", ".ogg", ".oga", ".m4a"))
                for _, _, files in os.walk(bgm_bank_dir)
                for fname in files
            )
            if not has_any_track:
                try:
                    bootstrap_cc0_bgm_bank(bgm_bank_dir, timeout=self.config.http_timeout)
                except Exception as e:
                    logger.warning(f"CC0 BGM auto-bootstrap skipped cleanly: {e}")
        bgm_scene_map = BackgroundMusicEngine.build_continuous_scene_bgms(
            manifest.scenes, audio_dir, bgm_bank_dir=bgm_bank_dir, crossfade_sec=2.0
        )

        for idx, scene in enumerate(manifest.scenes):
            mixed_audio_path = os.path.join(audio_dir, f"mixed_{scene.scene_id}.wav")
            clean_voice_path = os.path.join(voice_dir, f"voice_aligned_{scene.scene_id}.wav")
            if os.path.exists(mixed_audio_path) and os.path.getsize(mixed_audio_path) > 4000 and scene.voice_asset_path == mixed_audio_path:
                bgm_tmp = bgm_scene_map.get(scene.scene_id)
                if bgm_tmp and os.path.exists(bgm_tmp):
                    os.remove(bgm_tmp)
                continue

            bgm_scene_path = bgm_scene_map.get(scene.scene_id) or os.path.join(audio_dir, f"bgm_{scene.scene_id}.wav")
            if not os.path.exists(bgm_scene_path):
                BackgroundMusicEngine.generate_thematic_bgm(
                    bgm_scene_path,
                    scene.duration,
                    mood=scene.bgm_mood,
                    bgm_bank_dir=bgm_bank_dir,
                    chapter_index=idx,
                )

            sfx_scene_path = os.path.join(audio_dir, f"sfx_{scene.scene_id}.wav")
            SoundEffectsEngine.generate_sfx(
                scene.sfx_tag,
                scene.duration,
                sfx_scene_path,
                visual_beats=getattr(scene, "visual_beats", None),
                sfx_query=getattr(scene, "sfx_query", ""),
            )
            scene.sfx_asset_path = sfx_scene_path

            # Always prefer clean unmixed voice track if available (safe on resume/re-mix)
            source_voice = clean_voice_path if os.path.exists(clean_voice_path) else scene.voice_asset_path
            AudioProductionMixer.mix_scene_audio(
                voice_path=source_voice,
                sfx_path=sfx_scene_path,
                bgm_path=bgm_scene_path,
                output_path=mixed_audio_path,
                duration=scene.duration,
                archive_quote=bool(getattr(scene, "is_archive_quote", False)),
            )
            scene.voice_asset_path = mixed_audio_path

            for tmp_wav in (bgm_scene_path, sfx_scene_path):
                if os.path.exists(tmp_wav):
                    try:
                        os.remove(tmp_wav)
                    except OSError:
                        pass

        manifest.save_json(manifest_path)
        self.checkpoint.mark_stage_done("audio_mix", manifest_path)
        logger.info("✅ Audio tracks mixed cleanly with sidechain ducking and Foley SFX.")

        # -------------------------------------------------------------
        # STAGE G: Hardware NVENC / CPU Assembly & Static-Font Subtitle Burn
        # -------------------------------------------------------------
        logger.info("\n--- STAGE G: Video Assembly & Faststart MP4 Packaging ---")
        editor = VideoEditor(self.config)
        final_video = editor.assemble_documentary(manifest, srt_path=srt_path)
        if not final_video or not os.path.exists(final_video):
            raise RuntimeError("Video rendering failed in Stage G.")
        self.checkpoint.mark_stage_done("rendered_video", final_video)

        # -------------------------------------------------------------
        # STAGE H: Quality Control Inspection & Auto-Thumbnail Export
        # -------------------------------------------------------------
        logger.info("\n--- STAGE H: Quality Inspection & Auto-Thumbnail ---")
        qc_inspector = QualityInspector(self.config)
        qc_sub_path = ass_path if os.path.exists(ass_path) else (srt_path if os.path.exists(srt_path) else None)
        qc_report: QCReport = qc_inspector.inspect_video(
            final_video,
            expected_duration=manifest.total_duration,
            subtitle_path=qc_sub_path,
            manifest=manifest,
        )
        qc_path = os.path.join(self.work_dir, "qc_report.json")
        qc_report.save_json(qc_path)

        try:
            yt_pkg = export_youtube_package_and_chapters(manifest, srt_path, self.work_dir)
            logger.info(f"📺 YouTube Agent Skills package & chapters exported: {yt_pkg.get('chapters_txt')}")
        except Exception as e:
            logger.debug(f"YouTube package export skipped cleanly: {e}")

        thumb_out = None
        if self.config.generate_thumbnail and self.config.thumbnail_path:
            hook_line = getattr(manifest, "thumbnail_hook", "") or (
                manifest.scenes[0].narration if manifest.scenes else self.config.topic
            )
            thumb_out = AutoThumbnailGenerator.generate_thumbnail(
                final_video,
                hook_text=hook_line,
                output_jpg_path=self.config.thumbnail_path,
                duration=qc_report.actual_duration or manifest.total_duration,
            )

        if getattr(self.config, "auto_cleanup", True):
            self._cleanup_heavy_temp_files()

        elapsed = time.time() - start_time
        logger.info("\n" + "=" * 60)
        logger.info(f"🏆 DOCUMENTARY PRODUCTION COMPLETED in {elapsed:.1f}s")
        logger.info(f"📁 Video: {final_video} ({qc_report.file_size_bytes // 1024} KB)")
        if thumb_out:
            logger.info(f"🖼️ Thumbnail: {thumb_out}")
        logger.info(f"⏱️ Actual Duration: {qc_report.actual_duration:.2f}s (Locked: {manifest.total_duration:.2f}s)")
        logger.info(f"📊 QC Status: {qc_report.status}")
        logger.info("=" * 60 + "\n")

        return {
            "success": qc_report.passed,
            "video_path": final_video,
            "thumbnail_path": thumb_out,
            "qc_report": qc_report.to_dict(),
            "manifest": manifest.to_dict(),
            "elapsed_seconds": elapsed,
        }

    def _cleanup_heavy_temp_files(self) -> None:
        """Delete heavy intermediate video/audio scratch folders after final MP4 passes."""
        freed_bytes = 0
        heavy_dirs = (
            "rendered_scenes",
            "visual_assets",
            "visual_cache",
            "assets_cache",
            "mastered_audio",
            "voice_tracks",
            "scene_subs",
        )
        for sub in heavy_dirs:
            target = os.path.join(self.work_dir, sub)
            if not os.path.isdir(target):
                continue
            for root, _, files in os.walk(target):
                for fn in files:
                    fp = os.path.join(root, fn)
                    try:
                        freed_bytes += os.path.getsize(fp)
                    except OSError:
                        pass
            try:
                shutil.rmtree(target, ignore_errors=True)
            except OSError:
                pass
        if freed_bytes > 0:
            logger.info(f"🧹 Auto-Cleanup reclaimed {freed_bytes / (1024 * 1024):.1f} MB temporary scratch data.")


def main():
    load_dotenv_file()
    parser = argparse.ArgumentParser(description="AI Documentary Production Engine v6.0")
    parser.add_argument("--topic", default="The History of Electric Vehicles", help="Documentary subject or 'auto' for trending discovery")
    parser.add_argument("--style", default="Auto", help="Visual/Narrative style (Auto, Documentary, 2D Animation, Vox Explainer, Historical, Scientific, Biographical)")
    parser.add_argument("--duration", type=int, default=60, help="Target duration in seconds (10 - 1500)")
    parser.add_argument("--language", default="en", choices=["en", "hi"], help="Narration language")
    parser.add_argument("--resolution", default="1080p", choices=["1080p", "4k", "720p", "shorts", "9:16"], help="Output resolution")
    parser.add_argument("--subtitle-style", default="auto", choices=list(SUPPORTED_SUBTITLE_STYLES), help="Subtitle render preset")
    parser.add_argument("--voice-engine", default="auto", choices=list(SUPPORTED_VOICE_ENGINES), help="Voice synthesizer")
    parser.add_argument("--llm-mode", default="auto", choices=list(SUPPORTED_LLM_MODES), help="LLM script backend")
    parser.add_argument("--storyboard-file", default=None, help="Optional pre-curated storyboard JSON path")
    parser.add_argument("--voice-bank-dir", default=None, help="Directory holding ref_neutral/suspense/angry/fast WAVs or custom MP3")
    parser.add_argument("--voice-ref", default=None, help="Path to custom voice reference .mp3/.wav for zero-shot cloning")
    parser.add_argument("--voice-ref-text", default=None, help="Exact spoken transcript matching --voice-ref audio")
    parser.add_argument("--elevenlabs-voice-id", default=None, help="Optional ElevenLabs Voice ID (skips IVC clone)")
    parser.add_argument("--bgm-bank-dir", default=None, help="Directory holding 4-mood CC0 BGM folders")
    parser.add_argument("--script-only", action="store_true", help="Stop after Research+Structure+Script and export voiceover_script.txt")
    parser.add_argument("--voice-audio", default=None, help="External human/AI narration .mp3/.wav to auto-cut, gap-pad & sync")
    parser.add_argument("--omnivoice-device", default="auto", choices=["auto", "cuda", "mps", "cpu"], help="OmniVoice compute device override")
    parser.add_argument("--no-xfade", action="store_true", help="Use fast stream-copy concat instead of smooth xfade transitions")
    parser.add_argument("--keep-temp", action="store_true", help="Keep heavy intermediate clips after rendering")
    parser.add_argument("--preview-only", action="store_true", help="Render fast 3-beat Hook preview before full 25m render")
    parser.add_argument("--no-ai-video", action="store_true", help="Skip LTX-Video I2V hook generation")
    parser.add_argument("--thumbnail", default=None, help="Output thumbnail JPG path")
    parser.add_argument("--output", default="output/final_documentary.mp4", help="Output file path")
    parser.add_argument("--work-dir", default=".workspace", help="Scratch/checkpoint directory")
    args = parser.parse_args()

    config = PipelineConfig(
        topic=args.topic,
        style=args.style,
        duration=args.duration,
        language=args.language,
        resolution=args.resolution,
        subtitle_style=args.subtitle_style,
        voice_engine=args.voice_engine,
        llm_mode=args.llm_mode,
        storyboard_file=args.storyboard_file,
        voice_bank_dir=args.voice_bank_dir,
        voice_ref_file=args.voice_ref,
        voice_ref_text=args.voice_ref_text,
        elevenlabs_voice_id=args.elevenlabs_voice_id,
        bgm_bank_dir=args.bgm_bank_dir,
        script_only=args.script_only,
        external_voice_audio=args.voice_audio,
        enable_xfade=(not args.no_xfade),
        auto_cleanup=(not args.keep_temp),
        enable_ai_video=(not args.no_ai_video),
        preview_only=args.preview_only,
        thumbnail_path=args.thumbnail,
        output_path=args.output,
        work_dir=args.work_dir,
        omnivoice_device=args.omnivoice_device,
    )

    pipeline = DocumentaryPipeline(config)
    result = pipeline.run()

    if not result["success"]:
        logger.error("Documentary production finished with QC failures.")
        sys.exit(1)


if __name__ == "__main__":
    main()
