"""
engine/assets/compositor.py - Multi-Layer Documentary Compositor
Turns flat still photos into Abhi Breakdown (Dhruv Rathee / Nitish Rajput) & Sahil Bloom
style multi-layer documentary edits inside every 3-6s clip:
  - Layer 1: Dark animated studio grid + soft blurred canvas + film grain + vignette
  - Layer 2: Floating editorial subject card / parallax crop (portrait head-safe bias)
             with optional `rembg` cutout support on Colab GPU
  - Layer 3: Animated mid-beat evidence/callout pill overlay (`date_badge` / `callout_text`)
             with slide-in + highlight bar timed dynamically at ~28%-90% of clip duration
  - Layer 4: Opening 0.22s camera punch + non-repeating directional Ken Burns motion
"""
import logging
import os
import subprocess
from typing import Optional

from engine.text.devanagari import (
    format_ass_timestamp,
    get_fonts_dir,
    normalize_devanagari,
)

logger = logging.getLogger("assets.compositor")


def _try_rembg_cutout(image_path: str, out_png: str) -> Optional[str]:
    """Optionally extract transparent foreground cutout when `rembg` is installed (GPU/Colab)."""
    try:
        from rembg import remove  # type: ignore
        with open(image_path, "rb") as f_in:
            raw = f_in.read()
        cut = remove(raw)
        if cut and len(cut) > 2000:
            with open(out_png, "wb") as f_out:
                f_out.write(cut)
            return out_png
    except Exception:
        pass
    return None


def _build_editorial_callout_ass(
    ass_path: str,
    dur: float,
    width: int,
    height: int,
    date_badge: str = "",
    callout_text: str = "",
) -> bool:
    """Build animated top/corner evidence badge + mid-beat callout pill via HarfBuzz-shaped ASS."""
    clean_badge = normalize_devanagari(date_badge).replace("{", "").replace("}", "").strip()[:36]
    clean_call = normalize_devanagari(callout_text).replace("{", "").replace("}", "").strip()[:48]
    if not clean_badge and not clean_call:
        return False

    is_portrait = height > width
    fs_badge = max(26, int(min(width, height) * 0.028))
    fs_call = max(30, int(min(width, height) * 0.032))
    mx = max(44, int(width * 0.045))
    my_top = max(72, int(height * 0.08)) if is_portrait else max(38, int(height * 0.045))

    lines = [
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0",
        f"PlayResX: {width}\nPlayResY: {height}\nScaledBorderAndShadow: yes\n",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: BadgePill,Baloo 2,{fs_badge},&H00FFFFFF,&H00FFFFFF,&H00000000,&HD80F172A,-1,0,0,0,100,100,0,0,4,12,0,7,{mx},{mx},{my_top},1",
        f"Style: CalloutPill,Baloo 2,{fs_call},&H000AD6FF,&H00FFFFFF,&H00000000,&HE0111827,-1,0,0,0,100,100,0,0,4,14,0,9,{mx},{mx},{my_top},1\n",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    if clean_badge:
        t_end = format_ass_timestamp(dur)
        # Subtle slide + fade in at top-left
        lines.append(
            f"Dialogue: 1,0:00:00.12,{t_end},BadgePill,,0,0,0,,{{\\fad(160,120)\\fscx92\\fscy92\\t(0,180,\\fscx100\\fscy100)}}{clean_badge}"
        )

    if clean_call and dur >= 2.2:
        # Animate callout banner in mid-clip (~28% to 92%) so visual updates inside the beat
        t_on = round(min(1.6, dur * 0.28), 2)
        t_off = round(max(t_on + 1.0, dur - 0.15), 2)
        lines.append(
            f"Dialogue: 2,{format_ass_timestamp(t_on)},{format_ass_timestamp(t_off)},CalloutPill,,0,0,0,,"
            f"{{\\fad(180,150)\\fscx85\\fscy85\\t(0,220,\\fscx104\\fscy104)\\t(220,380,\\fscx100\\fscy100)}}{clean_call}"
        )

    try:
        with open(ass_path, "w", encoding="utf-8-sig") as f:
            f.write("\n".join(lines) + "\n")
        return True
    except OSError:
        return False


class DocumentaryCompositor:
    """Multi-Layer Documentary Compositor (Studio Grid + Parallax Subject + Animated Callout)."""

    @staticmethod
    def render_layered_motion_clip(
        image_path: str,
        output_path: str,
        duration: float = 6.0,
        width: int = 1920,
        height: int = 1080,
        fps: int = 25,
        camera: str = "zoom_in",
        date_badge: str = "",
        callout_text: str = "",
        add_film_grain: bool = True,
        timeout: int = 110,
        img_w: int = 1920,
        img_h: int = 1080,
    ) -> Optional[str]:
        """Compose a rich multi-layer video clip with animated grid backdrop, parallax framing,
        optional rembg subject cutout, opening camera punch, and mid-beat evidence callout."""
        if not image_path or not os.path.exists(image_path):
            return None

        dur = max(1.0, float(duration))
        total_frames = max(25, int(round(dur * fps)))
        aspect = (img_w / img_h) if img_h > 0 else 1.77
        is_portrait_output = height > width
        use_framed_card = (aspect < 1.30 and not is_portrait_output) or (aspect > 1.35 and is_portrait_output)

        callout_ass = output_path + ".callout.ass"
        overlay_vf = ""
        if (date_badge or callout_text) and _build_editorial_callout_ass(
            callout_ass, dur, width, height, date_badge=date_badge, callout_text=callout_text
        ):
            fonts_dir = os.path.abspath(get_fonts_dir()).replace("\\", "/").replace(":", "\\:")
            esc_ass = os.path.abspath(callout_ass).replace("\\", "/").replace(":", "\\:")
            overlay_vf = f",ass='{esc_ass}':fontsdir='{fonts_dir}'"

        grain_vf = ",noise=alls=4:allf=t" if add_film_grain else ""
        grid_vf = ",drawgrid=w=64:h=64:t=1:c=white@0.05"
        cam = (camera or "zoom_in").strip().lower()

        # Optional GPU/Colab rembg cutout parallax (skipped fast when rembg not installed)
        cutout_png = output_path + ".cutout.png"
        has_cutout = (not use_framed_card) and bool(_try_rembg_cutout(image_path, cutout_png))

        if use_framed_card:
            # Multi-layer dark animated studio grid backdrop + parallax floating subject card with frame shadow
            fg_w = int(width * (0.90 if is_portrait_output else 0.76))
            fg_h = int(height * (0.62 if is_portrait_output else 0.84))
            bg_pan = f"iw/2-(iw/zoom/2)+18*sin(on/{max(10, total_frames // 2)})"
            filter_complex = (
                f"[0:v]split=2[bg_src][fg_src];"
                f"[bg_src]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},boxblur=26:4,eq=brightness=-0.24:saturation=0.72{grid_vf}[bg];"
                f"[fg_src]scale={fg_w}:{fg_h}:force_original_aspect_ratio=decrease,"
                f"pad=iw+12:ih+12:6:6:color=#E2E8F0@0.85[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)*0.46,"
                f"zoompan=z='min(1.09,1.02+0.07*(on/{total_frames}))':x='{bg_pan}':y='ih/2-(ih/zoom/2)':"
                f"d={total_frames}:s={width}x{height}:fps={fps},"
                f"vignette=PI/5:mode=backward{grain_vf}{overlay_vf},format=yuv420p[vout]"
            )
            cmd = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-loop", "1", "-t", f"{dur:.3f}", "-i", image_path,
                "-filter_complex", filter_complex,
                "-map", "[vout]",
                "-t", f"{dur:.3f}",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22",
                "-pix_fmt", "yuv420p", "-color_range", "tv",
                output_path,
            ]
        elif has_cutout:
            # 3D Subject Cutout Parallax over softly blurred + grid background
            filter_complex = (
                f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
                f"boxblur=16:3,eq=brightness=-0.16{grid_vf},"
                f"zoompan=z='min(1.06,1+0.06*(on/{total_frames}))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                f"d={total_frames}:s={width}x{height}:fps={fps}[bg];"
                f"[1:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"zoompan=z='min(1.13,1+0.13*(on/{total_frames}))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                f"d={total_frames}:s={width}x{height}:fps={fps}[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)/2,vignette=PI/5:mode=backward{grain_vf}{overlay_vf},format=yuv420p[vout]"
            )
            cmd = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-loop", "1", "-t", f"{dur:.3f}", "-i", image_path,
                "-loop", "1", "-t", f"{dur:.3f}", "-i", cutout_png,
                "-filter_complex", filter_complex,
                "-map", "[vout]",
                "-t", f"{dur:.3f}",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22",
                "-pix_fmt", "yuv420p", "-color_range", "tv",
                output_path,
            ]
        else:
            # Dynamic directional Ken Burns with 0.2s opening camera punch + subtle studio grid & upper portrait bias
            scale_w = min(3840, width * 2)
            scale_h = min(3840 if is_portrait_output else 2160, height * 2)
            punch_frames = max(4, int(round(0.22 * fps)))
            y_bias = "ih*0.42-(ih/zoom*0.42)"

            if cam in ("pull_out", "zoom_out"):
                z_expr = f"max(1.0,1.10-0.10*(on/{total_frames}))"
                x_expr = "iw/2-(iw/zoom/2)"
                y_expr = y_bias
            elif cam == "pan_left":
                z_expr = f"if(lt(on,{punch_frames}),1.0+0.09*(on/{punch_frames}),1.09)"
                x_expr = f"(iw-iw/zoom)*(1-on/{total_frames})"
                y_expr = y_bias
            elif cam == "pan_right":
                z_expr = f"if(lt(on,{punch_frames}),1.0+0.09*(on/{punch_frames}),1.09)"
                x_expr = f"(iw-iw/zoom)*(on/{total_frames})"
                y_expr = y_bias
            elif cam == "shake":
                z_expr = "1.08"
                x_expr = "iw/2-(iw/zoom/2)+7*sin(on*1.35)"
                y_expr = f"{y_bias}+5*cos(on*1.75)"
            elif cam == "static_focus":
                z_expr = f"min(1.03,1+0.03*(on/{total_frames}))"
                x_expr = "iw/2-(iw/zoom/2)"
                y_expr = y_bias
            else:
                z_expr = f"if(lt(on,{punch_frames}),1+0.04*(on/{punch_frames}),min(1.10,1.04+0.06*(on/{total_frames})))"
                x_expr = "iw/2-(iw/zoom/2)"
                y_expr = y_bias

            vf = (
                f"scale={scale_w}:{scale_h}:force_original_aspect_ratio=increase,"
                f"crop={scale_w}:{scale_h},"
                f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={total_frames}:s={width}x{height}:fps={fps},"
                f"drawgrid=w=96:h=96:t=1:c=white@0.035,"
                f"vignette=PI/5:mode=backward{grain_vf}{overlay_vf},format=yuv420p"
            )
            cmd = [
                "ffmpeg", "-y", "-loglevel", "error",
                "-i", image_path,
                "-vf", vf,
                "-t", f"{dur:.3f}",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "22",
                "-pix_fmt", "yuv420p", "-color_range", "tv",
                output_path,
            ]

        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            if res.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 5000:
                return output_path
            logger.warning(f"Layered compositor error for {image_path}: {res.stderr[-220:]}")
        except Exception as e:
            logger.warning(f"Layered compositor exception for {image_path}: {e}")
        finally:
            for tmp in (callout_ass, cutout_png):
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
        return None
