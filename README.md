# 🎬 Artifis — Video & Sound Sync Studio

[![Python 3.9+](https://img.shields.io/badge/python-3.9+-blue.svg)](https://www.python.org/downloads/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-009688.svg)](https://fastapi.tiangolo.com)
[![FFmpeg](https://img.shields.io/badge/FFmpeg-Universal%20H.264-green.svg)](https://ffmpeg.org)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**Artifis** es una solución integral y autónoma para **sincronizar y mezclar con precisión milimétrica vídeos y clips grabados en directo (conciertos, eventos, conferencias) con una pista de audio maestra de alta calidad grabada en mesa de mezclas o grabadora multicanal.**

Incluye una **interfaz web local moderna, reactiva y alojada 100% en local**, con selector dinámico de reparto de mezcla (0% a 100%), previsualización de vídeo en streaming, y conversión automática de formatos complejos (HEVC / HVOC de iPhone) a **MP4 estándar universal (H.264 + AAC)**.

---

## 🌟 Características Principales

- **⚡ Precisión sub-muestra con DSP avanzado:**
  - Búsqueda espectro-temporal gruesa por correlación cruzada FFT normalizada (50 fps, 16 bandas de contraste log-espectral y flujo) inmune a la compresión dinámica (AGC) y ecualización de teléfonos móviles.
  - Refinado fino con **GCC-PHAT** en la forma de onda acústica con interpolación parabólica y métrica de nitidez **PSR** (*Peak-to-Sidelobe Ratio*).
  - Desempate fiable de estribillos musicales y secciones repetidas mediante análisis de ratio y modelo de reloj con metadatos.
  - Detección y compensación automática de **deriva de reloj (*clock drift*)** en partes por millón (ppm).
- **🎛️ Reparto de Mezcla Configurable (0% a 100%):**
  - **100% Mesa (Por defecto):** Audio oficial puro de estudio/mesa, eliminando el ruido ambiente.
  - **85% Mesa / 15% Cámara (Recomendado para directos):** Nitidez y claridad de los instrumentos con la atmósfera, aplausos y respuesta del público captada por los móviles.
  - **50% / 50%:** Mezcla híbrida balanceada con nivelación RMS automática y protección contra saturación digital (-1.0 dBFS).
- **🎞️ Conversión Universal a MP4 Estándar:**
  - Resuelve de raíz el problema de la **pantalla negra** de vídeos de iPhone (HEVC / Dolby Vision HLG) en reproductores de Windows o navegadores web, convirtiéndolos a H.264 (`yuv420p` + `aac` + `faststart`).
- **🚀 Despliegue en 1 Clic Portátil:**
  - Rutas 100% relativas.
  - Detección y creación automática del entorno virtual `.venv`.
  - Auto-instalación desatendida de dependencias desde `requirements.txt`.
  - Búsqueda inteligente de puertos libres si el puerto 8000 está ocupado.
- **📖 Manual y Guía de Diagnóstico In-App:**
  - Documentación técnica, manual de usuario y guía de solución de problemas accesible directamente desde la barra superior de la web.
- **📁 Carpetas de Salida Versionadas con Timestamp:**
  - Cada ejecución crea `output/sync_YYYYMMDD_HHMMSS/` con `mix_config.json`, informes técnicos (`.json`, `.csv`, `.md`) y los vídeos generados.

---

## 🚀 Inicio Rápido

### Opción 1: Con el Lanzador de 1 Clic (Windows)
Simplemente haz doble clic en:
- **`Artifis.exe`** o **`Artifis.bat`**

El lanzador se encargará de:
1. Comprobar / crear el entorno `.venv`.
2. Instalar las dependencias que falten.
3. Iniciar el servidor local y abrir automáticamente tu navegador en `http://127.0.0.1:8000`.

### Opción 2: Desde Terminal / Consola

```bash
# 1. Clonar el repositorio
git clone https://github.com/RubenOrtizNieto/video_sound_mixer.git
cd video_sound_mixer

# 2. Crear entorno virtual e instalar dependencias
python -m venv .venv
.\.venv\Scripts\activate     # En Windows
# source .venv/bin/activate  # En Linux/macOS
pip install -r requirements.txt

# 3. Iniciar la aplicación
python app.py
```

Opciones de línea de comandos en `app.py`:
```bash
python app.py --port 8080 --no-browser
```

---

## 🖥️ Interfaz Web

La interfaz web ofrece:
1. **Selector de Medios:**
   - **Carpeta Local:** Escanea al instante carpetas locales (ej. `data/raw`) sin subir archivos por red.
   - **Subida Drag & Drop:** Arrastra archivos de vídeo (MOV, MP4, HEVC, etc.) y la pista WAV/FLAC maestra.
2. **Control Deslizante de Mezcla:**
   - Slider dual interactivo con barra visual de proporción (verde para mesa, naranja para ambiente).
   - Botones de preajuste rápido (`100% Mesa`, `85/15 Concierto`, `50/50 Equilibrado`, `0% Cámara`).
3. **Selector de Códec de Vídeo:**
   - `H.264 Universal` (ultrafast CRF 19) o `Copia Directa`.
4. **Terminal de Logs y Progreso en Tiempo Real:**
   - Transmisión continua mediante *Server-Sent Events* (SSE).
5. **Reproductor y Tabla de Resultados:**
   - Reproductor HTML5 integrado con soporte de streaming *Range Requests* (HTTP 206) para verificar de inmediato el sincronismo visual y auditivo.
   - Botón directo para abrir la carpeta generada en el explorador de archivos.
6. **Historial de Ejecuciones:**
   - Acceso a todas las carpetas generadas con timestamp, sus configuraciones `mix_config.json` y sus vídeos.

---

## 📁 Estructura del Proyecto

```
video_sound_mixer/
├── Artifis.exe                 # Lanzador ejecutable nativo para Windows (1 clic)
├── Artifis.bat                 # Script de arranque y bootstrap automático para Windows
├── app.py                      # Punto de entrada principal del servidor FastAPI/Uvicorn
├── launcher.py                 # Lógica de autoinstalación en .venv y arranque
├── sync_concert_audio.py       # Motor matemático DSP (FFT, GCC-PHAT, PSR, Clock Drift)
├── requirements.txt            # Dependencias del proyecto
├── pytest.ini                  # Configuración de pruebas
├── artifis_web/
│   ├── __init__.py
│   ├── pipeline.py             # Orquestación de sincronización, mezcla y generación de salidas
│   ├── server.py               # Servidor FastAPI (API REST, streaming SSE y vídeo)
│   └── static/
│       ├── index.html          # Interfaz web y modal de Guía & Manual
│       ├── style.css           # Estilos de tema oscuro pro audio/video
│       └── app.js              # Lógica de cliente, WebSocket/SSE y reproductor
└── tests/
    ├── conftest.py             # Configuración de fixtures
    ├── synth.py                # Generador de conciertos sintéticos para pruebas
    ├── test_sync_concert_audio.py # Tests unitarios de señal y alineación acústica
    ├── test_web_pipeline.py    # Tests del pipeline de mezcla y archivos generados
    └── test_web_api.py         # Tests de los endpoints web y ciclo de vida de tareas
```

---

## 🧪 Pruebas Automatizadas

El proyecto cuenta con una suite completa de pruebas unitarias y de integración que validan el motor numérico, el pipeline de mezcla y los endpoints de la API web:

```bash
.\.venv\Scripts\python.exe -m pytest -v
```

```
============================== 48 passed in 52.02s ==============================
```

---

## 📜 Licencia

Distribuido bajo la Licencia MIT. Consulta el archivo [LICENSE](LICENSE) para más información.
