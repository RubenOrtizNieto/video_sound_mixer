"""
artifis_web package
Herramienta de sincronización y mezcla de vídeo y audio con interfaz web local.
"""
from artifis_web.pipeline import run_sync_pipeline, SyncJobResult

__all__ = ["run_sync_pipeline", "SyncJobResult"]
