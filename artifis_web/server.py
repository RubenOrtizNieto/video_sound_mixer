#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
artifis_web/server.py
=====================
Servidor FastAPI local para la herramienta de sincronización de vídeo y audio Artifis.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import shutil
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import sync_concert_audio as sca
from artifis_web.pipeline import run_sync_pipeline, SyncJobResult

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
LOG = logging.getLogger("artifis.server")

if getattr(sys, "frozen", False):
    # Modo ejecutable empaquetado (PyInstaller)
    BASE_DIR = Path(sys.executable).resolve().parent
    if hasattr(sys, "_MEIPASS"):
        STATIC_DIR = Path(sys._MEIPASS) / "artifis_web" / "static"
    else:
        STATIC_DIR = BASE_DIR / "artifis_web" / "static"
else:
    # Modo desarrollo / script normal
    BASE_DIR = Path(__file__).resolve().parent.parent
    STATIC_DIR = Path(__file__).resolve().parent / "static"

UPLOAD_DIR = BASE_DIR / "uploads"
OUTPUT_DIR = BASE_DIR / "output"

UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(
    title="Artifis Audio-Video Sync Studio",
    description="Herramienta local para sincronizar vídeo y audio de mesa con mezcla y conversión a MP4 estándar.",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

executor = ThreadPoolExecutor(max_workers=2)

# Almacén de tareas en memoria
tasks_lock = asyncio.Lock()
tasks_db: Dict[str, Dict[str, Any]] = {}


class SyncRequest(BaseModel):
    mode: str = Field(default="local_folder", description="'local_folder' o 'uploaded_files'")
    session_id: Optional[str] = Field(default=None, description="ID de sesión para archivos subidos")
    folder_path: Optional[str] = Field(default="data/raw", description="Ruta de carpeta local con vídeos y audio")
    master_audio_path: Optional[str] = Field(default=None, description="Ruta específica al archivo maestro de audio")
    selected_clips: Optional[List[str]] = Field(default=None, description="Lista opcional de nombres de clips a sincronizar")
    mix_table_pct: float = Field(default=100.0, ge=0.0, le=100.0, description="Reparto de mezcla mesa (0 a 100)")
    vcodec: str = Field(default="h264", description="'h264' universal o 'copy'")
    acodec: str = Field(default="aac", description="'aac', 'alac', 'pcm'")
    custom_name: Optional[str] = Field(default=None, description="Nombre personalizado para la carpeta de salida")


class OpenFolderRequest(BaseModel):
    path: str


# ========================================================================= Rutas estáticas
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", response_class=HTMLResponse)
async def get_index():
    index_file = STATIC_DIR / "index.html"
    if not index_file.exists():
        return HTMLResponse("<h3>Artifis Web UI - static/index.html no encontrado</h3>", status_code=404)
    return HTMLResponse(index_file.read_text(encoding="utf-8"))


# ========================================================================= Información del sistema
@app.get("/api/system-info")
async def get_system_info():
    ffmpeg_ok = False
    ffmpeg_path = ""
    try:
        ffmpeg_path = sca.ffmpeg_exe()
        ffmpeg_ok = bool(ffmpeg_path and Path(ffmpeg_path).exists())
    except Exception:
        pass

    raw_exists = (BASE_DIR / "data" / "raw").exists()
    return {
        "status": "ok",
        "timestamp": dt.datetime.now().isoformat(),
        "python_version": sys.version.split()[0],
        "ffmpeg": {
            "available": ffmpeg_ok,
            "path": ffmpeg_path,
        },
        "default_local_folder": "data/raw" if raw_exists else "",
        "output_directory": str(OUTPUT_DIR),
    }


@app.get("/api/browse-folder")
async def browse_folder(path: str = Query(default="data/raw")):
    target = Path(path)
    if not target.is_absolute():
        target = BASE_DIR / target

    if not target.exists() or not target.is_dir():
        return {"exists": False, "path": str(target), "files": [], "master_candidates": []}

    media_items = []
    master_candidates = []

    for p in sorted(target.iterdir(), key=lambda q: q.name.lower()):
        if not p.is_file() or p.name.startswith(".") or p.suffix.lower() in {".part", ".json", ".csv", ".md", ".txt", ".npy"}:
            continue
        try:
            info = sca.probe(p)
            size = p.stat().st_size
            item = {
                "name": p.name,
                "path": str(p),
                "size_mb": round(size / (1024 * 1024), 2),
                "duration": round(info.duration, 2),
                "duration_formatted": sca.fmt_ts(info.duration),
                "has_video": info.has_video,
                "has_audio": info.has_audio,
                "video_codec": info.video_codec,
                "audio_codec": info.audio_codec,
            }
            if info.has_audio and not info.has_video:
                master_candidates.append(item)
            elif info.has_video:
                media_items.append(item)
        except Exception:
            continue

    # Si no se detectó audio puro, ver si hay algún wav grande
    if not master_candidates:
        for p in sorted(target.iterdir()):
            if p.suffix.lower() in (".wav", ".flac", ".mp3", ".m4a") and p.is_file():
                master_candidates.append({
                    "name": p.name,
                    "path": str(p),
                    "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
                    "duration": 0,
                    "duration_formatted": "-",
                    "has_video": False,
                    "has_audio": True,
                    "video_codec": None,
                    "audio_codec": p.suffix.lower().lstrip("."),
                })

    return {
        "exists": True,
        "path": str(target),
        "video_count": len(media_items),
        "master_count": len(master_candidates),
        "videos": media_items,
        "master_candidates": master_candidates,
    }


# ========================================================================= Carga de archivos
@app.post("/api/upload")
async def upload_files(
    session_id: Optional[str] = Form(None),
    files: List[UploadFile] = File(...),
):
    sid = session_id or str(uuid.uuid4())
    session_dir = UPLOAD_DIR / sid
    session_dir.mkdir(parents=True, exist_ok=True)

    saved_files = []
    for f in files:
        safe_name = sca.sanitize_filename(f.filename or "archivo")
        dest = session_dir / safe_name
        with open(dest, "wb") as buffer:
            shutil.copyfileobj(f.file, buffer)
        saved_files.append({"filename": safe_name, "path": str(dest), "size": dest.stat().st_size})

    return {
        "status": "success",
        "session_id": sid,
        "files_count": len(saved_files),
        "files": saved_files,
    }


# ========================================================================= Inicio de tareas
@app.post("/api/sync")
async def start_sync_job(req: SyncRequest):
    task_id = str(uuid.uuid4())
    now = dt.datetime.now()

    # Resolver lista de vídeos y maestro
    video_paths: List[Path] = []
    master_path: Optional[Path] = None

    if req.mode == "uploaded_files":
        if not req.session_id:
            raise HTTPException(status_code=400, detail="Falta session_id para modo uploaded_files.")
        sdir = UPLOAD_DIR / req.session_id
        if not sdir.exists():
            raise HTTPException(status_code=404, detail="Sesión de subida no encontrada.")

        media = sca.discover_media(sdir)
        audios = [p for p, i in media if i.has_audio and not i.has_video]
        videos = [p for p, i in media if i.has_video]

        if not audios:
            raise HTTPException(status_code=400, detail="No se encontró archivo maestro de solo audio entre los archivos subidos.")
        if not videos:
            raise HTTPException(status_code=400, detail="No se encontraron vídeos entre los archivos subidos.")

        master_path = max(audios, key=lambda p: sca.probe(p).duration)
        video_paths = videos

    else:  # local_folder
        fpath = Path(req.folder_path or "data/raw")
        if not fpath.is_absolute():
            fpath = BASE_DIR / fpath

        if not fpath.exists() or not fpath.is_dir():
            raise HTTPException(status_code=404, detail=f"La carpeta especificada no existe: {fpath}")

        media = sca.discover_media(fpath)
        if req.master_audio_path:
            mp = Path(req.master_audio_path)
            master_path = mp if mp.is_absolute() else BASE_DIR / mp
        else:
            audios = [p for p, i in media if i.has_audio and not i.has_video]
            if not audios:
                raise HTTPException(status_code=400, detail=f"No se encontró archivo de solo audio en {fpath}")
            master_path = max(audios, key=lambda p: sca.probe(p).duration)

        all_videos = [p for p, i in media if i.has_video and p.resolve() != master_path.resolve()]
        if req.selected_clips:
            selected_set = {s.lower() for s in req.selected_clips}
            video_paths = [p for p in all_videos if p.name.lower() in selected_set or p.stem.lower() in selected_set]
        else:
            video_paths = all_videos

    if not master_path or not master_path.exists():
        raise HTTPException(status_code=400, detail="No se pudo determinar el archivo de audio maestro.")

    if not video_paths:
        raise HTTPException(status_code=400, detail="No se encontraron vídeos válidos para procesar.")

    custom_out = None
    if req.custom_name:
        safe_custom = sca.sanitize_filename(req.custom_name)
        custom_out = OUTPUT_DIR / safe_custom

    task_record = {
        "task_id": task_id,
        "created_at": now.isoformat(),
        "status": "running",
        "progress": 0.0,
        "phase": "init",
        "message": "Inicializando tarea...",
        "mix_table_pct": req.mix_table_pct,
        "mix_camera_pct": 100.0 - req.mix_table_pct,
        "vcodec": req.vcodec,
        "acodec": req.acodec,
        "total_clips": len(video_paths),
        "logs": [],
        "events": [],
        "result": None,
        "error": None,
    }

    async with tasks_lock:
        tasks_db[task_id] = task_record

    # Ejecutar en hilo de fondo
    def _run_worker():
        event_queue = []

        def _prog_cb(data: Dict[str, Any]):
            task_record["progress"] = data.get("progress", task_record["progress"])
            task_record["phase"] = data.get("phase", task_record["phase"])
            task_record["message"] = data.get("message", task_record["message"])
            task_record["events"].append(data)

        def _log_cb(msg: str):
            task_record["logs"].append(f"{dt.datetime.now().strftime('%H:%M:%S')} {msg}")

        try:
            _log_cb(f"Iniciando trabajo {task_id} con {len(video_paths)} vídeos y maestro {master_path.name}")
            res = run_sync_pipeline(
                video_paths=video_paths,
                master_audio_path=master_path,
                mix_table_pct=req.mix_table_pct,
                output_root=OUTPUT_DIR,
                custom_output_dir=custom_out,
                vcodec=req.vcodec,
                acodec=req.acodec,
                progress_callback=_prog_cb,
                log_callback=_log_cb,
            )
            task_record["status"] = "completed"
            task_record["progress"] = 100.0
            task_record["message"] = res.summary_message
            task_record["result"] = asdict(res)
        except Exception as exc:
            LOG.exception("Error ejecutando pipeline de sincronización:")
            task_record["status"] = "failed"
            task_record["error"] = str(exc)
            task_record["message"] = f"Error: {exc}"
            _log_cb(f"ERROR: {exc}")

    executor.submit(_run_worker)

    return {
        "status": "started",
        "task_id": task_id,
        "clips_count": len(video_paths),
        "master": master_path.name,
        "mix_table_pct": req.mix_table_pct,
    }


# ========================================================================= Estado de tareas
@app.get("/api/tasks/{task_id}/status")
async def get_task_status(task_id: str):
    async with tasks_lock:
        task = tasks_db.get(task_id)
        if not task:
            raise HTTPException(status_code=404, detail="Tarea no encontrada.")
        # Retornar copia superficial
        return dict(task)


@app.get("/api/tasks/{task_id}/events")
async def stream_task_events(task_id: str):
    """Server-Sent Events (SSE) para streaming continuo de progreso y logs."""
    async with tasks_lock:
        if task_id not in tasks_db:
            raise HTTPException(status_code=404, detail="Tarea no encontrada.")

    async def event_generator():
        last_event_idx = 0
        last_log_idx = 0
        while True:
            async with tasks_lock:
                task = tasks_db.get(task_id)
                if not task:
                    yield f"event: error\ndata: {json.dumps({'error': 'Task not found'})}\n\n"
                    break

                events = task.get("events", [])
                logs = task.get("logs", [])
                status = task.get("status", "running")

                # Transmitir nuevos logs
                while last_log_idx < len(logs):
                    log_entry = logs[last_log_idx]
                    payload = json.dumps({"type": "log", "text": log_entry}, ensure_ascii=False)
                    yield f"data: {payload}\n\n"
                    last_log_idx += 1

                # Transmitir nuevos eventos
                while last_event_idx < len(events):
                    ev = events[last_event_idx]
                    payload = json.dumps({"type": "progress", **ev}, ensure_ascii=False)
                    yield f"data: {payload}\n\n"
                    last_event_idx += 1

                if status in ("completed", "failed"):
                    summary_payload = json.dumps({
                        "type": "final",
                        "status": status,
                        "progress": task.get("progress", 100.0),
                        "message": task.get("message", ""),
                        "result": task.get("result"),
                        "error": task.get("error"),
                    }, ensure_ascii=False)
                    yield f"data: {summary_payload}\n\n"
                    break

            await asyncio.sleep(0.5)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ========================================================================= Salidas y ejecuciones
@app.get("/api/runs")
async def list_runs():
    runs = []
    if not OUTPUT_DIR.exists():
        return {"runs": []}

    for d in sorted(OUTPUT_DIR.iterdir(), key=lambda p: p.stat().st_mtime if p.is_dir() else 0, reverse=True):
        if not d.is_dir() or d.name == "cache":
            continue
        cfg_file = d / "mix_config.json"
        if cfg_file.exists():
            try:
                cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
                runs.append({
                    "id": d.name,
                    "name": d.name,
                    "path": str(d),
                    "created_at": cfg.get("created_at") or cfg.get("timestamp"),
                    "mix_table_pct": cfg.get("mix_configuration", {}).get("table_audio_pct", 100.0),
                    "master_name": cfg.get("master_audio", {}).get("name", ""),
                    "total_clips": cfg.get("summary", {}).get("total_clips", 0),
                    "synced_clips": cfg.get("summary", {}).get("synced_clips", 0),
                    "failed_clips": cfg.get("summary", {}).get("failed_clips", 0),
                })
            except Exception:
                pass
        else:
            mp4_count = len(list(d.glob("*.mp4")))
            if mp4_count > 0:
                runs.append({
                    "id": d.name,
                    "name": d.name,
                    "path": str(d),
                    "created_at": dt.datetime.fromtimestamp(d.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
                    "mix_table_pct": 100.0,
                    "master_name": "",
                    "total_clips": mp4_count,
                    "synced_clips": mp4_count,
                    "failed_clips": 0,
                })

    return {"runs": runs}


@app.get("/api/runs/{run_id}")
async def get_run_details(run_id: str):
    rdir = OUTPUT_DIR / sca.sanitize_filename(run_id)
    if not rdir.exists() or not rdir.is_dir():
        raise HTTPException(status_code=404, detail="Directorio de ejecución no encontrado.")

    cfg_file = rdir / "mix_config.json"
    if cfg_file.exists():
        return json.loads(cfg_file.read_text(encoding="utf-8"))

    report_file = rdir / "sync_report.json"
    if report_file.exists():
        return json.loads(report_file.read_text(encoding="utf-8"))

    videos = []
    for f in sorted(rdir.glob("*.mp4")):
        videos.append({
            "clip_name": f.stem,
            "output_filename": f.name,
            "output_path": str(f),
            "file_size_bytes": f.stat().st_size,
            "status": "OK",
        })

    return {"output_directory": str(rdir), "videos": videos}


# ========================================================================= Streaming de vídeo
@app.get("/api/video/{run_id}/{filename}")
async def stream_video(run_id: str, filename: str, request: Request):
    safe_run = sca.sanitize_filename(run_id)
    safe_name = sca.sanitize_filename(filename)

    vpath = OUTPUT_DIR / safe_run / safe_name
    if not vpath.exists():
        raise HTTPException(status_code=404, detail=f"Vídeo no encontrado: {safe_name}")

    file_size = vpath.stat().st_size
    range_header = request.headers.get("Range")

    if not range_header:
        return FileResponse(
            vpath,
            media_type="video/mp4",
            headers={
                "Accept-Ranges": "bytes",
                "Content-Length": str(file_size),
            },
        )

    # Procesar Range Header (bytes=start-end)
    try:
        range_val = range_header.strip().lower().replace("bytes=", "")
        parts = range_val.split("-")
        start = int(parts[0]) if parts[0] else 0
        end = int(parts[1]) if len(parts) > 1 and parts[1] else file_size - 1
        end = min(end, file_size - 1)
        length = end - start + 1
    except Exception:
        raise HTTPException(status_code=416, detail="Range no válido")

    def _file_stream():
        with open(vpath, "rb") as f:
            f.seek(start)
            remaining = length
            chunk_size = 64 * 1024  # 64 KB
            while remaining > 0:
                read_len = min(chunk_size, remaining)
                data = f.read(read_len)
                if not data:
                    break
                remaining -= len(data)
                yield data

    return StreamingResponse(
        _file_stream(),
        status_code=206,
        media_type="video/mp4",
        headers={
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
        },
    )


# ========================================================================= Abrir carpeta en SO
@app.post("/api/open-folder")
async def open_folder(req: OpenFolderRequest):
    p = Path(req.path)
    if not p.is_absolute():
        p = BASE_DIR / p
    if not p.exists():
        raise HTTPException(status_code=404, detail=f"La ruta no existe: {p}")

    try:
        if sys.platform == "win32":
            os.startfile(str(p))
        elif sys.platform == "darwin":
            subprocess.run(["open", str(p)], check=True)
        else:
            subprocess.run(["xdg-open", str(p)], check=True)
        return {"status": "ok", "path": str(p)}
    except Exception as exc:
        return {"status": "error", "message": str(exc), "path": str(p)}
