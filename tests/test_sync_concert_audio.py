"""Tests de sync_concert_audio.py

Ejecutar:  python -m pytest -q
Los tests marcados ``e2e`` usan FFmpeg (imageio-ffmpeg) y generan vídeos sintéticos.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import sync_concert_audio as S
from synth import make_concert, phone_degrade, resample_by

SR = S.ANALYSIS_SR


# ----------------------------------------------------------------------------- utilidades
def test_sanitize_filename_windows_invalid_chars():
    assert S.sanitize_filename("ANDRES :)") == "ANDRES _)"
    assert S.sanitize_filename("AVIONES (?)") == "AVIONES (_)"
    assert S.sanitize_filename("en mi cabeza era espectacular pero no :(") == "en mi cabeza era espectacular pero no _("
    assert S.sanitize_filename("SE ME HA OLVIDADO CÓMO SE LLAMA ESTA CANCIÓN ") == "SE ME HA OLVIDADO CÓMO SE LLAMA ESTA CANCIÓN"
    assert S.sanitize_filename("...") == "sin_nombre"


def test_fmt_ts():
    assert S.fmt_ts(3725.5) == "01:02:05.500"
    assert S.fmt_ts(-2.25) == "-00:00:02.250"
    assert S.fmt_ts(None) == "-"


def test_slice_padded_handles_out_of_range():
    x = np.arange(10, dtype=np.float32)
    assert S.slice_padded(x, -3, 5).tolist() == [0, 0, 0, 0, 1]
    assert S.slice_padded(x, 8, 4).tolist() == [8, 9, 0, 0]


# ------------------------------------------------------------------------- fechas / horas
@pytest.mark.parametrize("raw,expected", [
    ("2026-11-14T20:33:11+0100", dt.datetime(2026, 11, 14, 20, 33, 11, tzinfo=dt.timezone(dt.timedelta(hours=1)))),
    ("2026-11-14T19:33:12.000000Z", dt.datetime(2026, 11, 14, 19, 33, 12, tzinfo=dt.timezone.utc)),
    ("2026-11-14T19:33:12.5Z", dt.datetime(2026, 11, 14, 19, 33, 12, 500000, tzinfo=dt.timezone.utc)),
    ("2026-11-14 19:33:12", dt.datetime(2026, 11, 14, 19, 33, 12)),
])
def test_parse_iso_variants(raw, expected):
    assert S.parse_iso(raw) == expected


def test_parse_iso_garbage():
    assert S.parse_iso("ayer") is None
    assert S.parse_iso(None) is None


FFMPEG_SAMPLE = """Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'GORMAZ':
  Metadata:
    major_brand     : qt
    creation_time   : 2026-11-14T20:41:03.000000Z
    com.apple.quicktime.make: Apple
    com.apple.quicktime.creationdate: 2026-11-14T21:41:02+0100
  Duration: 00:03:12.48, start: 0.000000, bitrate: 15112 kb/s
  Stream #0:0[0x1](und): Video: hevc (Main) (hvc1 / 0x31637668), yuv420p(tv, bt709), 1920x1080, 14900 kb/s, 29.98 fps, 30 tbr, 600 tbn (default)
      Metadata:
        creation_time   : 2026-11-14T20:41:03.000000Z
  Stream #0:1[0x2](und): Audio: aac (LC) (mp4a / 0x6134706D), 44100 Hz, stereo, fltp, 176 kb/s (default)
"""


def test_parse_ffmpeg_info():
    info = S.parse_ffmpeg_info(FFMPEG_SAMPLE, "GORMAZ")
    assert info.has_video and info.has_audio
    assert info.video_codec == "hevc" and info.fps == pytest.approx(29.98)
    assert info.audio_sr == 44100 and info.audio_channels == 2
    assert info.duration == pytest.approx(192.48)
    assert info.creation_time.startswith("2026-11-14T20:41:03")
    assert info.apple_creationdate == "2026-11-14T21:41:02+0100"


def test_clip_wallclock_prefers_apple_local_time():
    info = S.parse_ffmpeg_info(FFMPEG_SAMPLE)
    wc, src = S.clip_wallclock(info, tz_offset_hours=5)    # tz ignorada: apple ya es hora local
    assert wc == dt.datetime(2026, 11, 14, 21, 41, 2) and "apple" in src


def test_clip_wallclock_utc_conversion():
    info = S.MediaInfo(path="x", creation_time="2026-11-14T20:00:00.000000Z")
    wc, src = S.clip_wallclock(info, tz_offset_hours=1)
    assert wc == dt.datetime(2026, 11, 14, 21, 0, 0) and src == "creation_time"


def test_master_start_time_from_filename(tmp_path):
    p = tmp_path / "R_20261114-132709.wav"
    d, src = S.master_start_time(p)
    assert d == dt.datetime(2026, 11, 14, 13, 27, 9) and src == "nombre de archivo"


def test_master_start_time_from_bwf(tmp_path):
    p = tmp_path / "master.wav"
    sf.write(str(p), np.zeros(100, np.float32), 8000)
    raw = bytearray(p.read_bytes())
    bext = bytearray(602)
    bext[320:330] = b"2026-11-14"
    bext[330:338] = b"21:30:00"
    chunk = b"bext" + len(bext).to_bytes(4, "little") + bytes(bext)
    raw[12:12] = chunk
    raw[4:8] = (len(raw) - 8).to_bytes(4, "little")
    p.write_bytes(bytes(raw))
    d, src = S.master_start_time(p)
    assert d == dt.datetime(2026, 11, 14, 21, 30, 0) and src == "BWF bext"


# ---------------------------------------------------------------------- núcleo de señal
def test_gcc_phat_recovers_known_delay():
    rng = np.random.default_rng(0)
    master = rng.standard_normal(SR * 30).astype(np.float32)
    true = 12.3456
    i0 = int(round(true * SR))
    clip = master[i0:i0 + SR * 5] * 0.3 + 0.05 * rng.standard_normal(SR * 5)
    off, psr = S.gcc_phat_search(clip, master, SR, center_s=12.1, search_s=0.5)
    assert off == pytest.approx(i0 / SR, abs=1.0 / SR)
    assert psr > 30


def test_features_shape_and_finite():
    c = make_concert(seed=3)
    F = S.compute_features(c.audio)
    assert F.shape[1] == 2 * S.N_BANDS
    assert abs(F.shape[0] - len(c.audio) / S.FEAT_HOP) < 5
    assert np.isfinite(F).all()


def test_coarse_ncc_peaks_near_truth():
    c = make_concert(seed=4)
    true = c.chorus_starts[1] - 4.0         # clip que empieza en la estrofa y entra al estribillo
    clip = phone_degrade(c.audio[int(true * SR):int((true + 14) * SR)], SR)
    offs, sc = S.coarse_ncc(S.compute_features(c.audio), S.compute_features(clip))
    assert abs(offs[np.argmax(sc)] - true) < 0.1


@pytest.mark.parametrize("which", [0, 1, 2])
def test_chorus_disambiguation(which):
    """Clip SOLO de estribillo: las 3 repeticiones se parecen (rasgos gruesos) pero el
    refinado de forma de onda debe elegir la repetición correcta."""
    c = make_concert(seed=11)
    true = c.chorus_starts[which] + 0.7
    clip = phone_degrade(c.audio[int(true * SR):int((true + 6.5) * SR)], SR, seed=which)
    m8 = c.audio
    w = S.analyze_clip_audio("estribillo", "x", clip, m8, S.compute_features(m8))
    r = S.finalize_clip(w, m8, S.ClockModel(), len(m8) / SR)
    assert r.status in ("OK", "CONFIANZA_BAJA"), r
    assert abs(r.offset - true) < 0.005
    # las otras repeticiones del estribillo aparecen como alternativas descartadas
    others = [s + 0.7 for i, s in enumerate(c.chorus_starts) if i != which]
    found = [rep["offset"] for rep in r.repeats]
    assert any(min(abs(f - o) for f in found) < 0.3 for o in others), r.repeats
    assert any(f.startswith("REPETICIONES") for f in r.flags)


@pytest.mark.parametrize("which", [0, 2])
def test_chorus_disambiguation_heavy_reverb_and_noise(which):
    """Sala muy reverberante (D/R ~ -12 dB) y SNR 6 dB: misma repetición, error < 1/2 fotograma."""
    c = make_concert(seed=11)
    true = c.chorus_starts[which] + 0.7
    clip = phone_degrade(c.audio[int(true * SR):int((true + 6.5) * SR)], SR, seed=which,
                         reverb=0.25, snr_db=6.0)
    w = S.analyze_clip_audio("estribillo", "x", clip, c.audio, S.compute_features(c.audio))
    r = S.finalize_clip(w, c.audio, S.ClockModel(), len(c.audio) / SR)
    assert r.status != "NO_MATCH"
    assert abs(r.offset - true) < 0.016


def test_identical_choruses_are_reported_ambiguous_without_prior():
    c = make_concert(seed=5, identical_choruses=True, jitter_s=0, amp_jitter_db=0, crowd_level=0)
    true = c.chorus_starts[2] + 0.5
    clip = phone_degrade(c.audio[int(true * SR):int((true + 6) * SR)], SR)
    m8 = c.audio
    w = S.analyze_clip_audio("idéntico", "x", clip, m8, S.compute_features(m8))
    r = S.finalize_clip(w, m8, S.ClockModel(), len(m8) / SR)
    assert r.ratio < S.RATIO_AMBIGUOUS
    assert r.status == "AMBIGUO"


def test_identical_choruses_resolved_by_metadata_prior():
    c = make_concert(seed=5, identical_choruses=True, jitter_s=0, amp_jitter_db=0, crowd_level=0)
    true = c.chorus_starts[2] + 0.5
    clip = phone_degrade(c.audio[int(true * SR):int((true + 6) * SR)], SR)
    m8 = c.audio
    w = S.analyze_clip_audio("idéntico", "x", clip, m8, S.compute_features(m8))
    w.result.meta_offset = true - 100.0 + 2.0          # reloj del móvil 100 s atrasado, 2 s de error
    clock = S.ClockModel(enabled=True, bias=100.0, sigma=S.PRIOR_MIN_SIGMA, hypothesis="inicio")
    r = S.finalize_clip(w, m8, clock, len(m8) / SR)
    assert abs(r.offset - true) < 0.005


def test_choose_candidate_prior_breaks_tie():
    cands = [S.Candidate(0, 0.9, offset=100.0, psr=20.0), S.Candidate(0, 0.9, offset=400.0, psr=19.5)]
    idx, flipped = S.choose_candidate(cands, expected=405.0, sigma=30.0)
    assert idx == 1 and flipped


def test_choose_candidate_prior_is_not_determinant():
    """Un audio claramente mejor gana aunque la fecha/hora apunte a otro sitio."""
    cands = [S.Candidate(0, 0.9, offset=100.0, psr=30.0), S.Candidate(0, 0.9, offset=400.0, psr=18.0)]
    idx, flipped = S.choose_candidate(cands, expected=400.0, sigma=30.0)
    assert idx == 0 and not flipped


def test_choose_candidate_without_prior():
    cands = [S.Candidate(0, 0.5, offset=1.0, psr=8.0), S.Candidate(0, 0.9, offset=50.0, psr=15.0)]
    assert S.choose_candidate(cands) == (1, False)


# ----------------------------------------------------------------------- modelo de reloj
def _res(name, offset, meta, dur=60.0, psr=25.0, ratio=3.0):
    return S.ClipResult(name=name, path=name, duration=dur, offset=offset, meta_offset=meta, psr=psr, ratio=ratio)


def test_clock_model_bias_and_outlier():
    rng = np.random.default_rng(0)
    res = [_res(f"c{i}", 300 * i + 50, 300 * i + 50 - 3600 + rng.normal(0, 1.5)) for i in range(6)]
    res.append(_res("raro", 900, 900 + 5000))                  # metadatos absurdos (re-exportado)
    m = S.estimate_clock_model(res)
    assert m.enabled and m.hypothesis == "inicio"
    assert m.bias == pytest.approx(3600, abs=3)
    assert "raro" in m.outliers


def test_clock_model_detects_end_timestamp():
    durs = [30, 200, 90, 400, 60]
    res = [_res(f"c{i}", 500 * i, 500 * i + d + 12.0, dur=d) for i, d in enumerate(durs)]
    m = S.estimate_clock_model(res)
    assert m.enabled and m.hypothesis == "final"
    assert m.bias == pytest.approx(-12.0, abs=0.5)


def test_clock_model_disabled_when_incoherent_or_insufficient():
    rng = np.random.default_rng(1)
    res = [_res(f"c{i}", 100 * i, rng.uniform(-5000, 5000)) for i in range(5)]
    assert not S.estimate_clock_model(res).enabled
    assert not S.estimate_clock_model(res[:1]).enabled
    low = [_res(f"c{i}", 100 * i, 100 * i, psr=8.0) for i in range(5)]   # sin anclas fiables
    assert not S.estimate_clock_model(low).enabled


# -------------------------------------------------------------------------------- deriva
def test_drift_estimation():
    c = make_concert(seed=21, n_chorus=6)
    true, dur = 5.0, 90.0
    seg = c.audio[int(true * SR):int((true + dur * 1.0002) * SR)]
    clip = phone_degrade(resample_by(seg, 1.0002), SR)       # móvil con +200 ppm
    off, psr = S.gcc_phat_search(clip, c.audio, SR, true + 0.009, 0.1)
    d = S.estimate_drift(clip, c.audio, SR, off)
    assert d is not None
    off0, drift, _ = d
    assert drift * 1e6 == pytest.approx(200, abs=60)
    assert off0 == pytest.approx(true, abs=0.01)


def test_drift_not_measured_for_short_clips():
    c = make_concert(seed=2)
    clip = c.audio[SR * 5:SR * 25]
    assert S.estimate_drift(clip, c.audio, SR, 5.0) is None


# --------------------------------------------------------------- construcción del audio
@pytest.fixture()
def master_wav(tmp_path):
    sr = 48000
    rng = np.random.default_rng(3)
    x = (0.3 * rng.standard_normal((sr * 20, 2))).astype(np.float32)
    # Evitar picos > 0.8 para no disparar el limitador de seguridad
    peak = float(np.max(np.abs(x)))
    if peak > 0.8:
        x = x * (0.8 / peak)
    p = tmp_path / "master.wav"
    sf.write(str(p), x, sr, subtype="FLOAT")
    return p, x, sr


def test_build_replacement_exact_segment(master_wav):
    p, x, sr = master_wav
    clip = np.zeros((sr * 3, 2), np.float32)
    out, cov = S.build_replacement_audio(p, clip, sr, offset_s=5.0, fill="silence")
    assert cov == 1.0
    k = int(0.06 * sr)                              # fuera de los fundidos de borde
    np.testing.assert_allclose(out[k:-k], x[5 * sr + k:8 * sr - k], atol=1e-6)


def test_build_replacement_partial_coverage_fills_with_original(master_wav):
    p, x, sr = master_wav
    clip = np.full((sr * 4, 2), 0.1, np.float32)
    out, cov = S.build_replacement_audio(p, clip, sr, offset_s=-1.0, fill="original")
    assert cov == pytest.approx(0.75, abs=1e-3)
    assert np.allclose(out[: int(0.9 * sr)], out[0], atol=0.05)       # inicio = original escalado
    np.testing.assert_allclose(out[int(1.1 * sr):int(3.9 * sr)], x[int(0.1 * sr):int(2.9 * sr)], atol=1e-6)


def test_build_replacement_with_drift_length(master_wav):
    p, x, sr = master_wav
    clip = np.zeros((sr * 5, 2), np.float32)
    out, cov = S.build_replacement_audio(p, clip, sr, offset_s=2.0, drift=300e-6, fill="silence")
    assert out.shape == clip.shape and cov == 1.0


def test_gain_and_no_clipping(master_wav):
    p, x, sr = master_wav
    clip = np.zeros((sr, 2), np.float32)
    out, _ = S.build_replacement_audio(p, clip, sr, 1.0, gain=10.0, fill="silence")
    assert np.abs(out).max() <= 0.999 + 1e-6


def test_read_overrides(tmp_path):
    p = tmp_path / "ov.csv"
    p.write_text("clip;offset_s;drift_ppm\nGORMAZ;1234,5;\nOTRA OTRA;skip;\nPLATA;10;-20\n", encoding="utf-8")
    ov = S.read_overrides(p)
    assert ov["gormaz"] == {"skip": False, "offset": 1234.5}
    assert ov["otra otra"]["skip"] is True
    assert ov["plata"]["drift_ppm"] == -20


# ----------------------------------------------------------------------- extremo a extremo
def _make_video(path: Path, audio: np.ndarray, sr: int, creation_utc: str, tmp: Path):
    wav = tmp / (path.name + ".wav")
    sf.write(str(wav), audio, sr)
    dur = len(audio) / sr
    S.run_ffmpeg(["-y", "-loglevel", "error", "-f", "lavfi", "-i", f"testsrc=size=160x120:rate=25:duration={dur:.3f}",
                  "-i", str(wav), "-map", "0:v", "-map", "1:a", "-c:v", "mpeg4", "-q:v", "5",
                  "-c:a", "aac", "-b:a", "128k", "-shortest", "-metadata", f"creation_time={creation_utc}",
                  "-f", "mov", str(path)], check=True)


@pytest.mark.e2e
def test_end_to_end_analyze_and_render(tmp_path):
    msr = 48000
    c = make_concert(sr=msr, seed=31, n_chorus=4)
    master_audio = np.stack([c.audio, 0.9 * c.audio], axis=1)
    raw = tmp_path / "raw"
    raw.mkdir()
    # Maestro empieza a las 21:00:00 hora local (UTC+1)
    master = raw / "R_20261114-210000.wav"
    sf.write(str(master), master_audio, msr, subtype="PCM_24")

    clips = {  # nombre -> (inicio real en maestro, duración)
        "ESTRIBILLO 2": (c.chorus_starts[1] + 0.4, 7.0),
        "ESTROFA": (3.0, 12.0),
        "EMPIEZA ANTES": (-2.0, 8.0),      # el móvil empezó antes que la grabadora
    }
    csr = 44100
    for i, (name, (start, dur)) in enumerate(clips.items()):
        seg = S.slice_padded(c.audio, int(round(start * msr)), int(dur * msr))
        rng = np.random.default_rng(i)
        if start < 0:   # parte previa: solo ruido de sala
            seg[: int(-start * msr)] = 0.02 * rng.standard_normal(int(-start * msr))
        ph = phone_degrade(seg, msr, seed=i)
        from scipy.signal import resample_poly
        ph = resample_poly(ph, 147, 160).astype(np.float32)   # 48k -> 44.1k
        t = dt.datetime(2026, 11, 14, 20, 0, 0) + dt.timedelta(seconds=start)   # UTC
        _make_video(raw / name, ph, csr, t.strftime("%Y-%m-%dT%H:%M:%S.000000Z"), tmp_path)

    out = tmp_path / "out"
    report = S.analyze(raw, out, tz_offset_hours=1.0)
    by = {r["name"]: r for r in report["clips"]}
    assert set(by) == set(clips)
    for name, (start, dur) in clips.items():
        r = by[name]
        assert r["status"] in ("OK", "CONFIANZA_BAJA"), (name, r["status"], r["psr"])
        assert r["offset"] == pytest.approx(start, abs=0.03), (name, r["offset"], start)   # < 1 fotograma
        assert r["meta_offset"] == pytest.approx(start, abs=1.0)
    assert "COBERTURA_PARCIAL" in by["EMPIEZA ANTES"]["flags"]
    for f in ("sync_report.json", "sync_report.csv", "sync_report.md"):
        assert (out / f).exists()

    done = S.render(report, out / "videos", codec="aac", vcodec="copy", normalize_db=None)
    assert len(done) == 3
    for d in done:
        outp = Path(d["output"])
        info = S.probe(outp)
        src = S.probe(by[d["clip"]]["path"])
        assert info.has_video and info.has_audio and info.video_codec == src.video_codec == "mpeg4"
        assert info.duration == pytest.approx(src.duration, abs=0.1)
        # el audio nuevo debe ser el tramo del maestro
        a = S.decode_audio(outp, 8000, 1)
        start = clips[d["clip"]][0]
        ref = S.slice_padded(S.decode_audio(master, 8000, 1), int(round(start * 8000)), len(a))
        lo = int(max(0.0, -start) * 8000) + 4000
        seg_a, seg_r = a[lo:-4000], ref[lo:-4000]
        corr = float(np.dot(seg_a, seg_r) / (np.linalg.norm(seg_a) * np.linalg.norm(seg_r) + 1e-12))
        assert corr > 0.95, (d["clip"], corr)

    # overrides: forzar/omitir
    ov = {"estrofa": {"skip": True}, "estribillo 2": {"skip": False, "offset": 1.0}}
    done2 = S.render(report, out / "videos2", overrides=ov, normalize_db=-1.0)
    names = {d["clip"]: d for d in done2}
    assert "ESTROFA" not in names and names["ESTRIBILLO 2"]["status"] == "OVERRIDE"
    json.loads((out / "videos2" / "render_log.json").read_text(encoding="utf-8"))


def test_cli_help_runs():
    with pytest.raises(SystemExit) as e:
        S.main(["--help"])
    assert e.value.code == 0
