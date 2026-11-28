/**
 * Artifis Web UI Application Logic
 */

document.addEventListener("DOMContentLoaded", () => {
  // Estado global
  const state = {
    mode: "local_folder", // 'local_folder' | 'uploaded_files'
    sessionId: null,
    uploadedFiles: [],
    localFiles: [],
    masterCandidate: null,
    selectedClips: new Set(),
    mixTablePct: 100,
    currentTaskId: null,
    eventSource: null,
    lastResult: null,
  };

  // Referencias DOM
  const dom = {
    ffmpegStatus: document.getElementById("ffmpegStatus"),
    btnModeLocal: document.getElementById("btnModeLocal"),
    btnModeUpload: document.getElementById("btnModeUpload"),
    panelLocal: document.getElementById("panelLocal"),
    panelUpload: document.getElementById("panelUpload"),
    localFolderPath: document.getElementById("localFolderPath"),
    btnBrowseFolder: document.getElementById("btnBrowseFolder"),
    scanSummary: document.getElementById("scanSummary"),
    detectedMasterName: document.getElementById("detectedMasterName"),
    detectedMasterDuration: document.getElementById("detectedMasterDuration"),
    detectedVideosCount: document.getElementById("detectedVideosCount"),
    btnToggleClipList: document.getElementById("btnToggleClipList"),
    clipSelectorDrawer: document.getElementById("clipSelectorDrawer"),
    btnSelectAllClips: document.getElementById("btnSelectAllClips"),
    clipCheckboxList: document.getElementById("clipCheckboxList"),
    dropzone: document.getElementById("dropzone"),
    fileInput: document.getElementById("fileInput"),
    uploadedFilesList: document.getElementById("uploadedFilesList"),
    uploadCount: document.getElementById("uploadCount"),
    uploadFileListUl: document.getElementById("uploadFileListUl"),
    mixSlider: document.getElementById("mixSlider"),
    lblTablePct: document.getElementById("lblTablePct"),
    lblCameraPct: document.getElementById("lblCameraPct"),
    mixBadgeDesc: document.getElementById("mixBadgeDesc"),
    mixExplanation: document.getElementById("mixExplanation"),
    trackMesa: document.getElementById("trackMesa"),
    trackCamara: document.getElementById("trackCamara"),
    presetChips: document.querySelectorAll(".btn-chip"),
    selVCodec: document.getElementById("selVCodec"),
    txtCustomOutput: document.getElementById("txtCustomOutput"),
    btnStartSync: document.getElementById("btnStartSync"),
    lblPhase: document.getElementById("lblPhase"),
    lblProgressPct: document.getElementById("lblProgressPct"),
    progressBarFill: document.getElementById("progressBarFill"),
    lblCurrentAction: document.getElementById("lblCurrentAction"),
    terminalLogs: document.getElementById("terminalLogs"),
    btnClearLogs: document.getElementById("btnClearLogs"),
    resultsContainer: document.getElementById("resultsContainer"),
    valTotalClips: document.getElementById("valTotalClips"),
    valSyncedClips: document.getElementById("valSyncedClips"),
    valMixApplied: document.getElementById("valMixApplied"),
    txtOutputFolder: document.getElementById("txtOutputFolder"),
    btnOpenOutputFolder: document.getElementById("btnOpenOutputFolder"),
    videosTableBody: document.getElementById("videosTableBody"),
    videoModal: document.getElementById("videoModal"),
    modalVideoTitle: document.getElementById("modalVideoTitle"),
    modalVideoPlayer: document.getElementById("modalVideoPlayer"),
    modalVideoMeta: document.getElementById("modalVideoMeta"),
    btnCloseModal: document.getElementById("btnCloseModal"),
    modalBackdrop: document.getElementById("modalBackdrop"),
    btnRefreshRuns: document.getElementById("btnRefreshRuns"),
    historyModal: document.getElementById("historyModal"),
    btnCloseHistoryModal: document.getElementById("btnCloseHistoryModal"),
    historyModalBackdrop: document.getElementById("historyModalBackdrop"),
    historyList: document.getElementById("historyList"),
    btnOpenGuide: document.getElementById("btnOpenGuide"),
    guideModal: document.getElementById("guideModal"),
    btnCloseGuideModal: document.getElementById("btnCloseGuideModal"),
    guideModalBackdrop: document.getElementById("guideModalBackdrop"),
    guideNavBtns: document.querySelectorAll(".guide-nav-btn"),
    guideSections: document.querySelectorAll(".guide-section"),
  };

  // Inicializar estado del sistema
  async function initSystem() {
    try {
      const res = await fetch("/api/system-info");
      const data = await res.json();
      if (data.ffmpeg && data.ffmpeg.available) {
        dom.ffmpegStatus.innerHTML = `<span class="status-dot"></span> FFmpeg OK (h264 / aac)`;
      } else {
        dom.ffmpegStatus.innerHTML = `<span class="status-dot" style="background:#ef4444;box-shadow:0 0 8px #ef4444;"></span> FFmpeg no detectado`;
      }
      if (data.default_local_folder) {
        scanLocalFolder(data.default_local_folder);
      }
    } catch (err) {
      console.warn("No se pudo obtener system-info:", err);
    }
  }

  // Alternar modos (Carpeta Local vs Subida)
  dom.btnModeLocal.addEventListener("click", () => {
    state.mode = "local_folder";
    dom.btnModeLocal.classList.add("active");
    dom.btnModeUpload.classList.remove("active");
    dom.panelLocal.classList.add("active");
    dom.panelUpload.classList.remove("active");
  });

  dom.btnModeUpload.addEventListener("click", () => {
    state.mode = "uploaded_files";
    dom.btnModeUpload.classList.add("active");
    dom.btnModeLocal.classList.remove("active");
    dom.panelUpload.classList.add("active");
    dom.panelLocal.classList.remove("active");
  });

  // Explorar carpeta local
  async function scanLocalFolder(folderPath) {
    dom.btnBrowseFolder.disabled = true;
    dom.btnBrowseFolder.textContent = "Buscando...";
    try {
      const res = await fetch(`/api/browse-folder?path=${encodeURIComponent(folderPath)}`);
      const data = await res.json();
      if (!data.exists) {
        alert(`La carpeta '${folderPath}' no existe en el sistema local.`);
        return;
      }

      state.localFiles = data.videos || [];
      state.masterCandidate = data.master_candidates && data.master_candidates.length > 0 ? data.master_candidates[0] : null;

      // Actualizar UI
      dom.scanSummary.classList.remove("hidden");
      if (state.masterCandidate) {
        dom.detectedMasterName.textContent = state.masterCandidate.name;
        dom.detectedMasterDuration.textContent = state.masterCandidate.duration_formatted !== "-" ? state.masterCandidate.duration_formatted : `${state.masterCandidate.size_mb} MB`;
      } else {
        dom.detectedMasterName.textContent = "No se encontró audio maestro (.wav)";
        dom.detectedMasterDuration.textContent = "Requiere audio";
      }

      dom.detectedVideosCount.textContent = `${state.localFiles.length} vídeos`;

      // Poblar drawer de selección de clips
      state.selectedClips.clear();
      dom.clipCheckboxList.innerHTML = "";
      state.localFiles.forEach(v => {
        state.selectedClips.add(v.name);
        const item = document.createElement("label");
        item.className = "clip-check-item";
        item.innerHTML = `
          <input type="checkbox" value="${v.name}" checked>
          <span><strong>${v.name}</strong> (${v.duration_formatted || (v.duration + 's')}, ${v.video_codec || 'video'})</span>
        `;
        const cb = item.querySelector("input");
        cb.addEventListener("change", (e) => {
          if (e.target.checked) state.selectedClips.add(v.name);
          else state.selectedClips.delete(v.name);
        });
        dom.clipCheckboxList.appendChild(item);
      });

    } catch (err) {
      console.error("Error al escanear carpeta:", err);
      alert("Error al escanear la carpeta local: " + err.message);
    } finally {
      dom.btnBrowseFolder.disabled = false;
      dom.btnBrowseFolder.textContent = "Escanear";
    }
  }

  dom.btnBrowseFolder.addEventListener("click", () => {
    scanLocalFolder(dom.localFolderPath.value.trim() || "data/raw");
  });

  dom.btnToggleClipList.addEventListener("click", () => {
    dom.clipSelectorDrawer.classList.toggle("hidden");
  });

  dom.btnSelectAllClips.addEventListener("click", () => {
    const checkboxes = dom.clipCheckboxList.querySelectorAll("input[type='checkbox']");
    const allChecked = Array.from(checkboxes).every(c => c.checked);
    checkboxes.forEach(c => {
      c.checked = !allChecked;
      if (!allChecked) state.selectedClips.add(c.value);
      else state.selectedClips.delete(c.value);
    });
    dom.btnSelectAllClips.textContent = allChecked ? "Marcar todos" : "Desmarcar todos";
  });

  // Drag & Drop / Subida de Archivos
  dom.dropzone.addEventListener("click", () => dom.fileInput.click());

  dom.dropzone.addEventListener("dragover", (e) => {
    e.preventDefault();
    dom.dropzone.classList.add("dragover");
  });

  dom.dropzone.addEventListener("dragleave", () => {
    dom.dropzone.classList.remove("dragover");
  });

  dom.dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dom.dropzone.classList.remove("dragover");
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      handleFilesUpload(Array.from(e.dataTransfer.files));
    }
  });

  dom.fileInput.addEventListener("change", () => {
    if (dom.fileInput.files && dom.fileInput.files.length > 0) {
      handleFilesUpload(Array.from(dom.fileInput.files));
    }
  });

  async function handleFilesUpload(files) {
    if (!state.sessionId) {
      state.sessionId = "session_" + Date.now();
    }
    const formData = new FormData();
    formData.append("session_id", state.sessionId);
    files.forEach(f => formData.append("files", f));

    appendLog(`Subiendo ${files.length} archivo(s)...`);
    dom.dropzone.querySelector("strong").textContent = "Subiendo archivos...";

    try {
      const res = await fetch("/api/upload", {
        method: "POST",
        body: formData,
      });
      const data = await res.json();
      if (data.status === "success") {
        state.uploadedFiles.push(...data.files);
        dom.uploadedFilesList.classList.remove("hidden");
        dom.uploadCount.textContent = state.uploadedFiles.length;

        dom.uploadFileListUl.innerHTML = "";
        state.uploadedFiles.forEach(f => {
          const li = document.createElement("li");
          const sizeMb = (f.size / (1024 * 1024)).toFixed(2);
          li.innerHTML = `<span>📄 ${f.filename}</span> <span class="text-muted">${sizeMb} MB</span>`;
          dom.uploadFileListUl.appendChild(li);
        });

        appendLog(`Subida completada: ${data.files_count} archivo(s) listos.`);
        dom.dropzone.querySelector("strong").textContent = "Arrastra más vídeos o audios aquí";
      }
    } catch (err) {
      console.error("Error subiendo archivos:", err);
      alert("Error al subir archivos: " + err.message);
      dom.dropzone.querySelector("strong").textContent = "Arrastra aquí tus vídeos y audio";
    }
  }

  // Control de Mezcla (Audio Mix Slider & Presets)
  function updateMixUI(val) {
    val = parseInt(val, 10);
    state.mixTablePct = val;
    const cameraPct = 100 - val;

    dom.lblTablePct.textContent = `${val}%`;
    dom.lblCameraPct.textContent = `${cameraPct}%`;
    dom.trackMesa.style.width = `${val}%`;
    dom.trackCamara.style.width = `${cameraPct}%`;

    let badge = "";
    let desc = "";

    if (val === 100) {
      badge = "100% Mesa (Puro)";
      desc = "Por defecto: el audio maestro de mesa reemplazará por completo el audio original con máxima nitidez y normalizado a -1 dBFS.";
    } else if (val >= 80) {
      badge = `${val}% Mesa / ${cameraPct}% Ambiente (Recomendado)`;
      desc = `Mezcla balanceada: base principal de mesa (${val}%) con un toque sutil (${cameraPct}%) del sonido de sala/público grabado por el móvil.`;
    } else if (val >= 40 && val <= 60) {
      badge = `${val}% / ${cameraPct}% Equilibrado`;
      desc = "Mezcla híbrida al 50%: se suman ambos audios con ganancia alineada por RMS sin desfase temporal.";
    } else if (val > 0) {
      badge = `${val}% Mesa / ${cameraPct}% Cámara (Ambiente Alto)`;
      desc = `El sonido de cámara tiene mayor protagonismo (${cameraPct}%) con presencia de refuerzo del audio de mesa (${val}%).`;
    } else {
      badge = "0% Mesa (Solo Cámara)";
      desc = "Se conserva 100% el audio original del vídeo, pero sincronizado y convertido a formato MP4 estándar.";
    }

    dom.mixBadgeDesc.textContent = badge;
    dom.mixExplanation.textContent = desc;

    // Actualizar preset chips activos
    dom.presetChips.forEach(chip => {
      const cval = parseInt(chip.dataset.val, 10);
      if (cval === val) chip.classList.add("active");
      else chip.classList.remove("active");
    });
  }

  dom.mixSlider.addEventListener("input", (e) => updateMixUI(e.target.value));

  dom.presetChips.forEach(chip => {
    chip.addEventListener("click", () => {
      const val = chip.dataset.val;
      dom.mixSlider.value = val;
      updateMixUI(val);
    });
  });

  // Logging helpers
  function appendLog(text) {
    const div = document.createElement("div");
    div.className = "log-line";
    div.textContent = text;
    dom.terminalLogs.appendChild(div);
    dom.terminalLogs.scrollTop = dom.terminalLogs.scrollHeight;
  }

  dom.btnClearLogs.addEventListener("click", () => {
    dom.terminalLogs.innerHTML = "";
  });

  // Iniciar Sincronización
  dom.btnStartSync.addEventListener("click", async () => {
    // Validar entradas según modo
    const payload = {
      mode: state.mode,
      mix_table_pct: state.mixTablePct,
      vcodec: dom.selVCodec.value,
      acodec: "aac",
      custom_name: dom.txtCustomOutput.value.trim() || null,
    };

    if (state.mode === "local_folder") {
      const folder = dom.localFolderPath.value.trim();
      if (!folder) {
        alert("Por favor indica una carpeta local válida.");
        return;
      }
      payload.folder_path = folder;
      if (state.selectedClips.size > 0 && state.selectedClips.size < state.localFiles.length) {
        payload.selected_clips = Array.from(state.selectedClips);
      }
    } else {
      if (!state.sessionId || state.uploadedFiles.length === 0) {
        alert("Por favor sube al menos un vídeo y la pista de audio.");
        return;
      }
      payload.session_id = state.sessionId;
    }

    // Iniciar tarea
    dom.btnStartSync.disabled = true;
    dom.btnStartSync.innerHTML = `<span class="btn-icon">⏳</span> Sincronizando...`;
    dom.lblPhase.textContent = "Iniciando proceso...";
    dom.lblProgressPct.textContent = "0%";
    dom.progressBarFill.style.width = "0%";
    dom.resultsContainer.classList.add("hidden");

    appendLog(`Enviando orden de sincronización (Mezcla: ${state.mixTablePct}% mesa)...`);

    try {
      const res = await fetch("/api/sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: jsonSafeStringify(payload),
      });

      if (!res.ok) {
        const errData = await res.json();
        throw new Error(errData.detail || "Error al iniciar sincronización");
      }

      const data = await res.json();
      state.currentTaskId = data.task_id;
      appendLog(`Tarea iniciada con ID: ${state.currentTaskId}. Escuchando eventos...`);

      // Conectar Server-Sent Events (SSE)
      connectEventStream(state.currentTaskId);

    } catch (err) {
      console.error("Error al iniciar tarea:", err);
      alert("Error: " + err.message);
      dom.btnStartSync.disabled = false;
      dom.btnStartSync.innerHTML = `<span class="btn-icon">▶</span> Sincronizar y Generar Vídeos`;
    }
  });

  function jsonSafeStringify(obj) {
    return JSON.stringify(obj);
  }

  // Server-Sent Events (SSE) para progreso en tiempo real
  function connectEventStream(taskId) {
    if (state.eventSource) {
      state.eventSource.close();
    }

    const es = new EventSource(`/api/tasks/${taskId}/events`);
    state.eventSource = es;

    es.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data);

        if (data.type === "log") {
          appendLog(data.text);
        } else if (data.type === "progress") {
          const pct = data.progress || 0;
          dom.lblProgressPct.textContent = `${Math.round(pct)}%`;
          dom.progressBarFill.style.width = `${pct}%`;
          dom.lblPhase.textContent = formatPhase(data.phase);
          dom.lblCurrentAction.textContent = data.message || "";
        } else if (data.type === "final") {
          es.close();
          state.eventSource = null;
          handleTaskCompleted(data);
        }
      } catch (err) {
        console.error("Error parseando SSE:", err);
      }
    };

    es.onerror = (err) => {
      console.warn("SSE desconectado:", err);
      // Fallback a polling si la conexión SSE se cierra inesperadamente
      pollTaskStatus(taskId);
    };
  }

  function formatPhase(phase) {
    switch (phase) {
      case "init": return "Inicializando";
      case "master_decode": return "Decodificando maestro";
      case "master_features": return "Extrayendo rasgos";
      case "clips_analysis": return "Analizando clips";
      case "clock_model": return "Modelo de reloj";
      case "rendering": return "Renderizando y mezclando MP4";
      case "completed": return "Completado";
      default: return phase || "Procesando";
    }
  }

  async function pollTaskStatus(taskId) {
    try {
      const res = await fetch(`/api/tasks/${taskId}/status`);
      const task = await res.json();
      if (task.status === "completed" || task.status === "failed") {
        handleTaskCompleted({
          status: task.status,
          result: task.result,
          error: task.error,
          message: task.message,
        });
      } else {
        setTimeout(() => pollTaskStatus(taskId), 1000);
      }
    } catch (e) {
      console.error("Error en polling:", e);
    }
  }

  function handleTaskCompleted(finalData) {
    dom.btnStartSync.disabled = false;
    dom.btnStartSync.innerHTML = `<span class="btn-icon">▶</span> Sincronizar y Generar Vídeos`;

    if (finalData.status === "failed") {
      dom.lblPhase.textContent = "Error en el proceso";
      dom.lblCurrentAction.textContent = finalData.error || "La sincronización falló.";
      dom.progressBarFill.style.background = "#ef4444";
      alert("Error en la sincronización: " + (finalData.error || finalData.message));
      return;
    }

    dom.lblPhase.textContent = "¡Completado con éxito!";
    dom.lblProgressPct.textContent = "100%";
    dom.progressBarFill.style.width = "100%";
    dom.progressBarFill.style.background = "var(--accent-gradient)";
    dom.lblCurrentAction.textContent = finalData.message || "Vídeos generados correctamente.";

    const res = finalData.result;
    if (res) {
      renderResults(res);
    }
  }

  // Renderizar tabla y métricas de resultados
  function renderResults(result) {
    state.lastResult = result;
    dom.resultsContainer.classList.remove("hidden");

    dom.valTotalClips.textContent = result.total_clips;
    dom.valSyncedClips.textContent = result.synced_clips;
    dom.valMixApplied.textContent = `${result.table_audio_pct.toFixed(0)}% Mesa / ${result.camera_audio_pct.toFixed(0)}% Cámara`;

    dom.txtOutputFolder.textContent = result.output_dir;

    dom.btnOpenOutputFolder.onclick = () => {
      openFolderInOS(result.output_dir);
    };

    dom.videosTableBody.innerHTML = "";
    const runId = PathBasename(result.output_dir);

    (result.videos || []).forEach(v => {
      const tr = document.createElement("tr");

      const badgeClass = getStatusBadgeClass(v.status);
      const sizeMb = v.file_size_bytes ? (v.file_size_bytes / (1024 * 1024)).toFixed(1) + " MB" : "-";

      tr.innerHTML = `
        <td><strong>${escapeHtml(v.clip_name)}</strong></td>
        <td><span class="badge ${badgeClass}">${v.status}</span></td>
        <td>${v.offset_formatted || "-"}</td>
        <td>${v.psr ? v.psr.toFixed(1) : "-"}</td>
        <td>${sizeMb}</td>
        <td>
          ${v.output_filename ? `<button class="btn-secondary btn-xs btn-play-video" data-run="${escapeHtml(runId)}" data-file="${escapeHtml(v.output_filename)}" data-name="${escapeHtml(v.clip_name)}">▶ Ver Vídeo</button>` : `<span class="text-muted">No generado</span>`}
        </td>
      `;

      dom.videosTableBody.appendChild(tr);
    });

    // Vincular botones de reproducción
    document.querySelectorAll(".btn-play-video").forEach(btn => {
      btn.addEventListener("click", () => {
        openVideoModal(btn.dataset.run, btn.dataset.file, btn.dataset.name);
      });
    });

    // Scroll suave a resultados
    dom.resultsContainer.scrollIntoView({ behavior: "smooth" });
  }

  function getStatusBadgeClass(status) {
    switch (status) {
      case "OK": return "badge-success";
      case "CONFIANZA_BAJA": return "badge-warning";
      case "AMBIGUO": return "badge-warning";
      case "REVISAR_PRIOR": return "badge-info";
      default: return "badge-danger";
    }
  }

  function PathBasename(p) {
    return p.replace(/\\/g, "/").split("/").filter(Boolean).pop();
  }

  function escapeHtml(str) {
    if (!str) return "";
    return str.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  // Reproductor de Vídeo en Modal
  function openVideoModal(runId, filename, clipName) {
    dom.modalVideoTitle.textContent = `${clipName} (MP4 Sincronizado)`;
    const videoUrl = `/api/video/${encodeURIComponent(runId)}/${encodeURIComponent(filename)}`;
    dom.modalVideoPlayer.src = videoUrl;
    dom.modalVideoMeta.innerHTML = `
      <span>Directorio: <code>${escapeHtml(runId)}</code></span>
      <span>Archivo: <code>${escapeHtml(filename)}</code></span>
    `;
    dom.videoModal.classList.remove("hidden");
    dom.modalVideoPlayer.play().catch(() => {});
  }

  function closeVideoModal() {
    dom.modalVideoPlayer.pause();
    dom.modalVideoPlayer.src = "";
    dom.videoModal.classList.add("hidden");
  }

  dom.btnCloseModal.addEventListener("click", closeVideoModal);
  dom.modalBackdrop.addEventListener("click", closeVideoModal);

  // Abrir carpeta en explorador de Windows / SO
  async function openFolderInOS(path) {
    try {
      const res = await fetch("/api/open-folder", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path }),
      });
      const data = await res.json();
      if (data.status !== "ok") {
        alert("No se pudo abrir automáticamente la carpeta: " + data.message);
      }
    } catch (e) {
      console.warn("Error abriendo carpeta:", e);
    }
  }

  // Modal de Historial de Ejecuciones
  dom.btnRefreshRuns.addEventListener("click", async () => {
    dom.historyList.innerHTML = "<div class='text-muted'>Cargando historial...</div>";
    dom.historyModal.classList.remove("hidden");
    try {
      const res = await fetch("/api/runs");
      const data = await res.json();
      const runs = data.runs || [];

      if (runs.length === 0) {
        dom.historyList.innerHTML = "<div class='text-muted'>No se han encontrado carpetas de ejecuciones anteriores en 'output/'.</div>";
        return;
      }

      dom.historyList.innerHTML = "";
      runs.forEach(r => {
        const item = document.createElement("div");
        item.className = "history-item";
        item.innerHTML = `
          <div class="history-item-info">
            <strong>📁 ${escapeHtml(r.name)}</strong>
            <span>Generado: ${r.created_at || "-"} • Mezcla: ${r.mix_table_pct}% mesa • ${r.synced_clips}/${r.total_clips} vídeos</span>
          </div>
          <button class="btn-secondary btn-sm btn-load-run" data-run="${escapeHtml(r.id)}">Ver Resultados</button>
        `;
        item.querySelector(".btn-load-run").addEventListener("click", async () => {
          dom.historyModal.classList.add("hidden");
          loadRunDetails(r.id);
        });
        dom.historyList.appendChild(item);
      });
    } catch (err) {
      dom.historyList.innerHTML = `<div class="text-muted">Error cargando historial: ${err.message}</div>`;
    }
  });

  async function loadRunDetails(runId) {
    try {
      const res = await fetch(`/api/runs/${encodeURIComponent(runId)}`);
      const data = await res.json();
      renderResults({
        output_dir: data.output_directory || `output/${runId}`,
        table_audio_pct: data.mix_configuration ? data.mix_configuration.table_audio_pct : 100,
        camera_audio_pct: data.mix_configuration ? data.mix_configuration.camera_audio_pct : 0,
        total_clips: data.summary ? data.summary.total_clips : (data.videos || []).length,
        synced_clips: data.summary ? data.summary.synced_clips : (data.videos || []).length,
        videos: data.videos || [],
      });
    } catch (e) {
      alert("Error cargando detalles de la ejecución: " + e.message);
    }
  }

  dom.btnCloseHistoryModal.addEventListener("click", () => dom.historyModal.classList.add("hidden"));
  dom.historyModalBackdrop.addEventListener("click", () => dom.historyModal.classList.add("hidden"));

  // Modal de Guía y Manual
  if (dom.btnOpenGuide) {
    dom.btnOpenGuide.addEventListener("click", () => {
      dom.guideModal.classList.remove("hidden");
    });
  }

  if (dom.btnCloseGuideModal) {
    dom.btnCloseGuideModal.addEventListener("click", () => {
      dom.guideModal.classList.add("hidden");
    });
  }

  if (dom.guideModalBackdrop) {
    dom.guideModalBackdrop.addEventListener("click", () => {
      dom.guideModal.classList.add("hidden");
    });
  }

  if (dom.guideNavBtns && dom.guideNavBtns.length > 0) {
    dom.guideNavBtns.forEach(btn => {
      btn.addEventListener("click", () => {
        const targetId = btn.dataset.target;
        dom.guideNavBtns.forEach(b => b.classList.remove("active"));
        btn.classList.add("active");

        if (dom.guideSections) {
          dom.guideSections.forEach(sec => {
            if (sec.id === targetId) sec.classList.add("active");
            else sec.classList.remove("active");
          });
        }
      });
    });
  }

  // Iniciar
  initSystem();
  updateMixUI(100);
});
