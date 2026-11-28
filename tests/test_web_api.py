"""
tests/test_web_api.py
=====================
Tests para la API REST y endpoints del servidor web artifis_web.server.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from artifis_web.server import app

client = TestClient(app)


def test_get_index():
    response = client.get("/")
    assert response.status_code == 200
    assert "Artifis" in response.text
    assert "text/html" in response.headers["content-type"]


def test_get_system_info():
    response = client.get("/api/system-info")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert "ffmpeg" in data
    assert data["ffmpeg"]["available"] is True


def test_browse_folder_existing():
    response = client.get("/api/browse-folder?path=data/raw")
    assert response.status_code == 200
    data = response.json()
    assert data["exists"] is True
    assert data["video_count"] > 0
    assert data["master_count"] > 0
    assert any(m["name"].endswith(".wav") for m in data["master_candidates"])


def test_browse_folder_non_existent():
    response = client.get("/api/browse-folder?path=carpeta_inexistente_12345")
    assert response.status_code == 200
    data = response.json()
    assert data["exists"] is False


def test_list_runs():
    response = client.get("/api/runs")
    assert response.status_code == 200
    data = response.json()
    assert "runs" in data
    assert isinstance(data["runs"], list)


def test_sync_validation_error():
    # Modo subida sin session_id
    response = client.post("/api/sync", json={"mode": "uploaded_files"})
    assert response.status_code == 400

    # Modo carpeta con ruta inexistente
    response = client.post("/api/sync", json={"mode": "local_folder", "folder_path": "ruta_falsa_999"})
    assert response.status_code == 404


def test_open_folder_invalid():
    response = client.post("/api/open-folder", json={"path": "ruta_falsa_999"})
    assert response.status_code == 404


def test_sync_task_lifecycle_and_asdict(tmp_path):
    import time
    import soundfile as sf
    import sync_concert_audio as sca
    from synth import make_concert, phone_degrade

    sr = 8000
    c = make_concert(sr=sr, seed=12, n_chorus=1, chorus_len=3.0, verse_len=4.0)
    test_dir = tmp_path / "sync_api_test"
    test_dir.mkdir(parents=True, exist_ok=True)

    master = test_dir / "R_20261114-120000.wav"
    sf.write(str(master), c.audio, sr, subtype="FLOAT")

    clip_audio = phone_degrade(c.audio[int(3 * sr): int(6 * sr)], sr, seed=33)
    clip_wav = test_dir / "clip_tmp.wav"
    sf.write(str(clip_wav), clip_audio, sr, subtype="FLOAT")

    clip_mov = test_dir / "TEST_CLIP.MOV"
    sca.run_ffmpeg([
        "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", "testsrc=size=160x120:rate=25:duration=3.000",
        "-i", str(clip_wav),
        "-map", "0:v", "-map", "1:a",
        "-c:v", "mpeg4", "-q:v", "5",
        "-c:a", "aac", "-b:a", "128k",
        "-shortest", str(clip_mov)
    ], check=True)

    res = client.post("/api/sync", json={
        "mode": "local_folder",
        "folder_path": str(test_dir),
        "mix_table_pct": 50.0,
        "vcodec": "h264",
    })
    assert res.status_code == 200
    task_id = res.json()["task_id"]

    # Poll status until finished
    for _ in range(40):
        time.sleep(0.5)
        st = client.get(f"/api/tasks/{task_id}/status").json()
        if st["status"] in ("completed", "failed"):
            break

    assert st["status"] == "completed"
    assert st["result"] is not None
    assert st["result"]["table_audio_pct"] == 50.0
    assert len(st["result"]["videos"]) == 1

