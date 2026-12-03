"""
engine/audio/sfx.py - Context-Aware & Dynamic CC0 Situational Foley Sound Engine
Supports:
  1. Dynamic CC0 SFX lookup from Wikimedia Commons Audio / Internet Archive for any open-ended `sfx_query`
     (e.g., 'court gavel hit', 'leaves rustling wind', 'pen writing on paper', 'crowd murmuring'),
     trimmed & loudness-normalized via FFmpeg to 1.0-3.0s WAV and cached locally.
  2. Graceful instant fallback to the 7 bundled Foley WAVs in `assets/sfx/` when offline or unmatched.
"""
import hashlib
import logging
import math
import os
import random
import re
import struct
import subprocess
import tempfile
import wave
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger("audio.sfx")
SAMPLE_RATE = 44100

_USER_AGENT = "AICloudVideoEngine/6.5 (https://github.com/ankitputra160-jpg/ai-cloud-video-engine)"


def get_sfx_dir() -> str:
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    return os.path.join(repo_root, "assets", "sfx")


def get_sfx_cache_dir(cache_dir: Optional[str] = None) -> str:
    base = cache_dir or os.path.join(tempfile.gettempdir(), "ai_doc_sfx_cache")
    os.makedirs(base, exist_ok=True)
    return base


def _sfx_cache_path(sfx_query: str, cache_dir: Optional[str] = None) -> str:
    norm = re.sub(r"\s+", " ", (sfx_query or "").strip().lower())
    slug = re.sub(r"[^a-z0-9]+", "_", norm).strip("_")[:28] or "sfx"
    h = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:10]
    return os.path.join(get_sfx_cache_dir(cache_dir), f"dyn_{slug}_{h}.wav")


def search_cc0_sfx_url(query: str, timeout: int = 8) -> Optional[str]:
    """Search Wikimedia Commons Audio & Internet Archive for a clean CC0/public-domain SFX URL."""
    q = (query or "").strip()
    if not q:
        return None

    headers = {"User-Agent": _USER_AGENT}

    # 1. Wikimedia Commons Audio Search (`filetype:audio` in File: namespace 6)
    try:
        resp = requests.get(
            "https://commons.wikimedia.org/w/api.php",
            params={
                "action": "query",
                "format": "json",
                "generator": "search",
                "gsrnamespace": 6,
                "gsrlimit": 8,
                "gsrsearch": f"{q} filetype:audio",
                "prop": "imageinfo",
                "iiprop": "url|mime|size",
            },
            headers=headers,
            timeout=timeout,
        )
        if resp.status_code == 200:
            pages = (resp.json().get("query") or {}).get("pages") or {}
            for _, page in pages.items():
                infos = page.get("imageinfo") or []
                for info in infos:
                    mime = str(info.get("mime") or "").lower()
                    url = str(info.get("url") or "")
                    size = int(info.get("size") or 0)
                    if url and ("audio" in mime or "ogg" in mime) and 1000 < size <= 8_000_000:
                        return url
    except Exception as e:
        logger.debug(f"Wikimedia audio search skipped ({q}): {e}")

    # 2. Internet Archive CC0 / Public Domain audio search
    try:
        ia_resp = requests.get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": f'({q}) AND mediatype:audio AND (licenseurl:*zero* OR licenseurl:*publicdomain* OR collection:soundeffects)',
                "fl[]": "identifier",
                "rows": 3,
                "output": "json",
            },
            headers=headers,
            timeout=timeout,
        )
        if ia_resp.status_code == 200:
            docs = ((ia_resp.json().get("response") or {}).get("docs")) or []
            for doc in docs:
                ident = str(doc.get("identifier") or "").strip()
                if not ident:
                    continue
                meta_r = requests.get(f"https://archive.org/metadata/{ident}/files", headers=headers, timeout=timeout)
                if meta_r.status_code != 200:
                    continue
                files = meta_r.json().get("result") or []
                for f_item in files:
                    fname = str(f_item.get("name") or "")
                    if fname.lower().endswith((".wav", ".mp3", ".ogg", ".oga")):
                        return f"https://archive.org/download/{ident}/{fname}"
    except Exception as e:
        logger.debug(f"Internet Archive audio search skipped ({q}): {e}")

    return None


def fetch_dynamic_sfx(
    sfx_query: str,
    cache_dir: Optional[str] = None,
    timeout: int = 8,
    max_sec: float = 2.6,
    allow_network: bool = True,
) -> Optional[str]:
    """Resolve, download, trim (1.0-3.0s) & normalize a dynamic CC0 SFX clip cleanly with local cache."""
    q = (sfx_query or "").strip()
    if not q:
        return None

    cached_wav = _sfx_cache_path(q, cache_dir=cache_dir)
    if os.path.exists(cached_wav) and os.path.getsize(cached_wav) > 1000:
        return cached_wav

    if not allow_network:
        return None

    audio_url = search_cc0_sfx_url(q, timeout=timeout)
    if not audio_url:
        return None

    raw_tmp = cached_wav + ".raw"
    clip_sec = max(1.0, min(3.0, float(max_sec)))
    try:
        r = requests.get(audio_url, headers={"User-Agent": _USER_AGENT}, timeout=timeout, stream=True)
        if r.status_code >= 400:
            return None
        with open(raw_tmp, "wb") as f:
            total = 0
            for chunk in r.iter_content(chunk_size=16384):
                if not chunk:
                    continue
                f.write(chunk)
                total += len(chunk)
                if total > 8_000_000:
                    break

        if not os.path.exists(raw_tmp) or os.path.getsize(raw_tmp) < 512:
            return None

        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", raw_tmp,
            "-t", f"{clip_sec:.2f}",
            "-af", "loudnorm=I=-18:TP=-2:LRA=7,aresample=44100",
            "-ac", "2", "-ar", str(SAMPLE_RATE), "-sample_fmt", "s16",
            cached_wav,
        ]
        res = subprocess.run(cmd, capture_output=True, timeout=max(10, timeout + 8))
        if res.returncode == 0 and os.path.exists(cached_wav) and os.path.getsize(cached_wav) > 1000:
            logger.info(f"Dynamic CC0 SFX ready ({q}): {cached_wav}")
            return cached_wav
    except Exception as e:
        logger.debug(f"Dynamic SFX download/trim failed ({q}): {e}")
    finally:
        if os.path.exists(raw_tmp):
            try:
                os.remove(raw_tmp)
            except OSError:
                pass
    return None


def resolve_sfx_clip(
    tag: str,
    sfx_query: str = "",
    cache_dir: Optional[str] = None,
    allow_network: bool = True,
    timeout: int = 6,
) -> Optional[str]:
    """Resolve dynamic situational CC0 SFX first (when sfx_query given), else map cleanly to bundled Foley WAV."""
    low = (tag or "").lower()
    is_chapter_tw = ("typewriter" in low or "chapter_card" in low)
    if sfx_query and not is_chapter_tw:
        dyn = fetch_dynamic_sfx(
            sfx_query,
            cache_dir=cache_dir,
            timeout=timeout,
            allow_network=allow_network,
        )
        if dyn and os.path.exists(dyn):
            return dyn

    sfx_dir = get_sfx_dir()
    mapping = [
        (("typewriter", "typing", "chapter_card", "keys"), "typewriter.wav"),
        (("news", "paper", "rustle"), "paper_rustle.wav"),
        (("marker", "highlight", "stroke"), "marker_stroke.wav"),
        (("pop", "stat", "map", "click_tool", "precision"), "subtle_pop.wav"),
        (("camera", "quote", "shutter", "photo"), "camera_click.wav"),
        (("hit", "bass", "rumble", "hook", "hero", "intense", "epic"), "deep_sub_hit.wav"),
        (("whoosh", "wind", "ambient", "soft"), "soft_whoosh.wav"),
    ]
    for keys, fname in mapping:
        if any(k in low for k in keys):
            path = os.path.join(sfx_dir, fname)
            if os.path.exists(path):
                return path
    default_path = os.path.join(sfx_dir, "soft_whoosh.wav")
    return default_path if os.path.exists(default_path) else None


class SoundEffectsEngine:
    @staticmethod
    def generate_sfx(
        tag: str,
        duration: float,
        output_path: str,
        visual_beats: Optional[List[Dict[str, Any]]] = None,
        sfx_query: str = "",
        sfx_cache_dir: Optional[str] = None,
        allow_network: bool = True,
    ) -> str:
        """Build scene-length stereo 44.1kHz SFX track aligned to scene start & visual sub-beat transitions."""
        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        dur = max(1.0, float(duration))

        low_tag = (tag or "").lower()
        first_beat_vtype = str(visual_beats[0].get("visual_type", "")).lower() if visual_beats else ""
        is_typewriter = ("typewriter" in low_tag or "typing" in low_tag or first_beat_vtype == "chapter_card")
        if is_typewriter:
            tw_wav = os.path.join(get_sfx_dir(), "typewriter.wav")
            if os.path.exists(tw_wav) and SoundEffectsEngine._assemble_foley_events([(0.05, tw_wav, 0.85)], dur, output_path):
                return output_path
            return SoundEffectsEngine._generate_typewriter_sfx(dur, output_path)

        events: List[tuple] = []
        primary_query = sfx_query or (str(visual_beats[0].get("sfx_query") or "") if visual_beats else "")
        primary_clip = resolve_sfx_clip(
            tag,
            sfx_query=primary_query,
            cache_dir=sfx_cache_dir,
            allow_network=allow_network,
        )
        if primary_clip:
            events.append((0.02, primary_clip, 0.85))
            if "paper_rustle" in primary_clip or "news_card" in first_beat_vtype:
                if "paper_rustle" not in primary_clip:
                    pr_clip = resolve_sfx_clip("paper_rustle", allow_network=False)
                    if pr_clip:
                        events.append((0.03, pr_clip, 0.78))
                marker_clip = resolve_sfx_clip("marker_stroke", allow_network=False)
                if marker_clip:
                    events.append((0.45, marker_clip, 0.75))

        if visual_beats and len(visual_beats) > 1:
            cursor = float(visual_beats[0].get("duration", 4.0))
            for beat in visual_beats[1:]:
                b_clip = resolve_sfx_clip(
                    str(beat.get("sfx_tag") or beat.get("visual_type") or "soft_whoosh"),
                    sfx_query=str(beat.get("sfx_query") or ""),
                    cache_dir=sfx_cache_dir,
                    allow_network=allow_network,
                )
                if b_clip and cursor < dur - 0.35:
                    events.append((cursor, b_clip, 0.72))
                    if "news_card" in str(beat.get("visual_type", "")):
                        m_clip = resolve_sfx_clip("marker_stroke", allow_network=False)
                        if m_clip and (cursor + 0.45) < dur - 0.3:
                            events.append((cursor + 0.45, m_clip, 0.65))
                cursor += float(beat.get("duration", 4.0))

        if events and SoundEffectsEngine._assemble_foley_events(events, dur, output_path):
            return output_path

        return SoundEffectsEngine._generate_fallback_sfx(tag, dur, output_path)

    @staticmethod
    def _assemble_foley_events(events: List[tuple], duration: float, output_path: str) -> bool:
        """Overlay triggered Foley WAVs onto clean silent stereo buffer at exact beat timestamps."""
        total_frames = max(SAMPLE_RATE, int(round(duration * SAMPLE_RATE)))
        left = [0.0] * total_frames
        right = [0.0] * total_frames

        for start_s, wav_path, gain in events:
            try:
                with wave.open(wav_path, "rb") as w:
                    ch = w.getnchannels()
                    raw = w.readframes(w.getnframes())
                n_vals = len(raw) // 2
                ints = struct.unpack(f"<{n_vals}h", raw[:n_vals * 2])
                offset = max(0, int(round(start_s * SAMPLE_RATE)))
                if ch == 2:
                    n_src = len(ints) // 2
                    for k in range(n_src):
                        dst = offset + k
                        if dst >= total_frames:
                            break
                        left[dst] += (ints[2 * k] / 32768.0) * gain
                        right[dst] += (ints[2 * k + 1] / 32768.0) * gain
                else:
                    for k, val in enumerate(ints):
                        dst = offset + k
                        if dst >= total_frames:
                            break
                        s = (val / 32768.0) * gain
                        left[dst] += s
                        right[dst] += s
            except Exception as e:
                logger.debug(f"Foley clip load skipped ({wav_path}): {e}")

        buf = bytearray()
        for l_v, r_v in zip(left, right):
            lv = int(max(-32767, min(32767, l_v * 32767.0)))
            rv = int(max(-32767, min(32767, r_v * 32767.0)))
            buf.extend(struct.pack("<hh", lv, rv))

        with wave.open(output_path, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(bytes(buf))
        return os.path.exists(output_path) and os.path.getsize(output_path) > 1000

    @staticmethod
    def _generate_fallback_sfx(tag: str, dur: float, output_path: str) -> str:
        num_samples = int(SAMPLE_RATE * dur)
        samples = [0.0] * num_samples
        p = 0.0
        for i in range(min(num_samples, int(SAMPLE_RATE * 1.2))):
            w = random.uniform(-1, 1)
            p = p * 0.96 + w * 0.04
            env = math.sin(math.pi * i / min(num_samples, int(SAMPLE_RATE * 1.2))) ** 1.5
            samples[i] = p * 0.25 * env

        with wave.open(output_path, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            raw_bytes = bytearray()
            for s in samples:
                val = int(max(-32767, min(32767, s * 32767)))
                packed = struct.pack("<h", val)
                raw_bytes.extend(packed)
                raw_bytes.extend(packed)
            w.writeframes(raw_bytes)
        return output_path

    @staticmethod
    def _generate_typewriter_sfx(dur: float, output_path: str) -> str:
        """Synthesize crisp mechanical typewriter keystroke bursts for silent chapter cards."""
        total_frames = max(SAMPLE_RATE, int(round(dur * SAMPLE_RATE)))
        samples = [0.0] * total_frames
        active_window = min(dur - 0.25, 1.8)
        n_clicks = max(6, int(active_window / 0.11))
        rng = random.Random(2026)

        for k in range(n_clicks):
            click_t = 0.08 + k * (active_window / max(1, n_clicks)) + rng.uniform(-0.015, 0.015)
            idx0 = max(0, int(click_t * SAMPLE_RATE))
            click_len = int(0.022 * SAMPLE_RATE)
            freq = 2400.0 + rng.uniform(-350.0, 500.0)
            for j in range(click_len):
                if idx0 + j >= total_frames:
                    break
                env = math.exp(-j / (0.004 * SAMPLE_RATE))
                sig = (math.sin(2.0 * math.pi * freq * (j / SAMPLE_RATE)) * 0.55 + rng.uniform(-0.45, 0.45)) * env * 0.32
                samples[idx0 + j] += sig

        with wave.open(output_path, "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            raw_bytes = bytearray()
            for s in samples:
                val = int(max(-32767, min(32767, s * 32767)))
                packed = struct.pack("<h", val)
                raw_bytes.extend(packed)
                raw_bytes.extend(packed)
            w.writeframes(raw_bytes)
        return output_path
