"""Clip look: smart crop, music ducking/fades, hook, encoder fallback, subtitle animations.
Pure-python: only builds filtergraph strings, never runs ffmpeg on media."""
import os
import re
import sys

import ffmpeg
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import smartcrop as sc  # noqa: E402
import subtitles  # noqa: E402
import video_editor as ve  # noqa: E402
from style import normalize_style  # noqa: E402


def graph(*streams):
    return " ".join(ffmpeg.output(*streams, "out.mp4").get_args())


# ---------------------------------------------------------------- face path

def test_pick_faces_prefers_largest_then_sticks_to_it():
    per = [[(0.3, 0.02), (0.7, 0.05)], [(0.32, 0.02), (0.68, 0.04)], [], [(0.7, 0.01), (0.3, 0.012)]]
    out = sc.pick_faces(per)
    assert out[0] == 0.7 and out[1] == 0.68 and out[2] is None
    assert out[3] == 0.7          # sticks to the followed character


def test_smooth_path_holds_gaps_and_limits_speed():
    raw = [0.5] * 4 + [None] * 4 + [0.9] * 12
    path = sc.smooth_path(raw)
    assert len(path) == len(raw)
    assert all(abs(a - 0.5) < 1e-9 for a in path[:8])          # held while the face was lost / median not yet moved
    steps = [abs(b - a) for a, b in zip(path, path[1:])]
    assert max(steps) <= 0.22 / 2 + 1e-9                       # speed clamp: 0.22 of the width per second at 2 fps
    assert path[-1] > 0.8                                       # but it gets there


def test_smooth_path_ignores_single_outlier_and_no_faces_is_centre():
    path = sc.smooth_path([0.4] * 5 + [0.95] + [0.4] * 5)
    assert max(path) < 0.45
    assert sc.smooth_path([None] * 6) == [0.5] * 6


def test_dead_zone_keeps_crop_still_for_small_wobble():
    path = sc.smooth_path([0.50, 0.51, 0.49, 0.52, 0.50, 0.51, 0.5, 0.49])
    assert len(set(path)) == 1


def test_keyframes_static_when_barely_moving_and_step_on_cut():
    still = [0.31, 0.32, 0.31, 0.3]
    moving = [0.3 + 0.05 * i for i in range(10)]
    keys = sc.build_keyframes([still, moving], [2.0, 5.0])
    assert keys[0] == (0.0, pytest.approx(0.31, abs=0.01))
    cut = [k for k in keys if abs(k[0] - 2.0) < 1e-6]
    assert len(cut) == 2 and cut[0][1] != cut[1][1]            # hard step at the jump cut, not a slow pan
    assert keys[-1][0] == pytest.approx(7.0)


def test_keyframes_capped():
    import math
    path = [0.5 + 0.35 * math.sin(i / 3) for i in range(240)]    # 2 minutes of wobbling
    keys = sc.build_keyframes([path], [120.0])
    assert 2 <= len(keys) <= sc.MAX_KEYS


def test_crop_expression_shape_and_length():
    keys = [(0.0, 0.3), (2.0, 0.3), (4.0, 0.7)]
    x = sc.crop_x_expr(keys)
    assert x == "clip((0.300+(0.400)*clip((t-2.00)/2.00,0,1))*iw-ow/2,0,iw-ow)"
    big = [(i * 2.0, 0.2 + 0.6 * (i % 2)) for i in range(sc.MAX_KEYS)]
    assert len(sc.crop_x_expr(big)) < 2500
    assert sc.crop_x_expr([(0.0, 0.5), (3.0, 0.5)]) == "clip((0.500)*iw-ow/2,0,iw-ow)"


def test_zero_length_step_uses_gte():
    expr = sc.center_expr([(0.0, 0.2), (3.0, 0.2), (3.0, 0.8)])
    assert "gte(t,3.00)" in expr


def test_crop_filtergraph_escapes_commas():
    v = ffmpeg.input("a.mp4").video.filter("crop", 1080, 1248, x=sc.crop_x_expr([(0, 0.3), (4, 0.7)]), y=0)
    g = graph(v)
    assert "crop=1080:1248:x=clip" in g and "\\," in g and ":y=0" in g


def test_plan_crop_without_cv2_or_video_falls_back(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "cv2", None)               # import cv2 -> ImportError
    assert sc.plan_crop(str(tmp_path / "nope.mp4"), [(0, 5)]) is None


def test_plan_crop_mirror_flips_centres(monkeypatch):
    import types
    fake = types.SimpleNamespace()

    class Cap:
        def isOpened(self): return True
        def release(self): pass

    class Casc:
        def __init__(self, f): pass
        def empty(self): return False

    fake.CascadeClassifier, fake.VideoCapture = Casc, lambda p: Cap()
    monkeypatch.setitem(sys.modules, "cv2", fake)
    monkeypatch.setattr(sc, "detect_subclip", lambda *a, **k: [[(0.2, 0.05)]] * 12)
    keys = sc.plan_crop("x.mp4", [(0, 6)], mirror=True)
    assert keys and all(abs(x - 0.8) < 0.02 for _, x in keys)
    keys = sc.plan_crop("x.mp4", [(0, 6)], mirror=False)
    assert keys and all(abs(x - 0.2) < 0.02 for _, x in keys)


# ---------------------------------------------------------------- music

def test_music_fades_timing():
    assert ve.music_fades(30.0) == (1.5, 2.5, 27.5)
    fi, fo, st = ve.music_fades(6.0)
    assert fi == 1.5 and fo == 2.0 and st == 4.0
    assert ve.music_fades(0.0) == (0.0, 0.0, 0.0)


def test_mix_music_ducking_chain():
    g = graph(ve.mix_music(ffmpeg.input("a.mp4").audio, "m.mp3", 30.0, -16.0, duck=True))
    assert "-stream_loop -1 -i m.mp3" in g
    assert "asplit=2" in g
    assert "sidechaincompress=" in g and "ratio=8" in g and "threshold=0.04" in g
    assert "atrim=duration=30.00" in g
    assert "afade=d=1.5:st=0:t=in" in g
    assert "afade=d=2.5:st=27.5:t=out" in g
    assert "amix=" in g and "duration=first" in g
    # the sidechain input is the speech copy, the main input is the music
    m = re.search(r"\[(s\d+)\]\[(s\d+)\]sidechaincompress", g)
    assert m
    assert re.search(rf"asplit=2\[s0\]\[s1\]", g) and m.group(2) == "s1"


def test_mix_music_without_ducking_has_no_sidechain():
    g = graph(ve.mix_music(ffmpeg.input("a.mp4").audio, "m.mp3", 20.0, -16.0, duck=False))
    assert "sidechaincompress" not in g and "asplit" not in g
    assert "afade=d=2.5:st=17.5:t=out" in g


# ---------------------------------------------------------------- encoder

LISTING = b""" V..... = Video
 V....D libx264              libx264 H.264
 V....D h264_nvenc           NVIDIA NVENC H.264 encoder (codec h264)
 A....D aac                  AAC
"""


def test_available_encoders_parses_and_caches(monkeypatch):
    calls = []

    class R:
        stdout = LISTING

    monkeypatch.setattr(ve, "_ENCODERS", None)
    monkeypatch.setattr(ve.subprocess, "run", lambda *a, **k: (calls.append(a), R())[1])
    enc = ve.available_encoders()
    assert "h264_nvenc" in enc and "libx264" in enc and "aac" not in enc
    ve.available_encoders()
    assert len(calls) == 1                                      # checked once
    assert calls[0][0][:3] == ["ffmpeg", "-hide_banner", "-encoders"]


def test_pick_encoder():
    both, only_x = {"libx264", "h264_nvenc"}, {"libx264"}
    assert ve.pick_encoder("auto", both) == "h264_nvenc"
    assert ve.pick_encoder("nvenc", both) == "h264_nvenc"
    assert ve.pick_encoder("x264", both) == "libx264"
    assert ve.pick_encoder("auto", only_x) == "libx264"
    assert ve.pick_encoder("nvenc", only_x) == "libx264"       # missing encoder -> fallback


def test_encoder_args():
    n = ve.encoder_args("h264_nvenc", 20)
    assert n["vcodec"] == "h264_nvenc" and n["preset"] == "p5" and n["cq"] == 21
    x = ve.encoder_args("libx264", 99)
    assert x["vcodec"] == "libx264" and x["crf"] == 28          # clamped to 16..28
    assert ve.encoder_args("libx264", 3)["crf"] == 16


def test_encode_falls_back_to_x264_when_nvenc_run_fails(monkeypatch):
    monkeypatch.setattr(ve, "_NVENC_OK", None)
    used = []

    def make_out(kw):
        return kw["vcodec"]

    def run(node):
        used.append(node)
        if node == "h264_nvenc":
            raise RuntimeError("Cannot load nvcuda.dll")

    enc = ve.encode_with_fallback(make_out, run, "auto", 20, encoders={"h264_nvenc", "libx264"})
    assert used == ["h264_nvenc", "libx264"] and enc == "libx264"


def test_x264_failure_is_not_retried_and_cancel_propagates():
    def boom(node):
        raise RuntimeError("bad filter")

    with pytest.raises(RuntimeError):
        ve.encode_with_fallback(lambda kw: kw["vcodec"], boom, "x264", 20, encoders={"libx264"})

    seen = []

    def cancel(node):
        seen.append(node)
        raise ve.Cancelled()

    with pytest.raises(ve.Cancelled):
        ve.encode_with_fallback(lambda kw: kw["vcodec"], cancel, "auto", 20, encoders={"h264_nvenc", "libx264"})
    assert seen == ["h264_nvenc"]


# ---------------------------------------------------------------- ASS: hook + animations

WORDS = [{"word": w, "start": i * 0.4, "end": i * 0.4 + 0.35} for i, w in enumerate("раз два три четыре".split())]


def ass(tmp_path, style, **kw):
    out = tmp_path / "t.ass"
    subtitles.generate_ass_subtitles(WORDS, str(out), [(0, 4.0)], style=style, **kw)
    return out.read_text(encoding="utf-8")


def test_hook_default_hidden(tmp_path):
    assert normalize_style(None)["hook"]["visible"] is False
    assert "Style: Hook," in ass(tmp_path, None, title="T", hook="Привет")
    assert ",Hook,," not in ass(tmp_path, None, title="T", hook="Привет")


def test_hook_event_timing_and_text(tmp_path):
    text = ass(tmp_path, {"hook": {"visible": True}}, title="Заголовок", hook="Это хук")
    ev = [l for l in text.splitlines() if ",Hook,," in l]
    assert len(ev) == 1
    assert ev[0].startswith("Dialogue: 2,0:00:00.00,0:00:02.50,Hook,,")
    assert "\\pos(540,614)" in ev[0] and "\\fscx55" in ev[0] and "\\fad(90,300)" in ev[0]
    assert ev[0].endswith("ЭТО ХУК")


def test_hook_shorter_than_clip_and_custom_duration(tmp_path):
    out = tmp_path / "s.ass"
    subtitles.generate_ass_subtitles(WORDS, str(out), [(0, 1.5)], style={"hook": {"visible": True}}, hook="x")
    ev = [l for l in out.read_text(encoding="utf-8").splitlines() if ",Hook,," in l][0]
    assert ",0:00:01.50,Hook" in ev
    text = ass(tmp_path, {"hook": {"visible": True, "duration": 1.0}}, hook="x")
    assert "0:00:00.00,0:00:01.00,Hook" in text


def test_hook_empty_text_skipped(tmp_path):
    assert ",Hook,," not in ass(tmp_path, {"hook": {"visible": True}}, hook="  ")


def test_main_passes_hook_or_title():
    h = {"title": "Название"}
    assert (h.get("hook") or h["title"]) == "Название"
    assert ({"title": "t", "hook": "Хук"}.get("hook") or "t") == "Хук"
    with open(os.path.join(os.path.dirname(os.path.dirname(__file__)), "main.py"), encoding="utf-8") as f:
        src = f.read()
    assert 'hook=h.get("hook") or ("" if h.get("overlay") == "" else h["title"])' in src


@pytest.mark.parametrize("anim,marker", [
    ("bounce", "\\fscx122\\fscy122"),
    ("box", "\\3c&H"),
    ("slide", "\\move("),
    ("pop", "\\fscx88"),
    ("karaoke", "\\c&H4AE1FF&}"),
])
def test_subtitle_animations(tmp_path, anim, marker):
    text = ass(tmp_path, {"subs": {"anim": anim}})
    subs = [l for l in text.splitlines() if ",Subs,," in l]
    assert subs and all(marker in l or anim == "slide" for l in subs)
    if anim == "slide":
        assert sum("\\move(" in l for l in subs) == 2          # only the first state of each phrase moves
        assert any("\\pos(" in l for l in subs)
    if anim == "box":
        assert "\\bord20" in text and "\\bord4\\shad4" in text  # plate, then back to the normal outline


def test_ui_js_has_new_controls():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, "ui", "app.js"), encoding="utf-8") as f:
        js = f.read()
    for needle in ("smart_crop", "duck_music", "data-set=\"codec\"", "data-num=\"quality\"", "hook: 'Хук'"):
        assert needle in js


def test_format_video_full_graph_with_mocks(monkeypatch, tmp_path):
    """The whole filtergraph of one clip, assembled without touching ffmpeg or any media."""
    music = tmp_path / "m.mp3"
    music.write_bytes(b"x")
    captured = []
    monkeypatch.setattr(ve.ffmpeg, "probe", lambda p: {"streams": [{"codec_type": "video", "height": 1080}]})
    monkeypatch.setattr(ve.smartcrop, "plan_crop", lambda *a, **k: [(0.0, 0.3), (4.0, 0.7)])
    monkeypatch.setattr(ve, "available_encoders", lambda refresh=False: {"libx264", "h264_nvenc"})
    monkeypatch.setattr(ve, "_NVENC_OK", True)   # skip the real probe

    def fake_run(out, cancel=None, on_time=None):
        captured.append(" ".join(out.get_args()))
        if "h264_nvenc" in captured[-1]:
            raise RuntimeError("no nvenc device")

    monkeypatch.setattr(ve, "run_ffmpeg", fake_run)
    ve.format_video("ep.mkv", "o.mp4", [(10, 20), (30, 35)], music_path=str(music), mirror=True)
    assert len(captured) == 2 and "h264_nvenc" in captured[0] and "libx264" in captured[1]
    g = captured[1]
    assert "crop=1080:1248:x=clip" in g and "sidechaincompress" in g and "afade" in g
    assert "-crf 20" in g


def test_nvenc_failure_is_remembered_for_the_process(monkeypatch):
    monkeypatch.setattr(ve, "_NVENC_OK", None)
    both = {"libx264", "h264_nvenc"}
    assert ve.pick_encoder("auto", both) == "h264_nvenc"

    def run(node):
        if node == "h264_nvenc":
            raise RuntimeError("no device")

    ve.encode_with_fallback(lambda kw: kw["vcodec"], run, "auto", 20, encoders=both)
    assert ve._NVENC_OK is False
    assert ve.pick_encoder("auto", both) == "libx264"          # next clips skip NVENC
    assert ve.pick_encoder("nvenc", both) == "libx264"


def test_nvenc_probe_uses_synthetic_frame_and_is_cached(monkeypatch):
    calls = []

    class R:
        returncode = 1

    monkeypatch.setattr(ve, "_NVENC_OK", None)
    monkeypatch.setattr(ve, "available_encoders", lambda refresh=False: {"h264_nvenc", "libx264"})
    monkeypatch.setattr(ve.subprocess, "run", lambda a, **k: (calls.append(a), R())[1])
    assert ve.pick_encoder("auto") == "libx264"                # probe failed (no GPU)
    assert ve.pick_encoder("auto") == "libx264"
    assert len(calls) == 1 and "color=s=256x256:d=0.1" in calls[0] and "h264_nvenc" in calls[0]
