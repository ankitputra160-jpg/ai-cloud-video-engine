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


LAYOUT_THEME_STYLES = {
    "dark_navy": {
        "frame_border": "#38BDF8@0.88",
        "frame_outer": "#0F172A@0.95",
        "bg_grade": "boxblur=26:4,eq=brightness=-0.26:saturation=0.72",
        "grid_vf": ",drawgrid=w=64:h=64:t=1:c=#38BDF8@0.09",
        "badge_back": "&HD80F172A",
        "callout_primary": "&H000AD6FF",
        "callout_back": "&HE00F172A",
    },
    "warm_paper": {
        "frame_border": "#F5E6CA@0.95",
        "frame_outer": "#451A03@0.92",
        "bg_grade": "boxblur=24:4,eq=brightness=-0.12:saturation=0.58,colorbalance=rs=0.08:gs=0.03:bs=-0.08",
        "grid_vf": ",drawgrid=w=72:h=72:t=1:c=#F5E6CA@0.08",
        "badge_back": "&HD82C1810",
        "callout_primary": "&H00FBBF24",
        "callout_back": "&HE029160C",
    },
    "charcoal_grid": {
        "frame_border": "#F59E0B@0.85",
        "frame_outer": "#18181B@0.95",
        "bg_grade": "boxblur=28:4,eq=brightness=-0.30:saturation=0.45",
        "grid_vf": ",drawgrid=w=48:h=48:t=1:c=white@0.07",
        "badge_back": "&HD818181B",
        "callout_primary": "&H0034D399",
        "callout_back": "&HE018181B",
    },
}


def _build_editorial_callout_ass(
    ass_path: str,
    dur: float,
    width: int,
    height: int,
    date_badge: str = "",
    callout_text: str = "",
    layout_theme: str = "dark_navy",
    sub_topic_title: str = "",
) -> bool:
    """Build animated top/corner sub-topic pill + evidence badge + mid-beat callout pill via HarfBuzz ASS."""
    clean_sub = normalize_devanagari(sub_topic_title).replace("{", "").replace("}", "").strip()[:48]
    clean_badge = normalize_devanagari(date_badge).replace("{", "").replace("}", "").strip()[:36]
    clean_call = normalize_devanagari(callout_text).replace("{", "").replace("}", "").strip()[:48]
    if not clean_sub and not clean_badge and not clean_call:
        return False

    theme_cfg = LAYOUT_THEME_STYLES.get((layout_theme or "dark_navy").lower(), LAYOUT_THEME_STYLES["dark_navy"])
    is_portrait = height > width
    fs_sub = max(24, int(min(width, height) * 0.025))
    fs_badge = max(26, int(min(width, height) * 0.028))
    fs_call = max(30, int(min(width, height) * 0.032))
    mx = max(44, int(width * 0.045))
    my_top = max(72, int(height * 0.08)) if is_portrait else max(38, int(height * 0.045))
    badge_my = my_top + (fs_sub + 28 if clean_sub else 0)

    lines = [
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 0",
        f"PlayResX: {width}\nPlayResY: {height}\nScaledBorderAndShadow: yes\n",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: SubTopicPill,Baloo 2,{fs_sub},&H00F8FAFC,&H00FFFFFF,&H00000000,&HC80F172A,-1,0,0,0,100,100,0,0,4,12,0,7,{mx},{mx},{my_top},1",
        f"Style: BadgePill,Baloo 2,{fs_badge},&H00FFFFFF,&H00FFFFFF,&H00000000,{theme_cfg['badge_back']},-1,0,0,0,100,100,0,0,4,12,0,7,{mx},{mx},{badge_my},1",
        f"Style: CalloutPill,Baloo 2,{fs_call},{theme_cfg['callout_primary']},&H00FFFFFF,&H00000000,{theme_cfg['callout_back']},-1,0,0,0,100,100,0,0,4,14,0,9,{mx},{mx},{my_top},1\n",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]

    if clean_sub:
        t_sub_end = format_ass_timestamp(min(dur, max(2.2, dur * 0.85)))
        lines.append(
            f"Dialogue: 2,0:00:00.10,{t_sub_end},SubTopicPill,,0,0,0,,{{\\fad(180,200)}}▸ {clean_sub}"
        )

    if clean_badge:
        t_end = format_ass_timestamp(dur)
        # Subtle slide + fade in at top-left
        lines.append(
            f"Dialogue: 1,0:00:00.12,{t_end},BadgePill,,0,0,0,,{{\\fad(160,120)\\fscx92\\fscy92\\t(0,180,\\fscx100\\fscy100)}}{clean_badge}"
        )

    if clean_call and dur >= 1.5:
        # Animate callout banner in mid-clip (~24% to 92%) so visual updates inside the beat
        t_on = round(min(1.4, dur * 0.24), 2)
        t_off = round(max(t_on + 0.85, dur - 0.15), 2)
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
        layout_theme: str = "dark_navy",
        sub_topic_title: str = "",
        add_film_grain: bool = True,
        timeout: int = 110,
        img_w: int = 1920,
        img_h: int = 1080,
    ) -> Optional[str]:
        """Compose a rich multi-layer video clip with animated theme grid backdrop, parallax framing,
        optional rembg subject cutout, opening camera punch, and mid-beat evidence callout."""
        if not image_path or not os.path.exists(image_path):
            return None

        dur = max(1.0, float(duration))
        total_frames = max(25, int(round(dur * fps)))
        aspect = (img_w / img_h) if img_h > 0 else 1.77
        is_portrait_output = height > width
        use_framed_card = (aspect < 1.30 and not is_portrait_output) or (aspect > 1.35 and is_portrait_output)

        theme_key = (layout_theme or "dark_navy").strip().lower()
        if theme_key not in LAYOUT_THEME_STYLES:
            theme_key = "dark_navy"
        theme_cfg = LAYOUT_THEME_STYLES[theme_key]

        callout_ass = output_path + ".callout.ass"
        overlay_vf = ""
        if (date_badge or callout_text or sub_topic_title) and _build_editorial_callout_ass(
            callout_ass, dur, width, height, date_badge=date_badge, callout_text=callout_text,
            layout_theme=theme_key, sub_topic_title=sub_topic_title,
        ):
            fonts_dir = os.path.abspath(get_fonts_dir()).replace("\\", "/").replace(":", "\\:")
            esc_ass = os.path.abspath(callout_ass).replace("\\", "/").replace(":", "\\:")
            overlay_vf = f",ass='{esc_ass}':fontsdir='{fonts_dir}'"

        grain_vf = ",noise=alls=4:allf=t" if add_film_grain else ""
        grid_vf = theme_cfg["grid_vf"]
        cam = (camera or "zoom_in").strip().lower()

        # Optional GPU/Colab rembg cutout parallax (skipped fast when rembg not installed)
        cutout_png = output_path + ".cutout.png"
        has_cutout = (not use_framed_card) and bool(_try_rembg_cutout(image_path, cutout_png))

        if use_framed_card:
            # 3-theme animated backdrop + parallax floating subject card with double studio border
            fg_w = int(width * (0.90 if is_portrait_output else 0.76))
            fg_h = int(height * (0.62 if is_portrait_output else 0.84))
            bg_pan = f"iw/2-(iw/zoom/2)+18*sin(on/{max(10, total_frames // 2)})"
            filter_complex = (
                f"[0:v]split=2[bg_src][fg_src];"
                f"[bg_src]scale={width}:{height}:force_original_aspect_ratio=increase,"
                f"crop={width}:{height},{theme_cfg['bg_grade']}{grid_vf}[bg];"
                f"[fg_src]scale={fg_w}:{fg_h}:force_original_aspect_ratio=decrease,"
                f"pad=iw+10:ih+10:5:5:color={theme_cfg['frame_border']},"
                f"pad=iw+14:ih+14:7:7:color={theme_cfg['frame_outer']}[fg];"
                f"[bg][fg]overlay=(W-w)/2:(H-h)*0.46,"
                f"zoompan=z='min(1.18,1.02+0.16*(on/{total_frames}))':x='{bg_pan}':y='ih/2-(ih/zoom/2)':"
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
                f"{theme_cfg['bg_grade']}{grid_vf},"
                f"zoompan=z='min(1.15,1.02+0.13*(on/{total_frames}))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                f"d={total_frames}:s={width}x{height}:fps={fps}[bg];"
                f"[1:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"zoompan=z='min(1.20,1.02+0.18*(on/{total_frames}))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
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
            # Dynamic directional Ken Burns (1.15-1.20 zoom range) + opening punch + theme grid
            scale_w = min(3840, width * 2)
            scale_h = min(3840 if is_portrait_output else 2160, height * 2)
            punch_frames = max(4, int(round(0.22 * fps)))
            y_bias = "ih*0.42-(ih/zoom*0.42)"

            if cam in ("pull_out", "zoom_out"):
                z_expr = f"max(1.0,1.18-0.18*(on/{total_frames}))"
                x_expr = "iw/2-(iw/zoom/2)"
                y_expr = y_bias
            elif cam == "pan_left":
                z_expr = f"if(lt(on,{punch_frames}),1.0+0.16*(on/{punch_frames}),1.16)"
                x_expr = f"(iw-iw/zoom)*(1-on/{total_frames})"
                y_expr = y_bias
            elif cam == "pan_right":
                z_expr = f"if(lt(on,{punch_frames}),1.0+0.16*(on/{punch_frames}),1.16)"
                x_expr = f"(iw-iw/zoom)*(on/{total_frames})"
                y_expr = y_bias
            elif cam == "shake":
                z_expr = "1.16"
                x_expr = "iw/2-(iw/zoom/2)+9*sin(on*1.35)"
                y_expr = f"{y_bias}+6*cos(on*1.75)"
            elif cam == "static_focus":
                z_expr = f"min(1.15,1.0+0.15*(on/{total_frames}))"
                x_expr = "iw/2-(iw/zoom/2)"
                y_expr = y_bias
            else:
                z_expr = f"if(lt(on,{punch_frames}),1+0.05*(on/{punch_frames}),min(1.20,1.05+0.15*(on/{total_frames})))"
                x_expr = "iw/2-(iw/zoom/2)"
                y_expr = y_bias

            vf = (
                f"scale={scale_w}:{scale_h}:force_original_aspect_ratio=increase,"
                f"crop={scale_w}:{scale_h},"
                f"zoompan=z='{z_expr}':x='{x_expr}':y='{y_expr}':d={total_frames}:s={width}x{height}:fps={fps}"
                f"{grid_vf},"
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
