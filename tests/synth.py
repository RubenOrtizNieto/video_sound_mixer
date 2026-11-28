"""Generadores de señales sintéticas que imitan un concierto y su grabación con móvil."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Tuple

import numpy as np
from scipy import signal

SCALE = [220.0, 246.9, 261.6, 293.7, 329.6, 349.2, 392.0, 440.0, 493.9, 523.3, 587.3, 659.3]


def make_melody(rng: np.random.Generator, length_s: float, step: float = 0.25) -> List[Tuple[float, float, float]]:
    notes, t = [], 0.0
    while t < length_s - step:
        dur = step * rng.choice([1, 1, 2])
        notes.append((t, float(rng.choice(SCALE)), float(dur)))
        t += dur
    return notes


def synth_section(melody, length_s: float, sr: int, rng: np.random.Generator,
                  jitter_s: float = 0.0, amp_jitter_db: float = 0.0) -> np.ndarray:
    n = int(length_s * sr)
    y = np.zeros(n)
    for onset, freq, dur in melody:
        on = onset + (rng.uniform(-jitter_s, jitter_s) if jitter_s else 0.0)
        a = 0.15 * 10 ** ((rng.uniform(-amp_jitter_db, amp_jitter_db) if amp_jitter_db else 0.0) / 20)
        i0 = max(0, int(on * sr))
        m = min(int((dur + 0.3) * sr), n - i0)
        if m <= 0:
            continue
        t = np.arange(m) / sr
        env = np.minimum(1.0, t / 0.01) * np.exp(-t * 4.0)
        tone = sum((0.6 ** h) * np.sin(2 * np.pi * freq * (h + 1) * t + rng.uniform(0, 2 * np.pi))
                   for h in range(5))
        y[i0:i0 + m] += a * env * tone
    # percusión (caja) cada 0.5 s
    beat = 0.5
    for k in range(int(length_s / beat)):
        on = k * beat + (rng.uniform(-jitter_s, jitter_s) if jitter_s else 0.0)
        i0 = max(0, int(on * sr))
        m = min(int(0.12 * sr), n - i0)
        if m > 0:
            y[i0:i0 + m] += 0.08 * rng.standard_normal(m) * np.exp(-np.arange(m) / (0.03 * sr))
    return y


def colored_noise(n: int, sr: int, rng: np.random.Generator, level: float) -> np.ndarray:
    x = rng.standard_normal(n)
    b, a = signal.butter(1, 800, fs=sr)
    x = signal.lfilter(b, a, x)
    x = x / (x.std() + 1e-12) * level
    # aplausos/gritos esporádicos
    for _ in range(int(n / sr / 2)):
        i0 = int(rng.integers(0, max(1, n - sr // 4)))
        m = min(int(0.2 * sr), n - i0)
        x[i0:i0 + m] += level * 3 * rng.standard_normal(m) * np.hanning(m)
    return x


@dataclass
class Concert:
    sr: int
    audio: np.ndarray
    chorus_starts: List[float] = field(default_factory=list)
    chorus_len: float = 0.0


def make_concert(sr: int = 8000, seed: int = 1, n_chorus: int = 3, chorus_len: float = 8.0,
                 verse_len: float = 10.0, jitter_s: float = 0.02, amp_jitter_db: float = 1.5,
                 crowd_level: float = 0.01, identical_choruses: bool = False) -> Concert:
    """Intro, (estrofa, estribillo) x n, outro. Los estribillos comparten melodía."""
    rng = np.random.default_rng(seed)
    chorus_mel = make_melody(rng, chorus_len)
    parts, starts, t = [], [], 0.0
    fixed_chorus = synth_section(chorus_mel, chorus_len, sr, np.random.default_rng(seed + 99)) \
        if identical_choruses else None
    for i in range(n_chorus):
        verse = synth_section(make_melody(rng, verse_len), verse_len, sr, rng)
        parts.append(verse)
        t += verse_len
        starts.append(t)
        if identical_choruses:
            parts.append(fixed_chorus.copy())
        else:
            parts.append(synth_section(chorus_mel, chorus_len, sr, rng, jitter_s, amp_jitter_db))
        t += chorus_len
    parts.append(synth_section(make_melody(rng, 6.0), 6.0, sr, rng))
    y = np.concatenate(parts)
    if crowd_level > 0 and not identical_choruses:
        y = y + colored_noise(len(y), sr, rng, crowd_level)
    return Concert(sr=sr, audio=y.astype(np.float32), chorus_starts=starts, chorus_len=chorus_len)


def phone_degrade(x: np.ndarray, sr: int, seed: int = 7, snr_db: float = 12.0, drive: float = 2.5,
                  gain: float = 0.6, reverb: float = 0.05) -> np.ndarray:
    """Simula un móvil en la sala: paso-banda, reverberación, ruido propio, saturación (AGC)."""
    rng = np.random.default_rng(seed)
    sos = signal.butter(4, [180, min(6000, 0.45 * sr)], btype="bandpass", fs=sr, output="sos")
    y = signal.sosfilt(sos, x)
    n_ir = int(0.35 * sr)
    # cola difusa; reverb=0.05 -> energía ~0.7x la del directo (sala/PA cercano),
    # reverb=0.25 -> sala muy reverberante (D/R ~ -12 dB)
    ir = rng.standard_normal(n_ir) * np.exp(-np.arange(n_ir) / (0.07 * sr)) * reverb * np.sqrt(8000 / sr)
    ir[0] = 1.0
    y = signal.fftconvolve(y, ir)[: len(y)]
    p = np.mean(y ** 2) + 1e-12
    noise = colored_noise(len(y), sr, rng, 1.0)
    noise *= np.sqrt(p / 10 ** (snr_db / 10)) / (noise.std() + 1e-12)
    y = y + noise
    y = np.tanh(drive * y / (np.abs(y).max() + 1e-12))
    return (gain * y / np.abs(y).max()).astype(np.float32)


def resample_by(x: np.ndarray, factor: float) -> np.ndarray:
    """Re-muestrea simulando un reloj más rápido/lento (factor = 1 + drift)."""
    n_out = int(round(len(x) / factor))
    t_out = np.arange(n_out) * factor
    return np.interp(t_out, np.arange(len(x)), x).astype(np.float32)
