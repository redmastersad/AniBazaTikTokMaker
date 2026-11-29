from __future__ import annotations

import os
import re
import subprocess
import threading

import ffmpeg

import nowindow  # noqa: F401

import smartcrop
from style import FONTS_DIR


class Cancelled(Exception):
    pass


def _rel_for_filter(path: str) -> str:
    """ffmpeg filter args choke on Windows drive letters ("C:"), so pass paths relative to the app folder."""
    rel = os.path.relpath(os.path.abspath(path), os.getcwd())
    return rel.replace("\\", "/")


def run_ffmpeg(stream, cancel: threading.Event | None = None, on_time=None):
    """Runs an ffmpeg-python graph; kills it when `cancel` is set. on_time(seconds) gets encode progress."""
    args = stream.overwrite_output().global_args("-progress", "pipe:1", "-nostats", "-loglevel", "error").compile()
    proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    err_chunks = []

    def _drain_err():
        for chunk in iter(lambda: proc.stderr.read(4096), b""):
            err_chunks.append(chunk)

    t = threading.Thread(target=_drain_err, daemon=True)
    t.start()
    for raw in iter(proc.stdout.readline, b""):
        if cancel is not None and cancel.is_set():
            proc.kill()
            proc.wait()
            raise Cancelled()
        line = raw.decode("utf-8", "ignore").strip()
        if on_time and line.startswith("out_time_us="):
            try:
                on_time(int(line.split("=", 1)[1]) / 1_000_000)
            except ValueError:
                pass
    proc.wait()
    t.join(timeout=2)
    if cancel is not None and cancel.is_set():
        raise Cancelled()
    if proc.returncode != 0:
        err = b"".join(err_chunks).decode("utf-8", "ignore")
        print("FFMPEG ERROR:", err[-2000:])
        raise RuntimeError(f"FFmpeg failed: {err[-500:] or proc.returncode}")


_ENCODERS: set | None = None


def available_encoders(refresh: bool = False) -> set:
    """Names of the video encoders this ffmpeg build lists (`ffmpeg -encoders`), checked once and cached."""
    global _ENCODERS
    if _ENCODERS is None or refresh:
        try:
            r = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, timeout=20,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            text = (r.stdout or b"").decode("utf-8", "ignore") if isinstance(r.stdout, (bytes, bytearray)) else str(r.stdout or "")
            _ENCODERS = {m.group(1) for m in re.finditer(r"^\s*V\S*\s+(\S+)", text, re.M)}
        except Exception as e:
            print(f"Could not list ffmpeg encoders: {e}")
            _ENCODERS = set()
    return _ENCODERS


_NVENC_OK: bool | None = None   # None = not probed yet; False after a failed probe or a failed NVENC run


def nvenc_works() -> bool:
    """One cheap probe per process: encode 0.1 s of a synthetic frame with h264_nvenc (no real media)."""
    global _NVENC_OK
    if _NVENC_OK is None:
        try:
            r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                                "color=s=256x256:d=0.1", "-c:v", "h264_nvenc", "-f", "null", "-"],
                               capture_output=True, timeout=30,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            _NVENC_OK = r.returncode == 0
        except Exception:
            _NVENC_OK = False
    return _NVENC_OK


def pick_encoder(pref: str = "auto", encoders: set | None = None) -> str:
    """'auto' / 'nvenc' / 'x264' -> 'h264_nvenc' or 'libx264'. NVENC only when ffmpeg has it, a probe encode
    works (skipped when `encoders` is given explicitly) and it has not already failed in this process."""
    pref = (pref or "auto").lower()
    if pref in ("auto", "nvenc") and _NVENC_OK is not False:
        have = available_encoders() if encoders is None else encoders
        if "h264_nvenc" in have and (encoders is not None or nvenc_works()):
            return "h264_nvenc"
    return "libx264"


def encoder_args(encoder: str, quality: int = 20) -> dict:
    """ffmpeg-python output kwargs. `quality` is CRF for x264 and (quality + 1) as CQ for NVENC."""
    q = max(16, min(28, int(quality)))
    if encoder == "h264_nvenc":
        return dict(vcodec="h264_nvenc", preset="p5", rc="vbr", cq=q + 1, **{"b:v": 0, "profile:v": "high"})
    return dict(vcodec="libx264", preset="medium", crf=q)


def encode_with_fallback(make_out, run, codec: str = "auto", quality: int = 20, encoders: set | None = None):
    """make_out(kwargs) -> ffmpeg output node, run(node) executes it. If NVENC was chosen and the run fails
    (no GPU / old driver / session limit) the clip is encoded again with libx264. Cancelled is never retried."""
    enc = pick_encoder(codec, encoders)
    try:
        run(make_out(encoder_args(enc, quality)))
        return enc
    except Cancelled:
        raise
    except Exception as e:
        if enc != "h264_nvenc":
            raise
        global _NVENC_OK
        _NVENC_OK = False                      # remember: the next clips go straight to x264
        print(f"NVENC failed ({str(e)[:200]}), retrying with libx264")
        run(make_out(encoder_args("libx264", quality)))
        return "libx264"


def music_fades(total: float, fade_in: float = 1.5, fade_out: float = 2.5) -> tuple[float, float, float]:
    """(fade-in length, fade-out length, fade-out start) for a clip of `total` seconds (short clips fade shorter)."""
    fi = round(max(0.0, min(fade_in, total / 4)), 2)
    fo = round(max(0.0, min(fade_out, total / 3)), 2)
    return fi, fo, round(max(0.0, total - fo), 2)


def mix_music(speech, music_path: str, total: float, volume_db: float = -16.0, duck: bool = True):
    """Speech + looped background music. The music is trimmed to the clip length, faded in/out and, with `duck`,
    pushed down by sidechaincompress whenever the dub voice is speaking (the speech is the sidechain)."""
    music = (ffmpeg.input(music_path, stream_loop=-1).audio
             .filter('volume', f'{volume_db}dB')
             .filter('atrim', duration=f'{total:.2f}')
             .filter('asetpts', 'PTS-STARTPTS'))
    fi, fo, fo_start = music_fades(total)
    if fi > 0:
        music = music.filter('afade', t='in', st=0, d=fi)
    if fo > 0:
        music = music.filter('afade', t='out', st=fo_start, d=fo)
    if duck:
        sp = speech.filter_multi_output('asplit')
        speech = sp[0]
        music = ffmpeg.filter([music, sp[1]], 'sidechaincompress', threshold=0.04, ratio=8, attack=15,
                              release=450, makeup=1)
    return ffmpeg.filter([speech, music], 'amix', inputs=2, duration='first', dropout_transition=2)


def format_video(video_path: str, output_path: str, subclips: list, logo_path: str = None, music_path: str = None,
                 ass_path: str | None = None, logo_box: dict | None = None, music_volume_db: float = -16.0,
                 mirror: bool = True, filters: bool = True, cancel: threading.Event | None = None,
                 on_progress=None, crop_bottom: float = 0.0,
                 smart_crop: bool = True, duck_music: bool = True, codec: str = "auto", quality: int = 20):
    """
    Creates a 9:16 vertical clip in ONE ffmpeg pass: concatenated subclips (jump cuts), the original
    16:9 picture centred over a blurred copy, optional logo, background music and burned-in .ass
    subtitles that use fonts from Assets/Fonts (no Windows font install needed).
    """
    probe = ffmpeg.probe(video_path)
    video_info = next(s for s in probe['streams'] if s['codec_type'] == 'video')
    orig_h = int(video_info['height'])

    target_w = orig_h
    target_h = int(target_w * 16 / 9)
    target_w -= target_w % 2
    target_h -= target_h % 2

    print(f"Formatting video to 9:16 ({target_w}x{target_h})...")

    streams = []
    for (start, end) in subclips:
        s = ffmpeg.input(video_path, ss=start, t=end - start)
        streams.append(s.video)
        streams.append(s.audio)

    if len(subclips) > 1:
        joined = ffmpeg.concat(*streams, v=1, a=1).node
        base_video, audio = joined[0], joined[1]
    else:
        base_video, audio = streams[0], streams[1]

    v = base_video
    if crop_bottom > 0:
        # subtitles burned into the episode would show up mirrored: cut that band off the source picture
        keep = 1.0 - min(0.45, crop_bottom)
        v = v.filter('crop', 'iw', f'trunc(ih*{keep:.3f}/2)*2', 0, 0)
    if mirror:
        v = v.filter('hflip')
    if filters:
        v = (v.filter('eq', contrast=1.15, brightness=-0.02, saturation=1.3)
              .filter('unsharp', 5, 5, 1.0, 5, 5, 0.0)
              .filter('vignette')
              .filter('noise', alls=15, allf='t+u'))
    split = v.split()

    bg = (split[0]
          .filter('scale', -1, target_h)
          .filter('crop', target_w, target_h)
          .filter('boxblur', 20, 5))

    fg_h = int(target_h * 0.65)
    fg_h -= fg_h % 2
    fg = split[1].filter('scale', -1, fg_h)
    keys = None
    if smart_crop:
        keys = smartcrop.plan_crop(video_path, subclips, mirror=mirror, cancel=cancel)
        print("Smart crop: " + (f"following faces, {len(keys)} keyframes" if keys else "no faces found, centre crop"))
    if keys:
        fg = fg.filter('crop', target_w, fg_h, x=smartcrop.crop_x_expr(keys), y=0)
    else:
        fg = fg.filter('crop', target_w, fg_h)

    video = ffmpeg.overlay(bg, fg, x='(main_w-overlay_w)/2', y='(main_h-overlay_h)/2')

    if logo_path and os.path.exists(logo_path):
        box = logo_box or {"x": 50, "y": 6, "width": 60}
        logo_w = max(16, int(target_w * float(box.get("width", 60)) / 100))
        logo_w -= logo_w % 2
        cx = target_w * float(box.get("x", 50)) / 100
        cy = target_h * float(box.get("y", 6)) / 100
        logo = ffmpeg.input(logo_path).filter('scale', logo_w, -1)
        video = ffmpeg.overlay(video, logo, x=f'{cx:.0f}-overlay_w/2', y=f'{cy:.0f}-overlay_h/2')

    if ass_path and os.path.exists(ass_path):
        video = video.filter('ass', _rel_for_filter(ass_path), fontsdir=_rel_for_filter(FONTS_DIR))

    total = sum(e - s for s, e in subclips) or 1.0
    if music_path and os.path.exists(music_path):
        audio = mix_music(audio, music_path, total, music_volume_db, duck=duck_music)

    def make_out(enc_kwargs):
        return ffmpeg.output(video, audio, output_path, format='mp4', acodec='aac', pix_fmt='yuv420p',
                             movflags='+faststart', **enc_kwargs)

    enc = encode_with_fallback(
        make_out,
        lambda out: run_ffmpeg(out, cancel=cancel,
                               on_time=(lambda t: on_progress(min(1.0, t / total))) if on_progress else None),
        codec=codec, quality=quality)
    print(f"Clip saved to {output_path} ({enc})")


def grab_frame(video_path: str, out_jpg: str, at: float | None = None, height: int = 360) -> str | None:
    """Saves one frame (default: 40% into the video) as JPEG. Used for thumbnails and the style preview."""
    try:
        if at is None:
            dur = float(ffmpeg.probe(video_path)['format'].get('duration', 0) or 0)
            at = dur * 0.4 if dur else 1.0
        (ffmpeg.input(video_path, ss=at)
               .filter('scale', -2, height)
               .output(out_jpg, vframes=1, q=4)
               .overwrite_output()
               .run(quiet=True))
        return out_jpg if os.path.exists(out_jpg) else None
    except Exception as e:
        print(f"Could not grab frame from {video_path}: {e}")
        return None


_DURATIONS: dict = {}


def probe_duration(path: str) -> float:
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return 0.0
    if key not in _DURATIONS:
        try:
            _DURATIONS[key] = float(ffmpeg.probe(path)['format'].get('duration', 0) or 0)
        except Exception:
            _DURATIONS[key] = 0.0
    return _DURATIONS[key]
