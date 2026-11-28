#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sync_concert_audio.py
=====================

Sustituye el audio de clips de vídeo grabados con móvil durante un concierto por el
fragmento correspondiente de una grabación maestra de buena calidad (una única toma
continua de todo el concierto).

Pipeline
--------
1. ``download``  Descarga (solo lectura) la carpeta pública de Google Drive.
2. ``analyze``   Para cada clip localiza su posición exacta en el audio maestro:
     a. Búsqueda gruesa (todo el concierto): correlación cruzada normalizada (FFT) de
        rasgos espectro-temporales robustos (contraste log-espectral por bandas + flujo
        espectral, 50 fps). Insensible a la ecualización/AGC del móvil.
     b. Refinado fino de los N mejores candidatos: GCC-PHAT sobre la forma de onda
        (8 kHz) con interpolación sub-muestra. Su nitidez (PSR) distingue la toma real
        de otras repeticiones musicalmente parecidas (estribillos), porque en directo
        ninguna repetición es idéntica a nivel de muestra (timing, público, voz...).
     c. Metadatos de fecha/hora (QuickTime creationdate / creation_time y la hora del
        nombre del WAV) como referencia NO determinante: se estima el desfase de relojes
        con los clips inequívocos y solo se usa para (i) proponer un candidato extra y
        (ii) desempatar candidatos de audio con puntuaciones parecidas (bonus <= 25 %).
     d. Deriva de reloj (ppm) entre móvil y grabadora, medida al inicio y final del clip.
     -> genera output/sync_report.{json,csv,md}
3. ``render``    Reemplaza el audio de cada clip por su tramo del maestro (vídeo copiado
                 sin recodificar), con relleno/fundido si el clip excede el maestro y
                 mezcla opcional de ambiente del móvil.
4. ``run``       analyze + render.

Uso rápido
----------
    python sync_concert_audio.py download --out data/raw
    python sync_concert_audio.py analyze  --input data/raw --out output
    python sync_concert_audio.py render   --report output/sync_report.json --out output/videos
    # o todo junto:
    python sync_concert_audio.py run --input data/raw --out output

Ajustes manuales: ``--overrides overrides.csv`` con columnas ``clip,offset_s[,drift_ppm]``
(``offset_s`` = segundo del maestro donde empieza el clip, o ``skip``).
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import logging
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
from scipy import signal
from scipy.fft import irfft, next_fast_len, rfft
from scipy.ndimage import uniform_filter1d

LOG = logging.getLogger("sync")

# --------------------------------------------------------------------------- constantes
DEFAULT_FOLDER_URL = "https://drive.google.com/drive/folders/1DMiXuj5KXomwJBOXQ3CvQ3MaMHVSGed1"

ANALYSIS_SR = 8000          # Hz, audio de análisis (mono)
FEAT_NFFT = 512             # 64 ms
FEAT_HOP = 160              # 20 ms -> 50 fps
N_BANDS = 16
FEAT_FMIN, FEAT_FMAX = 120.0, 3800.0
CONTRAST_WIN_S = 1.0

COARSE_MIN_OVERLAP = 0.5    # fracción mínima del clip que debe solaparse con el maestro
COARSE_MIN_SEP_S = 3.0      # separación mínima entre candidatos gruesos
FINE_SEARCH_S = 0.5         # ventana de búsqueda fina alrededor de cada candidato (+-)
PHAT_BETA = 0.8
PHAT_BAND = (150.0, 3600.0)

PSR_MIN = 7.0               # por debajo -> NO_MATCH
PSR_CONFIDENT = 12.0        # por encima -> confianza alta
RATIO_AMBIGUOUS = 1.3       # mejor/segundo por debajo -> AMBIGUOUS
RATIO_CONFIDENT = 1.5       # requisito para ser "ancla" del modelo de reloj
PSR_FLOOR = 3.0             # suelo para el denominador del ratio

PRIOR_WEIGHT = 0.25         # bonus máximo multiplicativo por metadatos (no determinante)
PRIOR_MIN_SIGMA = 20.0      # s
PRIOR_MAX_MAD = 60.0        # s; si los metadatos dispersan más, se desactiva el prior

DRIFT_MIN_DURATION = 45.0   # s; duración mínima para medir deriva
DRIFT_WIN_S = 10.0          # s; ventana local corta para evitar emborronamiento por deriva interna
DRIFT_PSR_MIN = 4.0         # umbral PSR para ventanas locales
DRIFT_APPLY_MS = 5.0        # se corrige si la deriva acumulada supera esto
DRIFT_MAX_PPM = 500.0

VIDEO_EXTS_HINT = {".mov", ".mp4", ".m4v", ".mkv", ".avi", ".mts", ".3gp", ""}
INVALID_FS_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


# =========================================================================== utilidades
def sanitize_filename(name: str) -> str:
    """Nombre válido en Windows/macOS/Linux (sustituye <>:"/\\|?* y recorta . y espacios)."""
    clean = INVALID_FS_CHARS.sub("_", name).strip().rstrip(".")
    return clean or "sin_nombre"


def fmt_ts(seconds: Optional[float]) -> str:
    if seconds is None or not np.isfinite(seconds):
        return "-"
    sign = "-" if seconds < 0 else ""
    s = abs(seconds)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{sign}{int(h):02d}:{int(m):02d}:{sec:06.3f}"


def slice_padded(x: np.ndarray, start: int, length: int) -> np.ndarray:
    """x[start:start+length] rellenando con ceros fuera de rango (1-D o 2-D)."""
    shape = (length,) + x.shape[1:]
    out = np.zeros(shape, dtype=x.dtype)
    s0, e0 = max(start, 0), min(start + length, len(x))
    if e0 > s0:
        out[s0 - start:e0 - start] = x[s0:e0]
    return out


# =============================================================================== ffmpeg
def ffmpeg_exe() -> str:
    env = os.environ.get("FFMPEG_BINARY")
    if env:
        return env
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:  # pragma: no cover
        raise RuntimeError("No se encuentra FFmpeg. Instala 'imageio-ffmpeg' o añade ffmpeg al PATH.") from exc


def run_ffmpeg(args: Sequence[str], check: bool = False) -> subprocess.CompletedProcess:
    cmd = [ffmpeg_exe(), "-hide_banner", "-nostdin", *map(str, args)]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if check and proc.returncode != 0:
        raise RuntimeError("FFmpeg falló:\n" + " ".join(cmd) + "\n" + proc.stderr.decode("utf-8", "replace")[-3000:])
    return proc


def decode_audio(path, sr: int, channels: int = 1, start: Optional[float] = None,
                 duration: Optional[float] = None) -> np.ndarray:
    """Decodifica la primera pista de audio a float32 (n,) o (n, channels)."""
    args: List[str] = ["-loglevel", "error"]
    if start is not None:
        args += ["-ss", f"{start:.6f}"]
    args += ["-i", str(path)]
    if duration is not None:
        args += ["-t", f"{duration:.6f}"]
    args += ["-vn", "-map", "0:a:0", "-ac", str(channels), "-ar", str(sr),
             "-acodec", "pcm_f32le", "-f", "f32le", "-"]
    proc = run_ffmpeg(args)
    if proc.returncode != 0:
        raise RuntimeError(f"No se pudo decodificar el audio de {path}: "
                           + proc.stderr.decode("utf-8", "replace")[-1500:])
    a = np.frombuffer(proc.stdout, dtype=np.float32).copy()
    if channels > 1:
        a = a[: len(a) // channels * channels].reshape(-1, channels)
    return a


@dataclass
class MediaInfo:
    path: str
    duration: float = 0.0
    has_video: bool = False
    has_audio: bool = False
    video_codec: Optional[str] = None
    fps: Optional[float] = None
    audio_codec: Optional[str] = None
    audio_sr: Optional[int] = None
    audio_channels: Optional[int] = None
    creation_time: Optional[str] = None        # normalmente UTC (…Z)
    apple_creationdate: Optional[str] = None   # hora local con zona (iPhone)
    date_tag: Optional[str] = None


_DUR_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_STREAM_RE = re.compile(r"Stream #\d+:\d+\S*:\s*(Video|Audio):\s*([A-Za-z0-9_]+)(.*)")
_META_RE = re.compile(r"^\s{2,}([A-Za-z0-9_.\-]+)\s*:\s?(.*?)\s*$")


def parse_ffmpeg_info(text: str, path: str = "") -> MediaInfo:
    """Interpreta la salida de ``ffmpeg -i`` (stderr)."""
    info = MediaInfo(path=str(path))
    m = _DUR_RE.search(text)
    if m:
        info.duration = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    for line in text.splitlines():
        sm = _STREAM_RE.search(line)
        if sm:
            kind, codec, rest = sm.groups()
            if kind == "Video" and not info.has_video:
                info.has_video = True
                info.video_codec = codec
                fm = re.search(r"(\d+(?:\.\d+)?)\s*fps", rest)
                if fm:
                    info.fps = float(fm.group(1))
            elif kind == "Audio" and not info.has_audio:
                info.has_audio = True
                info.audio_codec = codec
                hm = re.search(r"(\d+)\s*Hz", rest)
                if hm:
                    info.audio_sr = int(hm.group(1))
                if re.search(r"\bmono\b", rest):
                    info.audio_channels = 1
                elif re.search(r"\bstereo\b", rest):
                    info.audio_channels = 2
                else:
                    cm = re.search(r"(\d+)\s*channels", rest)
                    if cm:
                        info.audio_channels = int(cm.group(1))
                    elif re.search(r"\b(\d)\.(\d)\b", rest):
                        a, b = re.search(r"\b(\d)\.(\d)\b", rest).groups()
                        info.audio_channels = int(a) + int(b)
            continue
        mm = _META_RE.match(line)
        if mm:
            key, val = mm.group(1).lower(), mm.group(2)
            if key == "creation_time" and info.creation_time is None:
                info.creation_time = val
            elif key == "com.apple.quicktime.creationdate" and info.apple_creationdate is None:
                info.apple_creationdate = val
            elif key == "date" and info.date_tag is None:
                info.date_tag = val
    return info


def probe(path) -> MediaInfo:
    proc = run_ffmpeg(["-i", str(path)])
    return parse_ffmpeg_info(proc.stderr.decode("utf-8", "replace"), str(path))


# ======================================================================= fechas / horas
def parse_iso(s: Optional[str]) -> Optional[dt.datetime]:
    """ISO-8601 tolerante: 2026-11-14T20:33:11+0100, …Z, fracciones de cualquier longitud."""
    if not s:
        return None
    s = s.strip().replace(" ", "T", 1) if re.match(r"\d{4}-\d{2}-\d{2} \d", s.strip()) else s.strip()
    s = re.sub(r"Z$", "+00:00", s)
    s = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", s)
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?(.*)$", s)
    if not m:
        return None
    base, frac, tz = m.groups()
    frac = (frac or "")[:7].ljust(7, "0") if frac else ""
    try:
        return dt.datetime.fromisoformat(base + frac + tz)
    except ValueError:
        try:
            return dt.datetime.fromisoformat(base + tz)
        except ValueError:
            return None


def to_local_naive(d: dt.datetime, tz_offset_hours: Optional[float]) -> dt.datetime:
    if d.tzinfo is None:
        return d
    if tz_offset_hours is not None:
        return d.astimezone(dt.timezone(dt.timedelta(hours=tz_offset_hours))).replace(tzinfo=None)
    return d.astimezone().replace(tzinfo=None)     # zona del sistema (con horario de verano)


def clip_wallclock(info: MediaInfo, tz_offset_hours: Optional[float] = None) -> Tuple[Optional[dt.datetime], str]:
    """Hora local (naive) de inicio del clip según metadatos."""
    if info.apple_creationdate:
        d = parse_iso(info.apple_creationdate)
        if d is not None:
            return d.replace(tzinfo=None), "com.apple.quicktime.creationdate"
    if info.creation_time:
        d = parse_iso(info.creation_time)
        if d is not None:
            return to_local_naive(d, tz_offset_hours), "creation_time"
    return None, "sin metadatos"


_NAME_TS_RE = re.compile(r"(20\d{2})(\d{2})(\d{2})[-_ T]?(\d{2})(\d{2})(\d{2})")


def read_bwf_origination(path) -> Optional[dt.datetime]:
    """Lee OriginationDate/Time (+TimeReference) del chunk 'bext' de un WAV BWF, si existe."""
    try:
        with open(path, "rb") as f:
            hdr = f.read(12)
            if len(hdr) < 12 or hdr[:4] not in (b"RIFF", b"RF64") or hdr[8:12] != b"WAVE":
                return None
            for _ in range(64):
                ch = f.read(8)
                if len(ch) < 8:
                    return None
                cid, size = ch[:4], struct.unpack("<I", ch[4:])[0]
                if cid == b"bext":
                    data = f.read(min(size, 602))
                    date = data[320:330].decode("ascii", "ignore").strip("\x00 ")
                    time = data[330:338].decode("ascii", "ignore").strip("\x00 ")
                    m = re.match(r"(\d{4})\D(\d{2})\D(\d{2})", date)
                    t = re.match(r"(\d{2})\D(\d{2})\D(\d{2})", time)
                    if m and t:
                        return dt.datetime(*map(int, m.groups()), *map(int, t.groups()))
                    return None
                if cid == b"data" and size == 0xFFFFFFFF:
                    return None
                f.seek(size + (size & 1), 1)
    except OSError:
        return None
    return None


def master_start_time(path, info: Optional[MediaInfo] = None,
                      tz_offset_hours: Optional[float] = None) -> Tuple[Optional[dt.datetime], str]:
    m = _NAME_TS_RE.search(Path(path).stem)
    if m:
        try:
            return dt.datetime(*map(int, m.groups())), "nombre de archivo"
        except ValueError:
            pass
    d = read_bwf_origination(path)
    if d is not None:
        return d, "BWF bext"
    if info is not None:
        for raw in (info.creation_time, info.date_tag):
            d = parse_iso(raw)
            if d is not None:
                return to_local_naive(d, tz_offset_hours), "metadatos"
    return None, "desconocida"


# ============================================================================ rasgos
def _band_matrix(nfft: int, sr: int, n_bands: int, fmin: float, fmax: float) -> np.ndarray:
    freqs = np.fft.rfftfreq(nfft, 1.0 / sr)
    edges = np.geomspace(fmin, fmax, n_bands + 1)
    W = np.zeros((len(freqs), n_bands), dtype=np.float64)
    for b in range(n_bands):
        idx = (freqs >= edges[b]) & (freqs < edges[b + 1])
        if not idx.any():
            idx[np.argmin(np.abs(freqs - 0.5 * (edges[b] + edges[b + 1])))] = True
        W[idx, b] = 1.0 / idx.sum()
    return W


def compute_features(x: np.ndarray, sr: int = ANALYSIS_SR) -> np.ndarray:
    """Rasgos (n_frames, 2*N_BANDS) a 50 fps: contraste log-espectral + flujo espectral,
    ambos centrados localmente (1 s) para eliminar ecualización y nivel."""
    x = np.asarray(x, dtype=np.float32)
    if len(x) < FEAT_NFFT:
        x = np.pad(x, (0, FEAT_NFFT - len(x)))
    frames = np.lib.stride_tricks.sliding_window_view(x, FEAT_NFFT)[::FEAT_HOP]
    n = frames.shape[0]
    win = np.hanning(FEAT_NFFT).astype(np.float32)
    W = _band_matrix(FEAT_NFFT, sr, N_BANDS, FEAT_FMIN, FEAT_FMAX)
    E = np.empty((n, N_BANDS), dtype=np.float64)
    step = 8192
    for s in range(0, n, step):
        spec = np.abs(np.fft.rfft(frames[s:s + step] * win, axis=1)) ** 2
        E[s:s + step] = spec @ W
    eps = max(1e-12, 1e-6 * float(np.mean(E)))
    logE = np.log10(E + eps)
    k = max(3, int(round(CONTRAST_WIN_S * sr / FEAT_HOP)))
    contrast = logE - uniform_filter1d(logE, size=k, axis=0, mode="nearest")
    flux = np.maximum(0.0, np.diff(logE, axis=0, prepend=logE[:1]))
    flux = flux - uniform_filter1d(flux, size=k, axis=0, mode="nearest")
    F = np.concatenate([contrast, flux], axis=1)
    F /= F.std(axis=0, keepdims=True) + 1e-6
    return F.astype(np.float32)


def coarse_ncc(Fm: np.ndarray, Fc: np.ndarray, min_overlap: float = COARSE_MIN_OVERLAP
               ) -> Tuple[np.ndarray, np.ndarray]:
    """Correlación cruzada normalizada multicanal del clip sobre todo el maestro.
    Devuelve (offsets_s, score) donde offset = segundo del maestro en que empieza el clip."""
    N, K = Fm.shape
    T = Fc.shape[0]
    pad = int(T * (1.0 - min_overlap))
    M = np.concatenate([np.zeros((pad, K), Fm.dtype), Fm, np.zeros((pad, K), Fm.dtype)])
    C = (Fc - Fc.mean(axis=0, keepdims=True)).astype(np.float64)
    L = M.shape[0]
    if L < T:
        M = np.concatenate([M, np.zeros((T - L, K), M.dtype)])
        L = T
    n = next_fast_len(L + T)
    acc = np.zeros(n // 2 + 1, dtype=np.complex128)
    for k in range(K):
        acc += rfft(M[:, k].astype(np.float64), n) * np.conj(rfft(C[:, k], n))
    corr = irfft(acc, n)[: L - T + 1]
    e = np.concatenate([[0.0], np.cumsum((M.astype(np.float64) ** 2).sum(axis=1))])
    win_e = np.maximum(e[T:] - e[:-T], 0.0)
    cnorm = math.sqrt(float((C ** 2).sum())) + 1e-9
    score = corr / (np.sqrt(win_e) * cnorm + 1e-9)
    score[win_e < 1e-6 * max(1.0, float(win_e.max()))] = 0.0
    offsets = (np.arange(L - T + 1) - pad) * FEAT_HOP / ANALYSIS_SR
    return offsets, score


def pick_peaks(scores: np.ndarray, top_k: int, min_sep_frames: int) -> List[int]:
    peaks, _ = signal.find_peaks(scores, distance=max(1, min_sep_frames))
    if len(peaks) == 0:
        return [int(np.argmax(scores))]
    order = peaks[np.argsort(scores[peaks])[::-1]]
    return [int(p) for p in order[:top_k]]


def gcc_phat_search(clip: np.ndarray, master: np.ndarray, sr: int, center_s: float,
                    search_s: float = FINE_SEARCH_S, beta: float = PHAT_BETA,
                    band: Tuple[float, float] = PHAT_BAND) -> Tuple[float, float]:
    """Busca o (s) en [center-search, center+search] tal que clip[t] ~ master[t + o].
    Devuelve (offset_s, psr). PSR = (pico - media) / std de los lóbulos laterales."""
    clip = np.asarray(clip, dtype=np.float64)
    clip = clip - clip.mean()
    L = len(clip)
    Wn = int(round(search_s * sr))
    start = int(round(center_s * sr)) - Wn
    seg = slice_padded(np.asarray(master, dtype=np.float64), start, L + 2 * Wn)
    seg = seg - seg.mean()
    n = next_fast_len(2 * L + 2 * Wn)
    G = rfft(seg, n) * np.conj(rfft(clip, n))
    freqs = np.fft.rfftfreq(n, 1.0 / sr)
    mask = (freqs >= band[0]) & (freqs <= min(band[1], 0.48 * sr))
    mag = np.abs(G)
    G = np.where(mask, G / (mag ** beta + 1e-12), 0.0)
    r = irfft(G, n)[: 2 * Wn + 1]
    k = int(np.argmax(r))
    delta = 0.0
    if 0 < k < len(r) - 1:
        y0, y1, y2 = r[k - 1], r[k], r[k + 1]
        den = y0 - 2 * y1 + y2
        if abs(den) > 1e-15:
            delta = float(np.clip(0.5 * (y0 - y2) / den, -0.5, 0.5))
    excl = max(2, int(0.005 * sr))
    side = np.concatenate([r[: max(0, k - excl)], r[k + excl + 1:]])
    if len(side) < 10:
        side = r
    psr = float((r[k] - side.mean()) / (side.std() + 1e-15))
    return (start + k + delta) / sr, psr


def estimate_drift(clip: np.ndarray, master: np.ndarray, sr: int, offset_s: float
                   ) -> Optional[Tuple[float, float, float]]:
    """Mide la deriva de reloj comparando el desfase local al inicio y al final del clip.
    Devuelve (offset_en_t0, drift (adimensional), psr_min) o None si no es fiable."""
    dur = len(clip) / sr
    if dur < DRIFT_MIN_DURATION:
        return None
    w = min(DRIFT_WIN_S, dur / 3)
    nw = int(w * sr)
    a1, a2 = 0, len(clip) - nw
    o1, p1 = gcc_phat_search(clip[a1:a1 + nw], master, sr, offset_s + a1 / sr, search_s=0.1)
    o2, p2 = gcc_phat_search(clip[a2:a2 + nw], master, sr, offset_s + a2 / sr, search_s=0.1)
    l1, l2 = o1 - a1 / sr, o2 - a2 / sr          # desfase local maestro-clip
    t1, t2 = (a1 + nw / 2) / sr, (a2 + nw / 2) / sr
    if min(p1, p2) < DRIFT_PSR_MIN:
        return None
    drift = (l2 - l1) / (t2 - t1)
    if abs(drift) * 1e6 > DRIFT_MAX_PPM:
        return None
    return l1 - drift * t1, drift, min(p1, p2)


# ====================================================================== estructuras
@dataclass
class Candidate:
    coarse_offset: float
    coarse_score: float
    offset: float = float("nan")
    psr: float = 0.0
    prior: float = 0.0
    combined: float = 0.0
    source: str = "audio"            # audio | metadatos


@dataclass
class ClipResult:
    name: str
    path: str
    duration: float
    meta_time: Optional[str] = None
    meta_source: str = ""
    meta_offset: Optional[float] = None      # hora clip - hora maestro (s), sin corregir
    expected_offset: Optional[float] = None  # tras corregir desfase de reloj
    candidates: List[Candidate] = field(default_factory=list)
    chosen: int = -1
    offset: Optional[float] = None           # segundo del maestro donde empieza el clip
    drift_ppm: float = 0.0
    drift_applied: bool = False
    psr: float = 0.0
    ratio: float = 0.0
    prior_decided: bool = False
    status: str = "PENDIENTE"
    flags: List[str] = field(default_factory=list)
    repeats: List[Dict] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)


# ================================================================ lógica de decisión
def compute_ratio(cands: Sequence[Candidate], idx: int, key: str = "psr", min_sep: float = 1.0) -> float:
    best = getattr(cands[idx], key)
    others = [getattr(c, key) for i, c in enumerate(cands)
              if i != idx and abs(c.offset - cands[idx].offset) > min_sep]
    second = max(others) if others else 0.0
    return float(best / max(second, PSR_FLOOR))


def prior_weight(offset: float, expected: Optional[float], sigma: Optional[float]) -> float:
    if expected is None or sigma is None:
        return 0.0
    return float(math.exp(-0.5 * ((offset - expected) / sigma) ** 2))


def choose_candidate(cands: Sequence[Candidate], expected: Optional[float] = None,
                     sigma: Optional[float] = None, weight: float = PRIOR_WEIGHT) -> Tuple[int, bool]:
    """Elige candidato: PSR (audio) con bonus <= ``weight`` por cercanía a la hora esperada.
    Devuelve (índice, decidido_por_prior)."""
    if not cands:
        return -1, False
    for c in cands:
        c.prior = prior_weight(c.offset, expected, sigma)
        c.combined = c.psr * (1.0 + weight * c.prior)
    by_audio = int(np.argmax([c.psr for c in cands]))
    by_comb = int(np.argmax([c.combined for c in cands]))
    flipped = by_comb != by_audio and abs(cands[by_comb].offset - cands[by_audio].offset) > 1.0
    return by_comb, flipped


@dataclass
class ClockModel:
    enabled: bool = False
    hypothesis: str = "inicio"      # la hora del vídeo marca el inicio o el final del clip
    bias: float = 0.0               # s: offset_real - offset_metadatos
    mad: float = float("nan")
    sigma: Optional[float] = None
    n_anchors: int = 0
    outliers: List[str] = field(default_factory=list)
    reason: str = ""


def meta_offset_for(r: ClipResult, hypothesis: str) -> Optional[float]:
    if r.meta_offset is None:
        return None
    return r.meta_offset - (r.duration if hypothesis == "final" else 0.0)


def estimate_clock_model(results: Sequence[ClipResult]) -> ClockModel:
    """Estima el desfase entre el reloj de los móviles y el de la grabadora a partir de
    los clips inequívocos (anclas). Robusto (mediana/MAD) y con exclusión de atípicos."""
    anchors = [r for r in results
               if r.offset is not None and r.meta_offset is not None
               and r.psr >= PSR_CONFIDENT and r.ratio >= RATIO_CONFIDENT]
    model = ClockModel(n_anchors=len(anchors))
    if len(anchors) < 2:
        model.reason = f"solo {len(anchors)} clip(s) ancla con metadatos; prior desactivado"
        return model
    best = None
    for hyp in ("inicio", "final"):
        res = np.array([r.offset - meta_offset_for(r, hyp) for r in anchors])
        med = float(np.median(res))
        mad = float(1.4826 * np.median(np.abs(res - med)))
        if best is None or mad < best[2] - 1e-6:
            best = (hyp, med, mad, res)
    hyp, med, mad, res = best
    thr = 5.0 * max(mad, 2.0)
    keep = np.abs(res - med) <= thr
    model.outliers = [anchors[i].name for i in range(len(anchors)) if not keep[i]]
    if keep.sum() >= 2:
        med = float(np.median(res[keep]))
        mad = float(1.4826 * np.median(np.abs(res[keep] - med)))
    model.hypothesis, model.bias, model.mad = hyp, med, mad
    model.n_anchors = int(keep.sum())
    if mad > PRIOR_MAX_MAD:
        model.reason = f"metadatos poco coherentes (MAD={mad:.1f}s); prior desactivado"
        return model
    model.enabled = True
    model.sigma = max(PRIOR_MIN_SIGMA, 3.0 * mad)
    model.reason = (f"{model.n_anchors} anclas, hora del vídeo = {hyp} del clip, "
                    f"desfase de reloj {med:+.1f}s, MAD {mad:.1f}s, sigma {model.sigma:.0f}s")
    return model


# ========================================================================== análisis
@dataclass
class _ClipWork:
    result: ClipResult
    audio: np.ndarray
    offsets: np.ndarray
    scores: np.ndarray


def discover_media(input_dir: Path) -> List[Tuple[Path, MediaInfo]]:
    out = []
    for p in sorted(input_dir.iterdir(), key=lambda q: q.name.lower()):
        if not p.is_file() or p.name.startswith(".") or p.suffix.lower() in {".part", ".json", ".csv", ".md", ".txt", ".npy"}:
            continue
        info = probe(p)
        if info.has_audio or info.has_video:
            out.append((p, info))
    return out


def load_master_analysis(master: Path, cache_dir: Optional[Path]) -> np.ndarray:
    st = master.stat()
    key = f"{sanitize_filename(master.stem)}_{st.st_size}_{int(st.st_mtime)}_{ANALYSIS_SR}"
    cache = cache_dir / f"master_{key}.npy" if cache_dir else None
    if cache is not None and cache.exists():
        LOG.info("Audio de análisis del maestro desde caché: %s", cache.name)
        return np.load(cache)
    LOG.info("Decodificando maestro a %d Hz mono para análisis…", ANALYSIS_SR)
    x = decode_audio(master, ANALYSIS_SR, 1)
    if cache is not None:
        cache.parent.mkdir(parents=True, exist_ok=True)
        np.save(cache, x)
    return x


def analyze_clip_audio(name: str, path: str, x: np.ndarray, m8: np.ndarray, Fm: np.ndarray,
                       top_k: Optional[int] = None) -> _ClipWork:
    """Búsqueda gruesa + refinado fino de candidatos para un clip (sin metadatos)."""
    dur = len(x) / ANALYSIS_SR
    r = ClipResult(name=name, path=path, duration=round(dur, 3))
    Fc = compute_features(x)
    offsets, scores = coarse_ncc(Fm, Fc)
    if top_k is None:
        top_k = 30 if dur < 20 else 15
    sep = int(COARSE_MIN_SEP_S * ANALYSIS_SR / FEAT_HOP)
    for p in pick_peaks(scores, top_k, sep):
        c = Candidate(coarse_offset=float(offsets[p]), coarse_score=float(scores[p]))
        c.offset, c.psr = gcc_phat_search(x, m8, ANALYSIS_SR, c.coarse_offset)
        r.candidates.append(c)
    return _ClipWork(r, x, offsets, scores)


def finalize_clip(w: _ClipWork, m8: np.ndarray, clock: ClockModel, master_dur: float) -> ClipResult:
    r, x = w.result, w.audio
    expected, sigma = None, None
    mo = meta_offset_for(r, clock.hypothesis)
    if clock.enabled and mo is not None:
        expected, sigma = mo + clock.bias, clock.sigma
        r.expected_offset = round(expected, 3)
        # candidato extra: mejor pico grueso en la ventana que sugieren los metadatos
        win = (w.offsets >= expected - 3 * sigma) & (w.offsets <= expected + 3 * sigma)
        if win.any():
            idx = np.flatnonzero(win)[int(np.argmax(w.scores[win]))]
            co = float(w.offsets[idx])
            if all(abs(c.coarse_offset - co) > 1.0 for c in r.candidates):
                c = Candidate(coarse_offset=co, coarse_score=float(w.scores[idx]), source="metadatos")
                c.offset, c.psr = gcc_phat_search(x, m8, ANALYSIS_SR, co)
                r.candidates.append(c)
    if not r.candidates:
        r.status = "NO_MATCH"
        return r
    ci, flipped = choose_candidate(r.candidates, expected, sigma)
    best = r.candidates[ci]
    r.chosen, r.offset, r.psr = ci, round(best.offset, 4), round(best.psr, 2)
    r.ratio = round(compute_ratio(r.candidates, ci), 2)
    r.prior_decided = flipped

    # Repeticiones musicales (estribillos / secciones parecidas): candidatos gruesos con
    # similitud alta pero coherencia fina baja.
    for c in r.candidates:
        if c is best or abs(c.offset - best.offset) <= 1.0:
            continue
        if c.coarse_score >= 0.7 * best.coarse_score:
            r.repeats.append({"offset": round(c.offset, 2), "ts": fmt_ts(c.offset),
                              "similitud_gruesa": round(c.coarse_score / max(best.coarse_score, 1e-9), 2),
                              "psr": round(c.psr, 1)})
    r.repeats.sort(key=lambda d: -d["similitud_gruesa"])

    # Deriva de reloj
    if r.psr >= PSR_MIN:
        d = estimate_drift(x, m8, ANALYSIS_SR, best.offset)
        if d is not None:
            off0, drift, _ = d
            r.drift_ppm = round(drift * 1e6, 1)
            if abs(drift) * r.duration * 1000 > DRIFT_APPLY_MS:
                r.drift_applied = True
                r.offset = round(off0, 4)
                r.flags.append("DERIVA_CORREGIDA")

    # Estado
    if r.psr < PSR_MIN:
        r.status = "NO_MATCH"
    elif flipped:
        r.status = "REVISAR_PRIOR"
    elif r.ratio < RATIO_AMBIGUOUS:
        r.status = "AMBIGUO"
    elif r.psr < PSR_CONFIDENT:
        r.status = "CONFIANZA_BAJA"
    else:
        r.status = "OK"

    if r.repeats:
        r.flags.append(f"REPETICIONES({len(r.repeats)})")
        r.notes.append("Hay secciones musicalmente parecidas (p. ej. estribillos) en "
                       + ", ".join(d["ts"] for d in r.repeats[:4])
                       + "; descartadas por menor coherencia de forma de onda.")
    if expected is not None and r.offset is not None and r.status != "NO_MATCH":
        if abs(r.offset - expected) > max(3 * (sigma or 0), 60.0):
            r.flags.append("METADATOS_NO_CUADRAN")
            r.notes.append(f"Los metadatos sugerían {fmt_ts(expected)}; prevalece el audio.")
    if flipped:
        alt = r.candidates[int(np.argmax([c.psr for c in r.candidates]))]
        r.notes.append(f"Audio casi empatado entre {fmt_ts(alt.offset)} (PSR {alt.psr:.1f}) y "
                       f"{fmt_ts(best.offset)} (PSR {best.psr:.1f}); desempata la fecha/hora.")
    if r.offset is not None and r.status != "NO_MATCH":
        if r.offset < 0 or r.offset + r.duration > master_dur:
            r.flags.append("COBERTURA_PARCIAL")
            r.notes.append("Parte del clip queda fuera de la grabación maestra.")
    if clock.enabled and r.name in clock.outliers:
        r.flags.append("METADATOS_ATIPICOS")
    return r


def analyze(input_dir: Path, out_dir: Path, master: Optional[Path] = None,
            tz_offset_hours: Optional[float] = None, only: Optional[Sequence[str]] = None,
            use_cache: bool = True) -> Dict:
    input_dir, out_dir = Path(input_dir), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    media = discover_media(input_dir)
    if master is None:
        audio_only = [(p, i) for p, i in media if i.has_audio and not i.has_video]
        if not audio_only:
            raise SystemExit("No se encontró audio maestro (archivo de solo audio) en " + str(input_dir))
        master = max(audio_only, key=lambda t: t[1].duration)[0]
    master = Path(master)
    minfo = probe(master)
    mstart, msrc = master_start_time(master, minfo, tz_offset_hours)
    LOG.info("Maestro: %s | %s | %s Hz, %s canales | inicio %s (%s)", master.name,
             fmt_ts(minfo.duration), minfo.audio_sr, minfo.audio_channels, mstart, msrc)

    clips = [(p, i) for p, i in media if i.has_video and p.resolve() != master.resolve()]
    if only:
        wanted = {o.lower() for o in only}
        clips = [(p, i) for p, i in clips if p.name.lower() in wanted or p.stem.lower() in wanted]
    LOG.info("%d clips de vídeo a analizar", len(clips))

    m8 = load_master_analysis(master, out_dir / "cache" if use_cache else None)
    master_dur = len(m8) / ANALYSIS_SR
    LOG.info("Calculando rasgos del maestro (%.1f min)…", master_dur / 60)
    Fm = compute_features(m8)

    works: List[_ClipWork] = []
    for n, (p, info) in enumerate(clips, 1):
        if not info.has_audio:
            r = ClipResult(name=p.name, path=str(p), duration=info.duration, status="SIN_AUDIO")
            works.append(_ClipWork(r, np.zeros(0, np.float32), np.zeros(0), np.zeros(0)))
            continue
        x = decode_audio(p, ANALYSIS_SR, 1)
        w = analyze_clip_audio(p.name, str(p), x, m8, Fm)
        wc, src = clip_wallclock(info, tz_offset_hours)
        w.result.meta_source = src
        if wc is not None:
            w.result.meta_time = wc.isoformat(sep=" ")
            if mstart is not None:
                w.result.meta_offset = round((wc - mstart).total_seconds(), 3)
        # selección provisional solo por audio (para estimar el reloj)
        ci, _ = choose_candidate(w.result.candidates)
        if ci >= 0:
            c = w.result.candidates[ci]
            w.result.offset, w.result.psr = c.offset, c.psr
            w.result.ratio = compute_ratio(w.result.candidates, ci)
        LOG.info("[%d/%d] %-45s %7.1fs  -> %s  PSR %.1f  ratio %.2f", n, len(clips), p.name[:45],
                 w.result.duration, fmt_ts(w.result.offset), w.result.psr, w.result.ratio)
        works.append(w)

    clock = estimate_clock_model([w.result for w in works if w.result.status != "SIN_AUDIO"])
    LOG.info("Modelo de reloj: %s", clock.reason)

    results: List[ClipResult] = []
    for w in works:
        if w.result.status == "SIN_AUDIO":
            results.append(w.result)
            continue
        results.append(finalize_clip(w, m8, clock, master_dur))

    report = {
        "generated": dt.datetime.now().isoformat(timespec="seconds"),
        "master": {"path": str(master), "name": master.name, "duration": round(master_dur, 3),
                   "sample_rate": minfo.audio_sr, "channels": minfo.audio_channels,
                   "codec": minfo.audio_codec, "start_time": mstart.isoformat(sep=" ") if mstart else None,
                   "start_time_source": msrc},
        "clock_model": asdict(clock),
        "parameters": {"analysis_sr": ANALYSIS_SR, "psr_min": PSR_MIN, "psr_confident": PSR_CONFIDENT,
                       "ratio_ambiguous": RATIO_AMBIGUOUS, "prior_weight": PRIOR_WEIGHT},
        "clips": [asdict(r) for r in results],
    }
    write_reports(report, out_dir)
    return report


# =========================================================================== informes
def write_reports(report: Dict, out_dir: Path) -> None:
    out_dir = Path(out_dir)
    (out_dir / "sync_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    clips = report["clips"]
    with open(out_dir / "sync_report.csv", "w", newline="", encoding="utf-8-sig") as f:
        wr = csv.writer(f, delimiter=";")
        wr.writerow(["clip", "estado", "inicio_en_maestro_s", "inicio_en_maestro", "duracion_s", "psr",
                     "ratio", "deriva_ppm", "hora_metadatos", "inicio_esperado_metadatos", "flags", "notas"])
        for c in sorted(clips, key=lambda c: (c["offset"] is None, c["offset"] or 0)):
            wr.writerow([c["name"], c["status"], c["offset"], fmt_ts(c["offset"]), c["duration"], c["psr"],
                         c["ratio"], c["drift_ppm"], c["meta_time"], fmt_ts(c["expected_offset"]),
                         " ".join(c["flags"]), " ".join(c["notes"])])
    m, ck = report["master"], report["clock_model"]
    lines = [
        "# Informe de sincronización de audio", "",
        f"- **Maestro:** `{m['name']}` — {fmt_ts(m['duration'])} — {m['sample_rate']} Hz, "
        f"{m['channels']} canal(es) — inicio {m['start_time']} ({m['start_time_source']})",
        f"- **Modelo de reloj (metadatos):** {'activo' if ck['enabled'] else 'inactivo'} — {ck['reason']}",
        f"- Generado: {report['generated']}", "",
        "Clips ordenados por su posición en el concierto (reconstruye el orden del setlist).", "",
        "| # | Clip | Estado | Inicio en maestro | Duración | PSR | Ratio | Deriva ppm | Flags |",
        "|---|------|--------|-------------------|----------|-----|-------|------------|-------|",
    ]
    for i, c in enumerate(sorted(clips, key=lambda c: (c["offset"] is None, c["offset"] or 0)), 1):
        lines.append(f"| {i} | {c['name']} | {c['status']} | {fmt_ts(c['offset'])} | {c['duration']:.1f}s | "
                     f"{c['psr']:.1f} | {c['ratio']:.2f} | {c['drift_ppm']:+.1f} | {' '.join(c['flags'])} |")
    notes = [c for c in clips if c["notes"]]
    if notes:
        lines += ["", "## Notas por clip", ""]
        for c in notes:
            lines.append(f"- **{c['name']}**: " + " ".join(c["notes"]))
    lines += ["", "## Leyenda", "",
              "- **PSR**: nitidez del pico GCC-PHAT (coherencia de forma de onda). "
              f">= {PSR_CONFIDENT:g} alta, < {PSR_MIN:g} sin coincidencia.",
              "- **Ratio**: PSR del elegido / PSR del mejor candidato alternativo. "
              f"< {RATIO_AMBIGUOUS:g} ambiguo (p. ej. estribillos casi idénticos).",
              "- **REVISAR_PRIOR**: el audio estaba casi empatado y desempató la fecha/hora.",
              "- **REPETICIONES(n)**: secciones musicalmente similares (estribillos) detectadas y descartadas."]
    (out_dir / "sync_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


# ============================================================================ render
def read_overrides(path: Optional[Path]) -> Dict[str, Dict]:
    if not path:
        return {}
    out: Dict[str, Dict] = {}
    with open(path, newline="", encoding="utf-8-sig") as f:
        sample = f.read(2048)
        f.seek(0)
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t") if sample else csv.excel
        for row in csv.DictReader(f, dialect=dialect):
            name = (row.get("clip") or "").strip()
            if not name:
                continue
            val = (row.get("offset_s") or "").strip().lower()
            entry: Dict = {"skip": val == "skip"}
            if not entry["skip"] and val:
                entry["offset"] = float(val.replace(",", "."))
            dp = (row.get("drift_ppm") or "").strip()
            if dp:
                entry["drift_ppm"] = float(dp.replace(",", "."))
            out[name.lower()] = entry
    return out


def master_peak(master: Path, block: int = 1 << 20) -> float:
    import soundfile as sf
    peak = 0.0
    for b in sf.blocks(str(master), blocksize=block, dtype="float32", always_2d=True):
        peak = max(peak, float(np.max(np.abs(b))) if b.size else 0.0)
    return peak


def build_replacement_audio(master: Path, clip_audio: np.ndarray, sr: int, offset_s: float,
                            drift: float = 0.0, ambience: float = 0.0, fill: str = "original",
                            gain: float = 1.0, fade_s: float = 0.05,
                            normalize_db: Optional[float] = None,
                            table_gain: float = 1.0) -> Tuple[np.ndarray, float]:
    """Construye el audio sustituto (n, ch) alineado con el clip.
    Devuelve (audio, fracción cubierta por el maestro)."""
    import soundfile as sf
    info = sf.info(str(master))
    frames, mch = info.frames, info.channels
    n, ch = clip_audio.shape
    rate = 1.0 + drift
    p0 = offset_s * sr
    if abs(drift) > 0:
        start = int(math.floor(p0))
        L = int(math.ceil(n * rate)) + 2
    else:
        start = int(round(p0))
        L = n
    s0, e0 = max(start, 0), min(start + L, frames)
    seg = np.zeros((L, mch), dtype=np.float32)
    if e0 > s0:
        with sf.SoundFile(str(master)) as f:
            f.seek(s0)
            seg[s0 - start:e0 - start] = f.read(e0 - s0, dtype="float32", always_2d=True)
    if mch >= ch:
        seg = seg[:, :ch] if mch > 1 or ch == 1 else seg
    else:
        seg = np.repeat(seg[:, :1], ch, axis=1)
    if seg.shape[1] != ch:
        seg = np.repeat(seg.mean(axis=1, keepdims=True), ch, axis=1)
    pos = start + np.arange(n) * (rate if abs(drift) > 0 else 1.0)
    valid = ((pos >= 0) & (pos < frames)).astype(np.float64)
    if abs(drift) > 0:
        new_len = int(round(L / rate))
        t_old = np.arange(L, dtype=np.float64)
        t_new = np.linspace(0, L - 1, new_len, dtype=np.float64)
        seg = np.stack([np.interp(t_new, t_old, seg[:, c]) for c in range(seg.shape[1])], axis=1).astype(np.float32)
    seg = slice_padded(seg, 0, n)
    seg *= np.float32(gain)
    k = max(1, int(fade_s * sr))
    g = np.convolve(valid, np.ones(k) / k, mode="same") if k > 1 else valid
    g = (g * valid).astype(np.float32)[:, None]   # fundido hacia dentro de la zona cubierta
    out = np.float32(table_gain) * g * seg
    cov = float(valid.mean())
    if ambience > 0 or (fill == "original" and cov < 1.0):
        rms_m = float(np.sqrt(np.mean(seg[valid > 0] ** 2))) if (valid > 0).any() else 0.0
        rms_o = float(np.sqrt(np.mean(clip_audio ** 2))) + 1e-12
        o = clip_audio * np.float32(rms_m / rms_o if rms_m > 0 else 1.0)
        if ambience > 0:
            out = out + np.float32(ambience) * g * o
        if fill == "original" and cov < 1.0:
            out = out + (1.0 - g) * o
    peak = float(np.max(np.abs(out))) if out.size else 0.0
    if normalize_db is not None and peak > 0:
        target = 10.0 ** (normalize_db / 20.0)
        scale = min(target / peak, 4.0)
        out *= np.float32(scale)
    elif peak > 0.999:
        out = out * np.float32(0.999 / peak)
    return out.astype(np.float32), cov


AUDIO_CODECS = {
    "aac": ["-c:a", "aac", "-b:a", "320k"],
    "alac": ["-c:a", "alac"],
    "pcm": ["-c:a", "pcm_s24le"],
}


def mux_video(video: Path, audio_wav: Path, out_path: Path, codec: str = "aac", vcodec: str = "h264") -> None:
    if vcodec == "h264":
        v_args = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "19", "-pix_fmt", "yuv420p"]
    else:
        v_args = ["-c:v", "copy"]
    args = ["-y", "-loglevel", "error", "-i", str(video), "-i", str(audio_wav),
            "-map", "0:v:0", "-map", "1:a:0", *v_args, *AUDIO_CODECS[codec],
            "-movflags", "+faststart", str(out_path)]
    run_ffmpeg(args, check=True)


def render(report: Dict, out_dir: Path, overrides: Optional[Dict[str, Dict]] = None, codec: str = "aac",
           vcodec: str = "h264", ambience: float = 0.0, table_gain: float = 1.0, fill: str = "original",
           normalize_db: Optional[float] = -1.0, gain_db: float = 0.0, statuses: Optional[Sequence[str]] = None,
           only: Optional[Sequence[str]] = None) -> List[Dict]:
    import soundfile as sf
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    overrides = overrides or {}
    master = Path(report["master"]["path"])
    sr = sf.info(str(master)).samplerate
    mch = sf.info(str(master)).channels
    gain = 10 ** (gain_db / 20)
    statuses = set(statuses or ["OK", "CONFIANZA_BAJA", "AMBIGUO", "REVISAR_PRIOR"])
    wanted = {o.lower() for o in only} if only else None
    done = []
    for c in report["clips"]:
        name = c["name"]
        if wanted and name.lower() not in wanted and Path(name).stem.lower() not in wanted:
            continue
        ov = overrides.get(name.lower()) or overrides.get(Path(name).stem.lower())
        offset, drift_ppm, status = c["offset"], (c["drift_ppm"] if c["drift_applied"] else 0.0), c["status"]
        if ov:
            if ov.get("skip"):
                LOG.info("Omitido por override: %s", name)
                continue
            if "offset" in ov:
                offset, status = ov["offset"], "OVERRIDE"
                drift_ppm = 0.0
            if "drift_ppm" in ov:
                drift_ppm = ov["drift_ppm"]
        if status != "OVERRIDE" and status not in statuses:
            LOG.info("Omitido (%s): %s", status, name)
            continue
        if offset is None:
            continue
        ext = ".mp4" if vcodec == "h264" else ".mov"
        out_path = out_dir / (sanitize_filename(Path(name).stem if Path(name).suffix.lower() in VIDEO_EXTS_HINT
                                                else name) + ext)
        if out_path.exists() and out_path.stat().st_size > 10000:
            LOG.info("Ya existe y es válido: %s", out_path.name)
            done.append({"clip": name, "output": str(out_path), "offset": offset, "coverage": 1.0, "status": status})
            continue
        ch = min(max(mch, 1), 2)
        clip_audio = decode_audio(c["path"], sr, ch)
        if clip_audio.ndim == 1:
            clip_audio = clip_audio[:, None]
        audio, cov = build_replacement_audio(master, clip_audio, sr, float(offset), drift_ppm * 1e-6,
                                             ambience=ambience, fill=fill, gain=gain,
                                             normalize_db=normalize_db, table_gain=table_gain)
        with tempfile.TemporaryDirectory() as td:
            wav = Path(td) / "audio.wav"
            sf.write(str(wav), audio, sr, subtype="FLOAT")
            mux_video(Path(c["path"]), wav, out_path, codec, vcodec)
        LOG.info("OK  %-45s inicio %s  cobertura %3.0f%%  -> %s", name[:45], fmt_ts(offset), cov * 100, out_path.name)
        done.append({"clip": name, "output": str(out_path), "offset": offset, "coverage": cov, "status": status})
    (out_dir / "render_log.json").write_text(json.dumps(done, indent=2, ensure_ascii=False), encoding="utf-8")
    return done


# ========================================================================== descarga
def download(folder_url: str, out_dir: Path, extra_ids: Sequence[str] = ()) -> List[Path]:
    import gdown
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    entries = gdown.download_folder(url=folder_url, output=str(out_dir), skip_download=True, quiet=True) or []
    items = []
    for e in entries:
        rel = getattr(e, "path", None) or getattr(e, "local_path", "")
        items.append((e.id, str(rel).replace("\\", "/").split("/")[-1]))
    for fid in extra_ids:
        if fid not in {i for i, _ in items}:
            items.append((fid, None))
    paths = []
    for fid, name in items:
        dest = out_dir / sanitize_filename(name) if name else None
        if dest is not None and dest.exists() and dest.stat().st_size > 0:
            LOG.info("Ya existe: %s", dest.name)
            paths.append(dest)
            continue
        got = gdown.download(id=fid, output=str(dest) + "/" if dest is None else str(dest), quiet=False, resume=True)
        if got:
            paths.append(Path(got))
    return paths


# =============================================================================== CLI
def _common_render_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--vcodec", choices=["h264", "copy"], default="h264",
                   help="códec de vídeo: h264 (universal, compatible con cualquier reproductor sin pantalla negra) o copy")
    p.add_argument("--overrides", type=Path, help="CSV clip,offset_s[,drift_ppm] para forzar/omitir clips")
    p.add_argument("--codec", choices=sorted(AUDIO_CODECS), default="aac", help="códec de audio de salida")
    p.add_argument("--ambience", type=float, default=0.0,
                   help="mezcla del audio original del móvil (0-1, p. ej. 0.15) para conservar público")
    p.add_argument("--fill", choices=["original", "silence"], default="original",
                   help="qué poner donde el clip excede el maestro")
    p.add_argument("--gain-db", type=float, default=0.0, help="ganancia adicional")
    p.add_argument("--only-ok", action="store_true", help="renderizar solo clips con estado OK")


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("download", help="descargar la carpeta de Google Drive")
    d.add_argument("--folder", default=DEFAULT_FOLDER_URL)
    d.add_argument("--file-id", action="append", default=[], help="ID de archivo extra a descargar")
    d.add_argument("--out", type=Path, default=Path("data/raw"))

    for name in ("analyze", "run"):
        a = sub.add_parser(name, help="analizar" if name == "analyze" else "analizar + renderizar")
        a.add_argument("--input", type=Path, default=Path("data/raw"))
        a.add_argument("--master", type=Path, help="WAV maestro (por defecto: el archivo de solo audio más largo)")
        a.add_argument("--out", type=Path, default=Path("output"))
        a.add_argument("--tz-offset", type=float, help="zona horaria (h) para creation_time UTC; por defecto la del sistema")
        a.add_argument("--clips", nargs="*", help="limitar a estos clips")
        a.add_argument("--no-cache", action="store_true")
        if name == "run":
            _common_render_args(a)

    r = sub.add_parser("render", help="reemplazar audio según un informe")
    r.add_argument("--report", type=Path, default=Path("output/sync_report.json"))
    r.add_argument("--out", type=Path, default=Path("output/videos"))
    r.add_argument("--clips", nargs="*", help="limitar a estos clips")
    _common_render_args(r)

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except Exception:
        pass

    if args.cmd == "download":
        download(args.folder, args.out, args.file_id)
        return 0
    if args.cmd in ("analyze", "run"):
        report = analyze(args.input, args.out, args.master, args.tz_offset, args.clips, not args.no_cache)
        counts: Dict[str, int] = {}
        for c in report["clips"]:
            counts[c["status"]] = counts.get(c["status"], 0) + 1
        LOG.info("Resumen: %s  -> %s", counts, Path(args.out) / "sync_report.md")
        if args.cmd == "analyze":
            return 0
        render_out = Path(args.out) / "videos"
    else:
        report = json.loads(Path(args.report).read_text(encoding="utf-8"))
        render_out = args.out
    render(report, render_out,
           overrides=read_overrides(args.overrides),
           codec=args.codec,
           vcodec=args.vcodec,
           ambience=args.ambience,
           fill=args.fill,
           gain_db=args.gain_db,
           statuses=["OK"] if args.only_ok else None,
           only=getattr(args, "clips", None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
