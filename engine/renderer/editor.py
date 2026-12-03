"""
engine/renderer/editor.py - Stage F: Hardware NVENC / CPU Video Assembly & Devanagari ASS Subtitle Engine
Features:
  - Auto-detects `h264_nvenc` on Colab GPU (safe max 2 parallel workers) or `libx264` on CPU
  - Burns HarfBuzz-shaped `.ass` subtitles pointing at static `NotoSansDevanagari` TTF fonts
  - Frame-exact duration locking (`0.001s`) + Android/YouTube `-pix_fmt yuv420p -movflags +faststart`
  - Cleans intermediate temporary artifacts to protect cloud disk space
"""
import concurrent.futures
import logging
import os
from typing import List, Optional

from engine.config import PipelineConfig
from engine.renderer.ffmpeg_utils import detect_h264_encoder, safe_run_ffmpeg
from engine.storyboard import SceneDefinition, StoryboardManifest
from engine.text.devanagari import get_fonts_dir
from engine.voice.subtitles import SubtitleGenerator

logger = logging.getLogger("renderer.editor")


def _escape_ffmpeg_filter_path(path: str) -> str:
    """Escape file or directory paths safely for FFmpeg subtitles/ass filter expressions."""
    return os.path.abspath(path).replace("\\", "/").replace(":", "\\:").replace("'", "\\'")


class VideoEditor:
    def __init__(self, config: PipelineConfig):
        self.config = config
        self.rendered_dir = os.path.join(config.work_dir, "rendered_scenes")
        self.sub_dir = os.path.join(config.work_dir, "scene_subs")
        os.makedirs(self.rendered_dir, exist_ok=True)
        os.makedirs(self.sub_dir, exist_ok=True)
        self.encoder = detect_h264_encoder()

    def _process_single_scene(self, scene: SceneDefinition) -> Optional[str]:
        """Mux mastered audio and burn scene-level ASS subtitles cleanly in one pass."""
        scene_mp4 = os.path.join(self.rendered_dir, f"assembled_{scene.scene_id}.mp4")

        # Checkpoint skip if this scene was already rendered cleanly
        if os.path.exists(scene_mp4) and os.path.getsize(scene_mp4) > 10_000:
            return scene_mp4

        if not scene.video_asset_path or not os.path.exists(scene.video_asset_path):
            logger.error(f"Missing video asset for {scene.scene_id}")
            return None

        prof = self.config.profile
        studio_styles = {
            "glow_karaoke",
            "karaoke_word_highlight",
            "cinematic_clean_box",
            "bold_impact_pop",
            "yellow_documentary_classic",
            "minimal_lower_third",
            "ass_karaoke",
        }
        active_sub_style = getattr(scene, "subtitle_style", "") or self.config.subtitle_style
        if active_sub_style == "auto":
            active_sub_style = "karaoke_word_highlight"
        is_silent_card = (
            str(getattr(scene, "visual_type", "") or "").lower() == "chapter_card"
            or not (getattr(scene, "subtitle_text", "") or getattr(scene, "narration", "") or "").strip()
        )
        if is_silent_card:
            if self._render_scene_pass(
                video_path=scene.video_asset_path,
                audio_path=scene.voice_asset_path,
                output_path=scene_mp4,
                duration=scene.duration,
                ass_path=None,
            ) and os.path.exists(scene_mp4):
                return scene_mp4
            return None

        if self.config.burn_subtitles and active_sub_style in studio_styles:
            if SubtitleGenerator.render_glow_subtitled_scene(
                scene=scene,
                video_path=scene.video_asset_path,
                audio_path=scene.voice_asset_path,
                output_path=scene_mp4,
                width=prof.width,
                height=prof.height,
                fps=prof.fps,
                language=self.config.language,
                crf=prof.crf,
                encoder=self.encoder,
                style_mode=active_sub_style,
            ):
                if os.path.exists(scene_mp4):
                    return scene_mp4

        ass_path: Optional[str] = None
        if self.config.burn_subtitles and self.config.subtitle_style != "srt_classic":
            ass_path = os.path.join(self.sub_dir, f"{scene.scene_id}.ass")
            SubtitleGenerator.generate_scene_ass(
                scene,
                ass_path,
                language=self.config.language,
                width=prof.width,
                height=prof.height,
                style_mode=self.config.subtitle_style,
            )

        success = self._render_scene_pass(
            video_path=scene.video_asset_path,
            audio_path=scene.voice_asset_path,
            output_path=scene_mp4,
            duration=scene.duration,
            ass_path=ass_path,
        )

        if not success and ass_path:
            logger.warning(f"[{scene.scene_id}] Retrying scene mux without ASS filter...")
            success = self._render_scene_pass(
                video_path=scene.video_asset_path,
                audio_path=scene.voice_asset_path,
                output_path=scene_mp4,
                duration=scene.duration,
                ass_path=None,
            )

        if success and os.path.exists(scene_mp4):
            return scene_mp4
        return None

    def assemble_documentary(self, manifest: StoryboardManifest, srt_path: Optional[str] = None) -> Optional[str]:
        """Assemble scenes (max 2 NVENC GPU workers or 4 CPU workers), concat, and faststart package."""
        logger.info(f"Assembling documentary: {len(manifest.scenes)} scenes (Encoder: {self.encoder})...")
        # Limit concurrent NVENC sessions to 2 so Colab T4/L4 never exhausts GPU encoder limits
        max_workers = 2 if self.encoder == "h264_nvenc" else min(4, max(1, (os.cpu_count() or 2)))

        assembled_map = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
            future_to_idx = {
                pool.submit(self._process_single_scene, scene): idx
                for idx, scene in enumerate(manifest.scenes)
            }
            for future in concurrent.futures.as_completed(future_to_idx):
                idx = future_to_idx[future]
                res_path = future.result()
                if not res_path:
                    logger.error(f"Failed to assemble scene index {idx}")
                    return None
                assembled_map[idx] = res_path

        assembled_scenes = [assembled_map[i] for i in range(len(manifest.scenes))]

        final_output = self.config.output_path
        os.makedirs(os.path.dirname(final_output) or ".", exist_ok=True)

        if self.config.burn_subtitles and self.config.subtitle_style == "srt_classic" and srt_path and os.path.exists(srt_path):
            temp_concat = os.path.join(self.config.work_dir, "raw_concatenated.mp4")
            if not self._concat_scenes_copy(assembled_scenes, temp_concat):
                return None
            self._burn_srt_and_package(temp_concat, srt_path, final_output)
            if os.path.exists(temp_concat):
                try:
                    os.remove(temp_concat)
                except OSError:
                    pass
        else:
            use_xfade = bool(getattr(self.config, "enable_xfade", True)) and len(assembled_scenes) >= 2
            if use_xfade and self._concat_scenes_xfade(assembled_scenes, manifest.scenes, final_output, faststart=True):
                pass
            elif not self._concat_scenes_copy(assembled_scenes, final_output, faststart=True):
                return None

        if os.path.exists(final_output) and os.path.getsize(final_output) > 10000:
            logger.info(f"🎉 Final documentary ready: {final_output} ({os.path.getsize(final_output)//1024} KB)")
            return final_output

        return None

    def _video_codec_args(self, crf: int) -> List[str]:
        if self.encoder == "h264_nvenc":
            return ["-c:v", "h264_nvenc", "-preset", "p4", "-cq", str(crf), "-pix_fmt", "yuv420p", "-color_range", "tv"]
        return ["-c:v", "libx264", "-preset", "fast", "-crf", str(crf), "-pix_fmt", "yuv420p", "-color_range", "tv"]

    def _render_scene_pass(
        self,
        video_path: str,
        audio_path: Optional[str],
        output_path: str,
        duration: float,
        ass_path: Optional[str] = None,
    ) -> bool:
        prof = self.config.profile
        cmd = ["ffmpeg", "-y", "-i", video_path]

        if audio_path and os.path.exists(audio_path):
            cmd.extend(["-i", audio_path, "-map", "0:v:0", "-map", "1:a:0"])
        else:
            cmd.extend([
                "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                "-map", "0:v:0", "-map", "1:a:0",
            ])

        if ass_path and os.path.exists(ass_path):
            esc_ass = _escape_ffmpeg_filter_path(ass_path)
            fonts_dir = get_fonts_dir()
            if os.path.isdir(fonts_dir):
                esc_fonts = _escape_ffmpeg_filter_path(fonts_dir)
                vf_str = f"ass='{esc_ass}':fontsdir='{esc_fonts}',format=yuv420p"
            else:
                vf_str = f"ass='{esc_ass}',format=yuv420p"
            cmd.extend(["-vf", vf_str])
            cmd.extend(self._video_codec_args(prof.crf))
        else:
            cmd.extend(["-c:v", "copy"])

        cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2", "-t", f"{duration:.3f}", output_path])
        ok = safe_run_ffmpeg(cmd, f"Scene render {os.path.basename(output_path)}", timeout=180)
        if not ok and self.encoder == "h264_nvenc":
            # Automatic fallback to CPU libx264 if NVENC rejected a specific filter frame
            self.encoder = "libx264"
            return self._render_scene_pass(video_path, audio_path, output_path, duration, ass_path)
        return ok

    def _concat_scenes_xfade(
        self,
        scene_files: List[str],
        scenes: List[SceneDefinition],
        output_path: str,
        faststart: bool = True,
        td: float = 0.20,
    ) -> bool:
        """Zero-drift visual xfade & true hard-cut assembly (chunked automatically for >16 scenes)."""
        if len(scene_files) < 2 or len(scene_files) != len(scenes):
            return False
        if any(float(getattr(s, "duration", 0.0)) < 1.2 for s in scenes):
            return False

        # For long documentaries (>16 scenes), render in chunked xfade batches to prevent OOM
        max_chunk = 16
        if len(scene_files) > max_chunk:
            chunk_files: List[str] = []
            chunk_dir = os.path.join(self.config.work_dir, "xfade_chunks")
            os.makedirs(chunk_dir, exist_ok=True)
            for idx_start in range(0, len(scene_files), max_chunk):
                sub_files = scene_files[idx_start:idx_start + max_chunk]
                sub_scenes = scenes[idx_start:idx_start + max_chunk]
                c_out = os.path.join(chunk_dir, f"chunk_{idx_start:04d}.mp4")
                if len(sub_files) == 1:
                    chunk_files.append(sub_files[0])
                elif self._concat_scenes_xfade_batch(sub_files, sub_scenes, c_out, faststart=False, td=td):
                    chunk_files.append(c_out)
                else:
                    for cf in chunk_files:
                        if chunk_dir in cf and os.path.exists(cf):
                            os.remove(cf)
                    return False

            ok_final = self._concat_scenes_copy(chunk_files, output_path, faststart=faststart)
            for cf in chunk_files:
                if chunk_dir in cf and os.path.exists(cf):
                    try:
                        os.remove(cf)
                    except OSError:
                        pass
            return ok_final

        return self._concat_scenes_xfade_batch(scene_files, scenes, output_path, faststart=faststart, td=td)

    def _concat_scenes_xfade_batch(
        self,
        scene_files: List[str],
        scenes: List[SceneDefinition],
        output_path: str,
        faststart: bool = True,
        td: float = 0.20,
    ) -> bool:
        """Concatenate one batch (<=16 scenes) preserving exact duration & true hard cuts for `cut`."""
        xfade_map = {
            "fade": "fade",
            "dissolve": "dissolve",
            "crossfade": "dissolve",
            "flash": "fadewhite",
            "whip": "smoothleft",
            "wipeleft": "wipeleft",
            "slideup": "slideup",
            "smoothleft": "smoothleft",
        }

        cmd = ["ffmpeg", "-y", "-loglevel", "error"]
        for sf in scene_files:
            cmd.extend(["-i", sf])

        fc_parts: List[str] = []
        n = len(scene_files)
        for i in range(n):
            tr_raw = str(getattr(scenes[i], "transition", "cut") or "cut").strip().lower()
            if i < n - 1 and tr_raw != "cut":
                fc_parts.append(f"[{i}:v]tpad=stop_mode=clone:stop_duration={td:.2f},setpts=PTS-STARTPTS[vp{i}]")
            else:
                fc_parts.append(f"[{i}:v]setpts=PTS-STARTPTS[vp{i}]")

        offset = float(scenes[0].duration)
        prev_v = "vp0"
        for i in range(1, n):
            tr_raw = str(getattr(scenes[i - 1], "transition", "cut") or "cut").strip().lower()
            out_lbl = "vout" if i == n - 1 else f"vx{i}"
            if tr_raw == "cut":
                fc_parts.append(f"[{prev_v}][vp{i}]concat=n=2:v=1:a=0[{out_lbl}]")
            else:
                tr_name = xfade_map.get(tr_raw, "dissolve")
                fc_parts.append(
                    f"[{prev_v}][vp{i}]xfade=transition={tr_name}:duration={td:.2f}:offset={offset:.3f}[{out_lbl}]"
                )
            prev_v = out_lbl
            offset += float(scenes[i].duration)

        a_inputs = "".join(f"[{i}:a]" for i in range(n))
        fc_parts.append(f"{a_inputs}concat=n={n}:v=0:a=1[aout]")

        cmd.extend(["-filter_complex", ";".join(fc_parts), "-map", "[vout]", "-map", "[aout]"])
        cmd.extend(self._video_codec_args(self.config.profile.crf))
        cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2"])
        if faststart:
            cmd.extend(["-movflags", "+faststart"])
        cmd.append(output_path)

        ok = safe_run_ffmpeg(cmd, f"Zero-drift xfade transitions ({n} scenes)", timeout=420)
        if not ok and self.encoder == "h264_nvenc":
            self.encoder = "libx264"
            return self._concat_scenes_xfade_batch(scene_files, scenes, output_path, faststart=faststart, td=td)
        return ok

    def _concat_scenes_copy(self, scene_files: List[str], output_path: str, faststart: bool = False) -> bool:
        concat_txt = os.path.join(self.config.work_dir, "concat_manifest.txt")
        with open(concat_txt, "w", encoding="utf-8") as f:
            for s in scene_files:
                abs_p = os.path.abspath(s).replace("'", "'\\''")
                f.write(f"file '{abs_p}'\n")

        cmd = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_txt, "-c", "copy"]
        if faststart:
            cmd.extend(["-movflags", "+faststart"])
        cmd.append(output_path)

        ok = safe_run_ffmpeg(cmd, "Concatenating scenes (stream copy)", timeout=300)
        if ok:
            return True

        cmd_reenc = [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_txt,
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", str(self.config.profile.crf),
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", output_path,
        ]
        return safe_run_ffmpeg(cmd_reenc, "Concatenating scenes (fallback re-encode)", timeout=900)

    def _burn_srt_and_package(self, input_video: str, srt_path: str, output_path: str) -> bool:
        escaped_srt = _escape_ffmpeg_filter_path(srt_path)
        font_name = "Noto Sans Devanagari" if self.config.language == "hi" else "Arial"
        fonts_dir = get_fonts_dir()
        fonts_opt = f":fontsdir='{_escape_ffmpeg_filter_path(fonts_dir)}'" if os.path.isdir(fonts_dir) else ""

        subtitle_filter = (
            f"subtitles='{escaped_srt}'{fonts_opt}:force_style="
            f"'FontName={font_name},FontSize=20,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
            f"BorderStyle=4,BackColour=&HCC0F172A,Outline=1.5,Shadow=0,Alignment=2,MarginV=36'"
        )

        cmd = ["ffmpeg", "-y", "-i", input_video, "-vf", subtitle_filter]
        cmd.extend(self._video_codec_args(self.config.profile.crf))
        cmd.extend(["-c:a", "copy", "-movflags", "+faststart", output_path])
        if safe_run_ffmpeg(cmd, "Burning Devanagari SRT subtitles", timeout=900):
            return True
        return self._package_faststart(input_video, output_path)

    def _package_faststart(self, input_video: str, output_path: str) -> bool:
        cmd = ["ffmpeg", "-y", "-i", input_video, "-c", "copy", "-movflags", "+faststart", output_path]
        return safe_run_ffmpeg(cmd, "Packaging faststart MP4")
