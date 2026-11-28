#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
artifis_web/pipeline.py
=======================
Módulo de orquestación de sincronización y renderizado de clips de vídeo con pista
maestra de audio, soportando mezclas configurables (0-100% mesa / cámara) y conversión
estándar a MP4 (H.264 + AAC) compatible universalmente.
"""
from __future__ import annotations

import datetime as dt
import json
import logging
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

import numpy as np
import soundfile as sf

import sync_concert_audio as sca

LOG = logging.getLogger("artifis.pipeline")


@dataclass
class VideoOutputItem:
    clip_name: str
    source_path: str
    output_path: str
    output_filename: str
    duration: float
    offset_seconds: Optional[float]
    offset_formatted: str
    psr: float
    ratio: float
    drift_ppm: float
    status: str
    coverage: float
    file_size_bytes: int = 0
    flags: List[str] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)


@dataclass
class SyncJobResult:
    timestamp: str
    timestamp_tag: str
    output_dir: str
    mix_config_path: str
    sync_report_json_path: str
    sync_report_csv_path: str
    sync_report_md_path: str
    table_audio_pct: float
    camera_audio_pct: float
    vcodec: str
    acodec: str
    master_info: Dict[str, Any]
    total_clips: int
    synced_clips: int
    failed_clips: int
    videos: List[VideoOutputItem] = field(default_factory=list)
    status_counts: Dict[str, int] = field(default_factory=dict)
    summary_message: str = ""


def run_sync_pipeline(
    video_paths: Sequence[Path | str],
    master_audio_path: Path | str,
    mix_table_pct: float = 100.0,
    output_root: Optional[Path | str] = None,
    custom_output_dir: Optional[Path | str] = None,
    vcodec: str = "h264",
    acodec: str = "aac",
    tz_offset_hours: Optional[float] = None,
    use_cache: bool = True,
    progress_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    log_callback: Optional[Callable[[str], None]] = None,
) -> SyncJobResult:
    """
    Ejecuta el pipeline completo de análisis, sincronización y renderizado.

    :param video_paths: Lista de rutas a los clips de vídeo
    :param master_audio_path: Ruta al archivo de audio maestro (mesa de mezclas)
    :param mix_table_pct: Reparto de mezcla (0 a 100). 100 = 100% mesa, 0 = 100% cámara.
    :param output_root: Directorio base de salidas (por defecto 'output')
    :param custom_output_dir: Directorio de salida específico (si no se proporciona, crea sync_YYYYMMDD_HHMMSS)
    :param vcodec: Códec de vídeo ('h264' universal o 'copy')
    :param acodec: Códec de audio ('aac', 'alac', 'pcm')
    :param tz_offset_hours: Desfase horario opcional para creación de metadatos
    :param use_cache: Si almacena/reutiliza el audio de análisis del maestro en caché
    :param progress_callback: Función callback que recibe diccionarios de progreso
    :param log_callback: Función callback que recibe mensajes de log de texto
    """
    now = dt.datetime.now()
    timestamp_iso = now.isoformat(timespec="seconds")
    timestamp_tag = now.strftime("%Y%m%d_%H%M%S")

    def _log(msg: str) -> None:
        LOG.info(msg)
        if log_callback:
            try:
                log_callback(msg)
            except Exception:
                pass

    def _notify(phase: str, pct: float, message: str, **kwargs) -> None:
        _log(f"[{pct:.0f}%] {message}")
        if progress_callback:
            try:
                payload = {
                    "phase": phase,
                    "progress": round(pct, 1),
                    "message": message,
                    "timestamp": dt.datetime.now().isoformat(),
                    **kwargs,
                }
                progress_callback(payload)
            except Exception:
                pass

    # 1. Configuración y validaciones
    mix_table_pct = float(np.clip(mix_table_pct, 0.0, 100.0))
    camera_pct = 100.0 - mix_table_pct
    table_gain = mix_table_pct / 100.0
    ambience_gain = camera_pct / 100.0

    master_path = Path(master_audio_path).resolve()
    if not master_path.exists():
        raise FileNotFoundError(f"El archivo de audio maestro no existe: {master_path}")

    valid_clips: List[Path] = []
    for vp in video_paths:
        p = Path(vp).resolve()
        if p.exists() and p != master_path:
            valid_clips.append(p)

    if not valid_clips:
        raise ValueError("No se encontraron clips de vídeo válidos para procesar.")

    if custom_output_dir:
        out_dir = Path(custom_output_dir).resolve()
    else:
        root = Path(output_root or "output").resolve()
        out_dir = root / f"sync_{timestamp_tag}"

    out_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = out_dir.parent / "cache" if use_cache else None

    _notify(
        "init",
        2.0,
        f"Iniciando sincronización: {len(valid_clips)} clips. Mezcla: {mix_table_pct:.0f}% mesa / {camera_pct:.0f}% cámara.",
    )

    # 2. Análisis del maestro
    minfo = sca.probe(master_path)
    if not minfo.has_audio:
        raise ValueError(f"El archivo maestro {master_path.name} no contiene pistas de audio.")

    mstart, msrc = sca.master_start_time(master_path, minfo, tz_offset_hours)
    _notify(
        "master_decode",
        5.0,
        f"Cargando y decodificando audio maestro '{master_path.name}' ({sca.fmt_ts(minfo.duration)})...",
    )

    m8 = sca.load_master_analysis(master_path, cache_dir)
    master_dur = len(m8) / sca.ANALYSIS_SR

    _notify(
        "master_features",
        12.0,
        f"Extrayendo rasgos espectro-temporales del maestro ({master_dur / 60:.1f} min)...",
    )
    Fm = sca.compute_features(m8)

    # 3. Análisis de clips
    _notify("clips_analysis", 15.0, f"Analizando {len(valid_clips)} clips de vídeo...")
    works: List[sca._ClipWork] = []
    total_clips = len(valid_clips)

    for i, clip_path in enumerate(valid_clips, 1):
        step_base = 15.0 + (i - 1) / total_clips * 35.0
        cinfo = sca.probe(clip_path)

        if not cinfo.has_audio:
            _notify(
                "clips_analysis",
                step_base,
                f"[{i}/{total_clips}] {clip_path.name}: clip sin pista de audio.",
                clip=clip_path.name,
            )
            r = sca.ClipResult(
                name=clip_path.name,
                path=str(clip_path),
                duration=cinfo.duration,
                status="SIN_AUDIO",
            )
            works.append(sca._ClipWork(r, np.zeros(0, np.float32), np.zeros(0), np.zeros(0)))
            continue

        _notify(
            "clips_analysis",
            step_base,
            f"[{i}/{total_clips}] Analizando '{clip_path.name}' ({cinfo.duration:.1f}s, {cinfo.video_codec or 'video'})...",
            clip=clip_path.name,
        )
        try:
            x = sca.decode_audio(clip_path, sca.ANALYSIS_SR, 1)
            w = sca.analyze_clip_audio(clip_path.name, str(clip_path), x, m8, Fm)

            wc, src = sca.clip_wallclock(cinfo, tz_offset_hours)
            w.result.meta_source = src
            if wc is not None:
                w.result.meta_time = wc.isoformat(sep=" ")
                if mstart is not None:
                    w.result.meta_offset = round((wc - mstart).total_seconds(), 3)

            ci, _ = sca.choose_candidate(w.result.candidates)
            if ci >= 0:
                c = w.result.candidates[ci]
                w.result.offset, w.result.psr = c.offset, c.psr
                w.result.ratio = sca.compute_ratio(w.result.candidates, ci)

            works.append(w)
        except Exception as exc:
            _log(f"Error analizando audio de {clip_path.name}: {exc}")
            r = sca.ClipResult(
                name=clip_path.name,
                path=str(clip_path),
                duration=cinfo.duration,
                status="ERROR_AUDIO",
                notes=[f"Error en decodificación: {exc}"]
            )
            works.append(sca._ClipWork(r, np.zeros(0, np.float32), np.zeros(0), np.zeros(0)))

    # 4. Modelo de reloj y finalización
    _notify("clock_model", 50.0, "Evaluando coherencia de reloj y metadatos...")
    clock = sca.estimate_clock_model([w.result for w in works if w.result.status != "SIN_AUDIO"])

    results: List[sca.ClipResult] = []
    for w in works:
        if w.result.status == "SIN_AUDIO":
            results.append(w.result)
            continue
        results.append(sca.finalize_clip(w, m8, clock, master_dur))

    # Guardar informe base
    report = {
        "generated": timestamp_iso,
        "master": {
            "path": str(master_path),
            "name": master_path.name,
            "duration": round(master_dur, 3),
            "sample_rate": minfo.audio_sr,
            "channels": minfo.audio_channels,
            "codec": minfo.audio_codec,
            "start_time": mstart.isoformat(sep=" ") if mstart else None,
            "start_time_source": msrc,
        },
        "clock_model": asdict(clock),
        "parameters": {
            "analysis_sr": sca.ANALYSIS_SR,
            "psr_min": sca.PSR_MIN,
            "psr_confident": sca.PSR_CONFIDENT,
            "ratio_ambiguous": sca.RATIO_AMBIGUOUS,
            "prior_weight": sca.PRIOR_WEIGHT,
            "mix_table_pct": mix_table_pct,
            "mix_camera_pct": camera_pct,
            "vcodec": vcodec,
            "acodec": acodec,
        },
        "clips": [asdict(r) for r in results],
    }
    sca.write_reports(report, out_dir)

    # 5. Renderizado y mezcla
    _notify(
        "rendering",
        55.0,
        f"Iniciando renderizado con mezcla: {mix_table_pct:.0f}% mesa / {camera_pct:.0f}% cámara (vídeo {vcodec.upper()} MP4)...",
    )

    sf_info = sf.info(str(master_path))
    native_sr = sf_info.samplerate
    master_channels = sf_info.channels

    output_items: List[VideoOutputItem] = []
    status_counts: Dict[str, int] = {}
    synced_count = 0
    failed_count = 0

    for i, c in enumerate(results, 1):
        step_render = 55.0 + (i - 1) / total_clips * 40.0
        status_counts[c.status] = status_counts.get(c.status, 0) + 1

        clip_name = c.name
        clip_path = Path(c.path)
        offset = c.offset
        drift_ppm = c.drift_ppm if c.drift_applied else 0.0

        # Nombre de salida normalizado a mp4 estándar
        clean_stem = sca.sanitize_filename(clip_path.stem)
        out_filename = f"{clean_stem}.mp4"
        out_path = out_dir / out_filename

        if offset is None or c.status in ("NO_MATCH", "SIN_AUDIO", "ERROR_AUDIO"):
            failed_count += 1
            _notify(
                "rendering",
                step_render,
                f"[{i}/{total_clips}] Omitido render '{clip_name}': sin sincronización ({c.status}).",
                clip=clip_name,
                status=c.status,
            )
            output_items.append(
                VideoOutputItem(
                    clip_name=clip_name,
                    source_path=str(clip_path),
                    output_path="",
                    output_filename="",
                    duration=c.duration,
                    offset_seconds=None,
                    offset_formatted="-",
                    psr=c.psr,
                    ratio=c.ratio,
                    drift_ppm=c.drift_ppm,
                    status=c.status,
                    coverage=0.0,
                    flags=c.flags,
                    notes=c.notes,
                )
            )
            continue

        _notify(
            "rendering",
            step_render,
            f"[{i}/{total_clips}] Renderizando '{clip_name}' (inicio {sca.fmt_ts(offset)}, PSR {c.psr:.1f})...",
            clip=clip_name,
            status=c.status,
        )

        try:
            ch = min(max(master_channels, 1), 2)
            clip_audio = sca.decode_audio(clip_path, native_sr, ch)
            if clip_audio.ndim == 1:
                clip_audio = clip_audio[:, None]

            # Genera audio sustituto con pesos exactos de mesa y ambiente
            mixed_audio, cov = sca.build_replacement_audio(
                master=master_path,
                clip_audio=clip_audio,
                sr=native_sr,
                offset_s=float(offset),
                drift=drift_ppm * 1e-6,
                ambience=ambience_gain,
                fill="original",
                gain=1.0,
                fade_s=0.05,
                normalize_db=-1.0,
                table_gain=table_gain,
            )

            # Muxing con tempfile
            import tempfile

            with tempfile.TemporaryDirectory() as td:
                wav_temp = Path(td) / "audio_mix.wav"
                sf.write(str(wav_temp), mixed_audio, native_sr, subtype="FLOAT")
                sca.mux_video(clip_path, wav_temp, out_path, codec=acodec, vcodec=vcodec)

            size_bytes = out_path.stat().st_size if out_path.exists() else 0
            synced_count += 1

            output_items.append(
                VideoOutputItem(
                    clip_name=clip_name,
                    source_path=str(clip_path),
                    output_path=str(out_path),
                    output_filename=out_filename,
                    duration=c.duration,
                    offset_seconds=round(offset, 4),
                    offset_formatted=sca.fmt_ts(offset),
                    psr=round(c.psr, 2),
                    ratio=round(c.ratio, 2),
                    drift_ppm=round(c.drift_ppm, 1),
                    status=c.status,
                    coverage=round(cov, 3),
                    file_size_bytes=size_bytes,
                    flags=c.flags,
                    notes=c.notes,
                )
            )
        except Exception as exc:
            failed_count += 1
            _log(f"Error procesando vídeo {clip_name}: {exc}")
            output_items.append(
                VideoOutputItem(
                    clip_name=clip_name,
                    source_path=str(clip_path),
                    output_path="",
                    output_filename="",
                    duration=c.duration,
                    offset_seconds=offset,
                    offset_formatted=sca.fmt_ts(offset),
                    psr=c.psr,
                    ratio=c.ratio,
                    drift_ppm=c.drift_ppm,
                    status="ERROR_RENDER",
                    coverage=0.0,
                    flags=c.flags + ["ERROR_RENDER"],
                    notes=c.notes + [str(exc)],
                )
            )

    # 6. Generar mix_config.json en el directorio de salida
    mix_config_data = {
        "timestamp": timestamp_iso,
        "timestamp_tag": timestamp_tag,
        "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "output_directory": str(out_dir),
        "mix_configuration": {
            "table_audio_pct": mix_table_pct,
            "camera_audio_pct": camera_pct,
            "table_weight": round(table_gain, 4),
            "ambience_weight": round(ambience_gain, 4),
            "normalize_db": -1.0,
            "fill_mode": "original",
        },
        "video_encoding": {
            "video_codec": vcodec,
            "audio_codec": acodec,
            "container": "mp4",
            "universal_h264": (vcodec == "h264"),
        },
        "master_audio": {
            "path": str(master_path),
            "name": master_path.name,
            "duration": round(master_dur, 3),
            "duration_formatted": sca.fmt_ts(master_dur),
            "sample_rate": native_sr,
            "channels": master_channels,
        },
        "summary": {
            "total_clips": total_clips,
            "synced_clips": synced_count,
            "failed_clips": failed_count,
            "status_counts": status_counts,
        },
        "videos": [asdict(item) for item in output_items],
    }

    mix_config_file = out_dir / "mix_config.json"
    mix_config_file.write_text(json.dumps(mix_config_data, indent=2, ensure_ascii=False), encoding="utf-8")

    _notify(
        "completed",
        100.0,
        f"¡Completado! {synced_count}/{total_clips} vídeos convertidos y sincronizados en {out_dir.name}",
        output_dir=str(out_dir),
        summary=mix_config_data["summary"],
    )

    return SyncJobResult(
        timestamp=timestamp_iso,
        timestamp_tag=timestamp_tag,
        output_dir=str(out_dir),
        mix_config_path=str(mix_config_file),
        sync_report_json_path=str(out_dir / "sync_report.json"),
        sync_report_csv_path=str(out_dir / "sync_report.csv"),
        sync_report_md_path=str(out_dir / "sync_report.md"),
        table_audio_pct=mix_table_pct,
        camera_audio_pct=camera_pct,
        vcodec=vcodec,
        acodec=acodec,
        master_info=mix_config_data["master_audio"],
        total_clips=total_clips,
        synced_clips=synced_count,
        failed_clips=failed_count,
        videos=output_items,
        status_counts=status_counts,
        summary_message=f"Se sincronizaron con éxito {synced_count} de {total_clips} vídeos con mezcla {mix_table_pct:.0f}% mesa / {camera_pct:.0f}% cámara.",
    )
