#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
launcher.py
===========
Lanzador y autoinstalador de Artifis.
Comprueba o crea el entorno virtual (.venv), instala los paquetes necesarios de
requirements.txt si faltan y arranca la aplicación con rutas 100% relativas.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def find_system_python() -> Optional[str]:
    # 1. Comprobar ejecutable actual si no es frozen
    if not getattr(sys, "frozen", False) and sys.executable:
        return sys.executable

    # 2. Comprobar py launcher de Windows
    py_launcher = shutil.which("py")
    if py_launcher:
        return py_launcher

    # 3. Comprobar python en PATH
    python_exe = shutil.which("python")
    if python_exe:
        return python_exe

    python3_exe = shutil.which("python3")
    if python3_exe:
        return python3_exe

    # 4. Rutas comunes de Windows
    local_app_data = os.environ.get("LOCALAPPDATA", "")
    if local_app_data:
        programs = Path(local_app_data) / "Programs" / "Python"
        if programs.exists():
            for pdir in sorted(programs.iterdir(), reverse=True):
                candidate = pdir / "python.exe"
                if candidate.exists():
                    return str(candidate)

    return None


def ensure_venv(base_dir: Path) -> Path:
    venv_dir = base_dir / ".venv"
    if sys.platform == "win32":
        venv_python = venv_dir / "Scripts" / "python.exe"
    else:
        venv_python = venv_dir / "bin" / "python"

    if venv_python.exists():
        return venv_python

    print("\n[Artifis Bootstrap] Creando entorno virtual .venv...")
    sys_py = find_system_python()
    if not sys_py:
        print("\n[ERROR CRÍTICO] No se encontró Python 3 instalado en el sistema.")
        print("Por favor instala Python 3 (versión 3.9 o superior) desde https://www.python.org y asegúrate de marcar 'Add Python to PATH'.")
        input("\nPresiona Enter para salir...")
        sys.exit(1)

    cmd = [sys_py, "-m", "venv", str(venv_dir)]
    print(f"Ejecutando: {' '.join(cmd)}")
    res = subprocess.run(cmd)
    if res.returncode != 0 or not venv_python.exists():
        print(f"[ERROR] No se pudo crear el entorno virtual en {venv_dir}")
        input("\nPresiona Enter para salir...")
        sys.exit(1)

    print("[Artifis Bootstrap] Entorno .venv creado correctamente.")
    return venv_python


def check_and_install_dependencies(venv_python: Path, base_dir: Path) -> None:
    req_file = base_dir / "requirements.txt"
    if not req_file.exists():
        return

    # Verificar si las librerías clave ya están instaladas
    check_code = "import fastapi, uvicorn, soundfile, scipy, numpy, imageio_ffmpeg"
    res = subprocess.run([str(venv_python), "-c", check_code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if res.returncode == 0:
        return

    print("\n[Artifis Bootstrap] Instalando o actualizando dependencias en .venv desde requirements.txt...")
    print("Esto solo se ejecuta la primera vez o si faltan paquetes. Por favor espera...")

    # Actualizar pip primero
    subprocess.run([str(venv_python), "-m", "pip", "install", "--upgrade", "pip"], check=False)

    # Instalar requirements.txt
    cmd = [str(venv_python), "-m", "pip", "install", "-r", str(req_file)]
    res = subprocess.run(cmd)
    if res.returncode != 0:
        print("\n[ADVERTENCIA] La instalación de dependencias reportó advertencias o errores.")
        print("Si la aplicación no inicia, revisa tu conexión a internet o los paquetes de requirements.txt.")


def main():
    base_dir = get_base_dir()
    os.chdir(str(base_dir))

    print("=" * 70)
    print("   🎬 ARTIFIS — Lanzador Automático de Entorno y Aplicación")
    print("=" * 70)
    print(f"Directorio de trabajo: {base_dir}")

    venv_python = ensure_venv(base_dir)
    check_and_install_dependencies(venv_python, base_dir)

    app_script = base_dir / "app.py"
    if not app_script.exists():
        print(f"[ERROR] No se encontró el script principal app.py en {base_dir}")
        input("\nPresiona Enter para salir...")
        sys.exit(1)

    print("\n[Artifis] Iniciando servidor web y abriendo interfaz...")
    # Reenviar los argumentos que se le hayan pasado al launcher
    launch_cmd = [str(venv_python), str(app_script), *sys.argv[1:]]
    try:
        proc = subprocess.run(launch_cmd)
        sys.exit(proc.returncode)
    except KeyboardInterrupt:
        print("\nArtifis cerrado por el usuario.")


if __name__ == "__main__":
    main()
