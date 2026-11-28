"""
tests/test_web_pipeline.py
==========================
Tests para el módulo de orquestación de la aplicación web artifis_web.pipeline.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import sync_concert_audio as sca
from artifis_web.pipeline import run_sync_pipeline
from synth import make_concert, phone_degrade

SR = 16000


@pytest.fixture
def mini_concert_data(tmp_path):
    """Crea un concierto sintético corto de 14 s y un clip de 4 s que empieza en t=4.0s."""
    c = make_concert(sr=SR, seed=42, n_chorus=1, chorus_len=4.0, verse_len=5.0)
    master_wav = tmp_path / "R_20261114-130000.wav"
    sf.write(str(master_wav), c.audio, SR, subtype="FLOAT")

    clip_offset = 4.0
    clip_dur = 4.0
    seg = c.audio[int(clip_offset * SR): int((clip_offset + clip_dur) * SR)]
    phone_audio = phone_degrade(seg, SR, seed=99, snr_db=15.0)

    # Vídeo sintético con lavfi testsrc
    clip_wav = tmp_path / "clip_temp.wav"
    sf.write(str(clip_wav), phone_audio, SR, subtype="FLOAT")

    clip_video = tmp_path / "CLIP_TEST.MOV"
    sca.run_ffmpeg([
        "-y", "-loglevel", "error",
        "-f", "lavfi", "-i", f"testsrc=size=160x120:rate=25:duration={clip_dur:.3f}",
        "-i", str(clip_wav),
        "-map", "0:v", "-map", "1:a",
        "-c:v", "mpeg4", "-q:v", "5",
        "-c:a", "aac", "-b:a", "128k",
        "-shortest",
        str(clip_video),
    ], check=True)

    return master_wav, clip_video, clip_offset


def test_pipeline_default_100_percent_mix(mini_concert_data, tmp_path):
    master_wav, clip_video, expected_offset = mini_concert_data
    out_root = tmp_path / "test_output"

    progress_events = []
    log_messages = []

    result = run_sync_pipeline(
        video_paths=[clip_video],
        master_audio_path=master_wav,
        mix_table_pct=100.0,
        output_root=out_root,
        vcodec="h264",
        acodec="aac",
        progress_callback=lambda d: progress_events.append(d),
        log_callback=lambda m: log_messages.append(m),
    )

    # 1. Comprobar salida y timestamp
    out_dir = Path(result.output_dir)
    assert out_dir.exists()
    assert out_dir.name.startswith("sync_")

    # 2. Comprobar mix_config.json
    cfg_file = Path(result.mix_config_path)
    assert cfg_file.exists()
    cfg = json.loads(cfg_file.read_text(encoding="utf-8"))

    assert cfg["mix_configuration"]["table_audio_pct"] == 100.0
    assert cfg["mix_configuration"]["camera_audio_pct"] == 0.0
    assert cfg["video_encoding"]["video_codec"] == "h264"
    assert cfg["summary"]["synced_clips"] == 1
    assert cfg["summary"]["total_clips"] == 1

    # 3. Comprobar informe sync_report
    assert Path(result.sync_report_json_path).exists()
    assert Path(result.sync_report_csv_path).exists()
    assert Path(result.sync_report_md_path).exists()

    # 4. Comprobar vídeo generado
    assert len(result.videos) == 1
    v = result.videos[0]
    assert v.status == "OK"
    assert v.offset_seconds == pytest.approx(expected_offset, abs=0.05)
    assert v.output_filename == "CLIP_TEST.mp4"

    mp4_path = Path(v.output_path)
    assert mp4_path.exists()
    assert mp4_path.stat().st_size > 1000

    info = sca.probe(mp4_path)
    assert info.has_video and info.has_audio
    assert info.video_codec == "h264"
    assert info.audio_codec == "aac"

    # 5. Comprobar callbacks
    assert len(progress_events) > 0
    assert any(ev.get("phase") == "completed" for ev in progress_events)
    assert len(log_messages) > 0


def test_pipeline_custom_mix_and_name(mini_concert_data, tmp_path):
    master_wav, clip_video, expected_offset = mini_concert_data
    custom_dir = tmp_path / "my_custom_concert_sync"

    result = run_sync_pipeline(
        video_paths=[clip_video],
        master_audio_path=master_wav,
        mix_table_pct=80.0,
        custom_output_dir=custom_dir,
        vcodec="h264",
    )

    assert Path(result.output_dir) == custom_dir.resolve()
    assert result.table_audio_pct == 80.0
    assert result.camera_audio_pct == 20.0

    cfg = json.loads(Path(result.mix_config_path).read_text(encoding="utf-8"))
    assert cfg["mix_configuration"]["table_audio_pct"] == 80.0
    assert cfg["mix_configuration"]["camera_audio_pct"] == 20.0
    assert cfg["mix_configuration"]["ambience_weight"] == 0.2
    assert cfg["mix_configuration"]["table_weight"] == 0.8
