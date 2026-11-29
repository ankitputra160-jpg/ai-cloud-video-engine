"""
engine/voice/audio_cutter.py - Human-Voice Audio Splitter, Pause Injector & Silent-Gap Subtitle Locker
Accepts a single user-supplied .mp3/.wav narration file, detects natural breath pauses via FFmpeg
`silencedetect` (plus MMS-300M CTC forced alignment when CUDA GPU is active), cuts cleanly between
sentences without clipping words, inserts `-65dB` visual-only breathing gaps (`pause_after_sec`),
and locks subtitles strictly to `speech_end_sec` so captions disappear during pauses and resume
with the next spoken word while video + BGM + SFX keep playing seamlessly.
"""
import logging
import os
import re
import shutil
import subprocess
from typing import Any, Dict, List, Optional, Tuple

from engine.text.devanagari import normalize_devanagari
from engine.text.humanizer import strip_inline_tags
from engine.text.pronunciation import build_speak_show_alignment_spec
from engine.voice.aligner import ForcedAligner
from engine.voice.emotion_router import STANDARD_OUTPUT_SR, generate_room_tone_pcm, _write_stereo_float_frames

logger = logging.getLogger("voice.audio_cutter")


def probe_media_duration(path: str, fallback: float = 0.0) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        path,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        val = float(res.stdout.strip())
        return val if val > 0 else fallback
    except Exception:
        return fallback


def detect_silence_gaps(
    audio_path: str,
    noise_db: float = -35.0,
    min_silence_dur: float = 0.14,
) -> List[Tuple[float, float, float]]:
    """Return list of `(silence_start, silence_end, midpoint)` found via FFmpeg silencedetect."""
    cmd = [
        "ffmpeg", "-hide_banner", "-nostats",
        "-i", audio_path,
        "-af", f"silencedetect=noise={noise_db}dB:d={min_silence_dur:.2f}",
        "-f", "null", "-",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    gaps: List[Tuple[float, float, float]] = []
    cur_start: Optional[float] = None
    for line in (res.stderr or "").splitlines():
        m_st = re.search(r"silence_start:\s*([\d.]+)", line)
        if m_st:
            cur_start = float(m_st.group(1))
            continue
        m_en = re.search(r"silence_end:\s*([\d.]+)", line)
        if m_en and cur_start is not None:
            en = float(m_en.group(1))
            if en >= cur_start:
                gaps.append((cur_start, en, round((cur_start + en) * 0.5, 3)))
            cur_start = None
    return gaps


def isolate_vocals_demucs(audio_path: str, out_wav: str, work_dir: str) -> str:
    """Use Demucs HTDemucs to separate vocals from background music/noise.
    Returns `out_wav` path on success, or original `audio_path` if Demucs unavailable.
    """
    try:
        import torch
        from demucs.apply import apply_model
        from demucs.pretrained import get_model
        import torchaudio

        logger.info("🎙️ Demucs: isolating vocals from external narration audio...")
        model = get_model("htdemucs")
        model.eval()
        if torch.cuda.is_available():
            model.cuda()

        wav, sr = torchaudio.load(audio_path)
        if wav.shape[0] == 1:
            wav = wav.repeat(2, 1)  # mono → stereo for Demucs
        wav = wav.unsqueeze(0)  # [1, C, T]
        if torch.cuda.is_available():
            wav = wav.cuda()

        with torch.no_grad():
            sources = apply_model(model, wav, device="cuda" if torch.cuda.is_available() else "cpu", progress=False)

        # sources shape: [1, 4, C, T] — stems: drums, bass, other, vocals
        vocals_idx = model.sources.index("vocals")
        vocals = sources[0, vocals_idx].cpu()  # [C, T]
        vocals_mono = vocals.mean(dim=0, keepdim=True)  # → mono

        torchaudio.save(out_wav, vocals_mono, sr)
        logger.info(f"✅ Demucs vocal isolation done → {out_wav}")
        del model, wav, sources
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
        return out_wav
    except Exception as e:
        logger.warning(f"Demucs vocal isolation skipped (not installed or failed): {e}")
        return audio_path


def snap_cut_to_silence(
    target_t: float,
    gaps: List[Tuple[float, float, float]],
    min_t: float,
    max_t: float,
    tolerance: float = 0.65,
) -> float:
    """Snap a proportional split point to the nearest silent breath midpoint if within tolerance."""
    best_mid = target_t
    best_dist = tolerance + 1e-6
    for _, _, mid in gaps:
        if min_t + 0.15 < mid < max_t - 0.15:
            dist = abs(mid - target_t)
            if dist <= tolerance and dist < best_dist:
                best_dist = dist
                best_mid = mid
    return round(min(max(best_mid, min_t + 0.2), max_t - 0.2), 3)


def append_room_tone_silence(wav_path: str, silence_sec: float, out_wav: str, sr: int = STANDARD_OUTPUT_SR) -> bool:
    """Append subtle -65dB stereo room-tone silence after speech ends for clean visual-only hold."""
    if silence_sec <= 0.05:
        shutil.copy2(wav_path, out_wav)
        return os.path.exists(out_wav)
    gap_tmp = out_wav + ".gap.wav"
    frames = [(s, s) for s in generate_room_tone_pcm(silence_sec, sample_rate=sr)]
    _write_stereo_float_frames(gap_tmp, frames, sr=sr)

    cmd = [
        "ffmpeg", "-y", "-loglevel", "error",
        "-i", wav_path, "-i", gap_tmp,
        "-filter_complex", "[0:a][1:a]concat=n=2:v=0:a=1[aout]",
        "-map", "[aout]",
        "-ar", str(sr), "-ac", "2", "-c:a", "pcm_s16le",
        out_wav,
    ]
    res = subprocess.run(cmd, capture_output=True)
    if os.path.exists(gap_tmp):
        os.remove(gap_tmp)
    return res.returncode == 0 and os.path.exists(out_wav) and os.path.getsize(out_wav) > 2000


class ExternalAudioProcessor:
    """Splits & pause-adjusts a single external narration MP3/WAV across StoryboardManifest scenes."""

    def __init__(self, voice_dir: str, language: str = "hi", fps: int = 25):
        self.voice_dir = voice_dir
        self.language = language
        self.fps = fps
        os.makedirs(self.voice_dir, exist_ok=True)
        self._aligner = ForcedAligner()

    def process_external_audio(
        self,
        external_audio_path: str,
        manifest: Any,
        master_fn: Any = None,
    ) -> Any:
        """Split `external_audio_path` cleanly per scene, inject silent visual gaps, and sync subtitles strictly."""
        if not external_audio_path or not os.path.exists(external_audio_path):
            raise FileNotFoundError(f"External voice audio not found: {external_audio_path}")

        # Step 0: Demucs vocal isolation (remove music/noise from narration)
        demucs_wav = os.path.join(self.voice_dir, "demucs_vocals.wav")
        audio_path = isolate_vocals_demucs(external_audio_path, demucs_wav, self.voice_dir)

        total_dur = probe_media_duration(audio_path, fallback=0.0)
        if total_dur <= 0.4:
            raise ValueError(f"External voice audio is empty or unreadable: {external_audio_path}")

        n_scenes = len(manifest.scenes)
        if n_scenes == 0:
            return manifest

        # Ensure Speak/Show tokens exist on every scene
        for scene in manifest.scenes:
            clean_display = normalize_devanagari(scene.subtitle_text or scene.narration)
            scene.narration = clean_display
            scene.subtitle_text = clean_display
            if not getattr(scene, "speak_words", None) or not getattr(scene, "display_spans", None):
                if self.language == "hi":
                    spec = build_speak_show_alignment_spec(scene.tagged_narration or clean_display)
                    scene.speak_words = spec["speak_words"]
                    scene.display_spans = spec["display_spans"]
                else:
                    scene.speak_words = [w for w in strip_inline_tags(clean_display).split() if w]
                    scene.display_spans = [
                        {"span_id": f"span_{i+1}", "show": w, "speak_start_idx": i, "speak_end_idx": i}
                        for i, w in enumerate(scene.speak_words)
                    ]

        gaps = detect_silence_gaps(audio_path)
        cut_points = self._compute_scene_cut_points(audio_path, manifest.scenes, total_dur, gaps)

        for idx, scene in enumerate(manifest.scenes):
            c_start = cut_points[idx]
            c_end = cut_points[idx + 1]
            raw_clip_dur = max(0.4, c_end - c_start)

            slice_wav = os.path.join(self.voice_dir, f"ext_slice_{scene.scene_id}.wav")
            mastered_wav = os.path.join(self.voice_dir, f"voice_aligned_{scene.scene_id}.wav")
            fade_out_st = max(0.05, raw_clip_dur - 0.015)

            cmd = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-ss", f"{c_start:.3f}", "-t", f"{raw_clip_dur:.3f}",
                "-i", audio_path,
                "-af", f"afade=t=in:st=0:d=0.015,afade=t=out:st={fade_out_st:.3f}:d=0.015",
                "-ar", str(STANDARD_OUTPUT_SR), "-ac", "2", "-c:a", "pcm_s16le",
                slice_wav,
            ]
            subprocess.run(cmd, capture_output=True, check=True)

            if callable(master_fn):
                master_fn(slice_wav, mastered_wav)
                if os.path.exists(slice_wav):
                    os.remove(slice_wav)
            else:
                os.replace(slice_wav, mastered_wav)

            speech_end = round(probe_media_duration(mastered_wav, fallback=raw_clip_dur), 3)
            scene.speech_end_sec = speech_end

            # Inject trailing silent visual breath (voice cuts off cleanly, subtitles hide, video+BGM continue!)
            gap_sec = float(getattr(scene, "pause_after_sec", 0.0) or 0.0)
            if gap_sec >= 0.15:
                with_gap = mastered_wav + ".gap.wav"
                if append_room_tone_silence(mastered_wav, gap_sec, with_gap):
                    os.replace(with_gap, mastered_wav)

            total_scene_dur = probe_media_duration(mastered_wav, fallback=speech_end + gap_sec)
            frame_locked = round(max(1.0, round(total_scene_dur * self.fps) / self.fps), 3)
            scene.duration = frame_locked
            scene.voice_asset_path = mastered_wav

            # Align spoken words strictly within [0, speech_end] so captions STOP during the silent gap!
            speak_timings = self._aligner.align_speak_words(
                mastered_wav,
                scene.speak_words or scene.narration.split(),
                audio_duration=speech_end,
                language="hin" if self.language == "hi" else "eng",
            )
            if scene.display_spans and self.language == "hi":
                scene.word_timings = ForcedAligner.map_speak_timings_to_show_spans(
                    speak_timings,
                    scene.display_spans,
                    audio_duration=speech_end,
                )
            else:
                scene.word_timings = speak_timings

            self._rescale_beats(scene, frame_locked)

        self._aligner.unload()
        return manifest

    def _compute_scene_cut_points(
        self,
        audio_path: str,
        scenes: List[Any],
        total_dur: float,
        gaps: List[Tuple[float, float, float]],
    ) -> List[float]:
        """Compute monotonically increasing [0.0, t1, ..., total_dur] cut boundaries cleanly."""
        if len(scenes) == 1:
            return [0.0, round(total_dur, 3)]

        # Try full-file CTC forced alignment first when GPU MMS-300M is available
        if self._aligner.is_ctc_available():
            all_words: List[str] = []
            scene_word_counts: List[int] = []
            for s in scenes:
                w = list(getattr(s, "speak_words", None) or s.narration.split())
                scene_word_counts.append(len(w))
                all_words.extend(w)
            timings = self._aligner.align_speak_words(
                audio_path, all_words, total_dur, language="hin" if self.language == "hi" else "eng"
            )
            if len(timings) == len(all_words) and timings:
                cuts = [0.0]
                cursor_idx = 0
                for s_idx, cnt in enumerate(scene_word_counts[:-1]):
                    cursor_idx += max(1, cnt)
                    last_end = float(timings[min(len(timings) - 1, cursor_idx - 1)]["end"])
                    next_start = float(timings[min(len(timings) - 1, cursor_idx)]["start"])
                    target_cut = (last_end + next_start) * 0.5
                    cuts.append(snap_cut_to_silence(target_cut, gaps, cuts[-1], total_dur, tolerance=0.35))
                cuts.append(round(total_dur, 3))
                return cuts

        # CPU fallback: distribute duration proportionally by character weights, snapped to real silent breaths
        weights = [max(4, len(re.sub(r"\s+", "", s.narration))) for s in scenes]
        total_w = sum(weights) or len(scenes)
        cuts = [0.0]
        cum_w = 0
        for s_idx, wt in enumerate(weights[:-1]):
            cum_w += wt
            target_cut = total_dur * (cum_w / total_w)
            snapped = snap_cut_to_silence(target_cut, gaps, cuts[-1], total_dur, tolerance=0.8)
            cuts.append(snapped)
        cuts.append(round(total_dur, 3))
        return cuts

    @staticmethod
    def _rescale_beats(scene: Any, exact_dur: float) -> None:
        beats = getattr(scene, "visual_beats", None)
        if not beats:
            return
        old_sum = sum(float(b.get("duration", 0.0)) for b in beats) or exact_dur
        ratio = exact_dur / old_sum
        running = 0.0
        for idx, b in enumerate(beats):
            if idx == len(beats) - 1:
                b["duration"] = round(max(0.5, exact_dur - running), 3)
            else:
                d = round(max(0.5, float(b.get("duration", 3.5)) * ratio), 3)
                b["duration"] = d
                running += d
