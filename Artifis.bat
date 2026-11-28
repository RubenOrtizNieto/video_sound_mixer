@echo off
setlocal enabledelayedexpansion

title Artifis - Studio de Sincronizacion de Video y Audio
cd /d "%~dp0"

echo ======================================================================
echo   🎬 ARTIFIS - Studio de Sincronizacion de Video y Audio
echo ======================================================================
echo Directorio base: %CD%

:: 1. Comprobar si existe el entorno virtual .venv
if not exist ".venv\Scripts\python.exe" (
    echo.
    echo [Bootstrap] No se encontro entorno virtual .venv. Creando entorno...
    
    :: Buscar Python en el sistema
    set "PY_CMD="
    where py >nul 2>nul && set "PY_CMD=py -3"
    if not defined PY_CMD (
        where python >nul 2>nul && set "PY_CMD=python"
    )

    if not defined PY_CMD (
        echo [ERROR CRITICO] No se encontro Python en el PATH del sistema.
        echo Por favor instala Python 3 (version 3.9 o superior) desde python.org
        echo y asegurate de marcar "Add Python to PATH" durante la instalacion.
        pause
        exit /b 1
    )

    echo Utilizando: !PY_CMD!
    !PY_CMD! -m venv .venv
    if not exist ".venv\Scripts\python.exe" (
        echo [ERROR] No se pudo crear el entorno virtual .venv
        pause
        exit /b 1
    )
    echo [Bootstrap] Entorno .venv creado con exito.
)

:: 2. Comprobar e instalar dependencias necesarias
echo.
echo [Bootstrap] Verificando dependencias en .venv...
".venv\Scripts\python.exe" -c "import fastapi, uvicorn, soundfile, scipy, numpy, imageio_ffmpeg" >nul 2>nul
if errorlevel 1 (
    echo [Bootstrap] Faltan librerias requeridas. Instalando desde requirements.txt...
    echo Esto se realiza una sola vez. Por favor espera...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ADVERTENCIA] La instalacion de dependencias genero alguna advertencia.
    )
)

:: 3. Iniciar la aplicacion
echo.
echo [Artifis] Iniciando servidor web y abriendo interfaz...
echo.
".venv\Scripts\python.exe" app.py %*

if errorlevel 1 (
    echo.
    echo La aplicacion ha finalizado con codigo de error.
    pause
)
