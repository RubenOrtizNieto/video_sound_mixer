#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
app.py
======
Lanzador principal de la aplicación web local Artifis.
Inicia el servidor local y abre la interfaz web en el navegador.

Uso:
    python app.py
    python app.py --port 8080 --no-browser
"""
from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

# Asegurar que el directorio de trabajo es la raíz del proyecto
if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).resolve().parent
else:
    BASE_DIR = Path(__file__).resolve().parent

os.chdir(str(BASE_DIR))
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import uvicorn


def is_port_available(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def find_available_port(host: str, start_port: int, max_attempts: int = 50) -> int:
    for port in range(start_port, start_port + max_attempts):
        if is_port_available(host, port):
            return port
    return start_port


def open_browser_delayed(url: str, delay: float = 1.0) -> None:
    def _open():
        time.sleep(delay)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    t = threading.Thread(target=_open, daemon=True)
    t.start()


def main():
    parser = argparse.ArgumentParser(
        description="Artifis — Estudio local de sincronización de vídeo y audio con interfaz web",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("--host", default="127.0.0.1", help="Dirección host del servidor local")
    parser.add_argument("--port", type=int, default=8000, help="Puerto del servidor local (busca el siguiente libre si está ocupado)")
    parser.add_argument("--no-browser", action="store_true", help="No abrir automáticamente el navegador")
    parser.add_argument("--reload", action="store_true", help="Recargar automáticamente al detectar cambios")

    args = parser.parse_args()

    port = args.port
    if not is_port_available(args.host, port):
        free_port = find_available_port(args.host, port)
        print(f"[AVISO] El puerto {port} está ocupado. Usando puerto libre alternativo: {free_port}")
        port = free_port

    url = f"http://{args.host}:{port}"

    print("=" * 70)
    print("  🎬 ARTIFIS — Studio de Sincronización y Mezcla de Vídeo y Audio")
    print("=" * 70)
    print(f"  • Servidor web iniciado en: {url}")
    print(f"  • Directorio base: {BASE_DIR}")
    print(f"  • Host: {args.host} | Puerto: {port}")
    print("  • Presiona Ctrl+C en esta consola para detener el servidor")
    print("=" * 70)

    if not args.no_browser:
        open_browser_delayed(url, delay=1.2)

    try:
        from artifis_web.server import app as fastapi_app
        uvicorn.run(
            fastapi_app,
            host=args.host,
            port=port,
            reload=args.reload,
            log_level="info",
        )
    except KeyboardInterrupt:
        print("\nServidor Artifis detenido por el usuario.")


if __name__ == "__main__":
    main()
