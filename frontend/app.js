import { HudController } from "/hud.js";
import { MinimapController } from "/map.js";

const CAMERA_LABELS = {
  front: "Front",
  back: "Heck",
  left_repeater: "Links",
  right_repeater: "Rechts",
  left_pillar: "B-Säule L",
  right_pillar: "B-Säule R",
};

const MIRRORABLE_CAMS = new Set(["back", "left_repeater", "right_repeater"]);

const state = {
  config: null,
  events: [],
  filter: "all",
  searchQuery: "",
  sortBy: "newest",
  activeEventId: null,
  detail: null,

  layout: "grid", // single | grid | pip
  mainCamera: "front",
  userMainCamera: "front",
  mirrorRearSide: true,
  showHud: true,
  showMinimap: true,
  speedUnit: "kmh",
  playbackRate: 1,
  useRecycleBin: true,
  currentRootDir: "",
  favoriteDirs: [],

  isPlaying: false,
  globalTime: 0,
  activeSegIndex: 0,
  preloadedSegIndex: -1,
  seekGen: 0,

  trimVisible: false,
  trimStart: 0,
  trimEnd: 30,
  trimLoop: false,

  zoomScale: 1,
  zoomPanX: 0,
  zoomPanY: 0,
  zoomCam: null,
  imgBrightness: 100,
  imgContrast: 100,

  selectedEventIds: new Set(),
  lastSelectedEventId: null,
  deleteTargetEventId: null,
  pendingDeleteMode: "single", // single | batch
  pendingUndo: null,

  activeExportJobId: null,
  exportJobs: [],
  exportPollTimer: null,
};

// Camera dual-buffer slots: { [cam]: { tile, stage, videos: [v0, v1], activeSlot: 0 } }
const camSlots = {};
let rafId = null;
let lastDriftCheckMs = 0;
let lastHudUpdateMs = 0;
let lastMapUpdateMs = 0;
let lastUiSec = -1;
let lastUiLoc = "";
let lastProgressStr = "";

// Scrubbing, zoom pan & delete guard state
let isScrubSeeking = false;
let pendingScrubTime = null;
let lastScrubDispatchMs = 0;
let scrubTimer = null;
let isDeleting = false;
let panDrag = null;
let suppressNextTileClick = false;

const hud = new HudController();
const minimap = new MinimapController((t) => seekGlobal(t));

// DOM References
const elAppShell = document.getElementById("appShell");
const elFolderPath = document.getElementById("currentFolderPath");
const elEventList = document.getElementById("eventList");
const elEmptyStage = document.getElementById("emptyStage");
const elVideoGrid = document.getElementById("videoGrid");
const elSingleCamBar = document.getElementById("singleCamBar");

const elHdrReasonBadge = document.getElementById("hdrReasonBadge");
const elHdrTitle = document.getElementById("hdrTitle");
const elHdrWallClock = document.getElementById("hdrWallClock");
const elHdrLocation = document.getElementById("hdrLocation");

const elTimelineTrack = document.getElementById("timelineTrack");
const elTimelineSegments = document.getElementById("timelineSegments");
const elTimelineTrimRange = document.getElementById("timelineTrimRange");
const elTimelineProgress = document.getElementById("timelineProgress");
const elTimelineMarkers = document.getElementById("timelineMarkers");
const elTimelinePlayhead = document.getElementById("timelinePlayhead");
const elTrimHandleStart = document.getElementById("trimHandleStart");
const elTrimHandleEnd = document.getElementById("trimHandleEnd");
const elTimelineTooltip = document.getElementById("timelineTooltip");
const elLblCurrentTime = document.getElementById("lblCurrentTime");
const elLblTotalTime = document.getElementById("lblTotalTime");
const elLblTrimSpan = document.getElementById("lblTrimSpan");

const elIconPlay = document.getElementById("iconPlay");
const elIconPause = document.getElementById("iconPause");

const elQuickFoldersMenu = document.getElementById("quickFoldersMenu");
const elBtnFavFolder = document.getElementById("btnToggleFavoriteFolder");
const elSearchInput = document.getElementById("eventSearchInput");
const elBtnClearSearch = document.getElementById("btnClearSearch");
const elChkSelectAll = document.getElementById("chkSelectAllEvents");
const elLblEventCount = document.getElementById("lblEventCount");
const elEventSortSelect = document.getElementById("eventSortSelect");
const elBatchActionBar = document.getElementById("batchActionBar");
const elLblBatchSelected = document.getElementById("lblBatchSelected");

const elImageToolsPopover = document.getElementById("imageToolsPopover");
const elZoomActiveBadge = document.getElementById("zoomActiveBadge");
const elBgExportTray = document.getElementById("bgExportTray");
const elUndoToast = document.getElementById("undoToast");
const elUndoToastText = document.getElementById("undoToastText");

// Formatting Helpers
/**
 * Escape text for safe use inside HTML templates.
 * Every value that comes from event.json, the file system or a server response
 * (street, city, reason, titles, paths, error messages) must pass through this
 * before it is placed into innerHTML – otherwise a crafted event.json on a USB
 * stick could inject markup/script into the app.
 */
function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatDuration(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const hrs = Math.floor(s / 3600);
  const mins = Math.floor((s % 3600) / 60);
  const secs = s % 60;
  if (hrs > 0) {
    return `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function parseTimeString(str) {
  const parts = String(str || "").trim().split(":").map(Number);
  if (parts.some(Number.isNaN)) return null;
  if (parts.length === 2) return parts[0] * 60 + parts[1];
  if (parts.length === 3) return parts[0] * 3600 + parts[1] * 60 + parts[2];
  if (parts.length === 1) return parts[0];
  return null;
}

function formatWallClockAt(tGlobal) {
  if (!state.detail || !state.detail.segments.length) return "--.--.---- --:--:--";
  const seg = findSegmentAt(tGlobal);
  if (!seg || !seg.wall_start) return "--.--.---- --:--:--";
  const baseMs = Date.parse(seg.wall_start);
  if (Number.isNaN(baseMs)) return "--.--.---- --:--:--";
  const relMs = Math.max(0, tGlobal - seg.timeline_start) * 1000;
  const d = new Date(baseMs + relMs);
  const dd = String(d.getDate()).padStart(2, "0");
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const yyyy = d.getFullYear();
  const hh = String(d.getHours()).padStart(2, "0");
  const mi = String(d.getMinutes()).padStart(2, "0");
  const ss = String(d.getSeconds()).padStart(2, "0");
  return `${dd}.${mm}.${yyyy}  ${hh}:${mi}:${ss}`;
}

function findSegmentIndexAt(tGlobal) {
  const segs = state.detail?.segments || [];
  for (let i = 0; i < segs.length; i++) {
    if (tGlobal <= segs[i].timeline_end || i === segs.length - 1) {
      return i;
    }
  }
  return 0;
}

function findSegmentAt(tGlobal) {
  const segs = state.detail?.segments || [];
  return segs[findSegmentIndexAt(tGlobal)] || null;
}

async function apiJson(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const err = await res.json();
      if (err.detail) msg = err.detail;
    } catch (_) {}
    throw new Error(msg);
  }
  return res.json();
}

// Initialization
async function init() {
  bindUIEvents();
  const cfg = await apiJson("/api/config");
  state.config = cfg;
  state.mirrorRearSide = Boolean(cfg.mirror_rear_side);
  state.showHud = Boolean(cfg.show_hud);
  state.showMinimap = Boolean(cfg.show_minimap);
  state.speedUnit = cfg.speed_unit === "mph" ? "mph" : "kmh";
  state.useRecycleBin = cfg.use_recycle_bin !== false;
  state.favoriteDirs = Array.isArray(cfg.favorite_dirs) ? cfg.favorite_dirs : [];
  state.currentRootDir = cfg.root_dir || "";
  const verEl = document.getElementById("aboutVersionLabel");
  if (verEl && cfg.version) {
    verEl.textContent = `v${cfg.version}`;
  }
  document.getElementById("chkCheckUpdates").checked = Boolean(cfg.check_updates);

  syncToggleStates();
  updateFavoriteStarUI();
  applyZoomAndFilterUI();
  await loadEvents();

  if (cfg.check_updates) {
    runUpdateCheck(false); // opt-in only; result shows as a banner, never blocks startup
  }

  try {
    const expData = await apiJson("/api/exports");
    const active = (expData.jobs || []).filter((j) => j.status === "queued" || j.status === "running");
    if (active.length) {
      state.exportJobs = active;
      renderBgExportTray();
      ensureExportPoller();
    }
  } catch (_) {}
}

// ---------------------------------------------------------------------------
// Optional update check (opt-in via the ? dialog)
// ---------------------------------------------------------------------------
const RELEASES_PAGE = "https://github.com/Aminomed/TCam/releases";

function safeReleaseUrl(url) {
  return typeof url === "string" && url.startsWith("https://github.com/Aminomed/TCam/") ? url : RELEASES_PAGE;
}

function showUpdateBanner(info) {
  const banner = document.getElementById("updateBanner");
  document.getElementById("updateBannerText").textContent =
    `TCam v${info.latest} ist verfügbar (installiert: v${info.current}).`;
  document.getElementById("updateBannerLink").href = safeReleaseUrl(info.url);
  banner.classList.remove("hidden");
}

async function runUpdateCheck(force, statusEl = null) {
  const setStatus = (text, cls = "") => {
    if (!statusEl) return;
    statusEl.textContent = text;
    statusEl.className = `about-status ${cls}`.trim();
  };
  setStatus("Suche nach Updates …");
  try {
    const info = await apiJson(`/api/update-check${force ? "?force=1" : ""}`);
    if (info.error) {
      setStatus("Prüfung fehlgeschlagen – bist du online?");
      return info;
    }
    if (info.update_available && info.latest) {
      setStatus(`Neue Version v${info.latest} verfügbar.`, "update");
      showUpdateBanner(info);
    } else if (info.latest) {
      setStatus(`Du nutzt die neueste Version (v${info.current}).`, "ok");
    } else {
      setStatus("");
    }
    return info;
  } catch (err) {
    setStatus(`Prüfung fehlgeschlagen: ${err.message}`);
    return null;
  }
}

function syncToggleStates() {
  document.getElementById("btnToggleHud").classList.toggle("active", state.showHud);
  document.getElementById("btnToggleMap").classList.toggle("active", state.showMinimap);
  document.getElementById("btnToggleMirror").classList.toggle("active", state.mirrorRearSide);
  document.getElementById("btnUnitToggle").textContent = state.speedUnit === "mph" ? "mph" : "km/h";

  hud.setVisible(state.showHud);
  hud.setSpeedUnit(state.speedUnit);
  minimap.setVisible(state.showMinimap);
  minimap.setSpeedUnit(state.speedUnit);

  for (const [cam, slot] of Object.entries(camSlots)) {
    slot.tile.classList.toggle("mirrored", state.mirrorRearSide && MIRRORABLE_CAMS.has(cam));
  }
}

async function saveConfigPatch(patch) {
  try {
    state.config = await apiJson("/api/config", {
      method: "POST",
      body: JSON.stringify(patch),
    });
  } catch (err) {
    console.warn("Config save failed:", err);
  }
}

// Unload all video elements cleanly (releases file handles before delete/reload)
function unloadAllVideos() {
  state.seekGen++;
  pausePlayback(false);
  for (const slot of Object.values(camSlots)) {
    for (const v of slot.videos) {
      v.pause();
      delete v.dataset.segIdx;
      v.removeAttribute("src");
      v.load();
    }
  }
}

// Event Scanning, Filtering, Sorting & Sidebar
function updateFavoriteStarUI() {
  const normCur = state.currentRootDir.trim().toLowerCase();
  const isFav = Boolean(normCur) && state.favoriteDirs.some((d) => d.trim().toLowerCase() === normCur);
  elBtnFavFolder.classList.toggle("fav-active", isFav);
}

function getFilteredSortedEvents() {
  const hiddenUndoId = state.pendingUndo?.eventId || null;
  const tokens = state.searchQuery.trim().toLowerCase().split(/\s+/).filter(Boolean);

  const list = state.events.filter((ev) => {
    if (hiddenUndoId && ev.id === hiddenUndoId) return false;
    if (state.filter !== "all" && ev.category !== state.filter) return false;
    if (tokens.length) {
      const hay = [
        ev.city,
        ev.street,
        ev.reason_label,
        ev.reason,
        ev.display_date,
        ev.display_time,
        ev.title,
        ev.category,
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      if (!tokens.every((tok) => hay.includes(tok))) return false;
    }
    return true;
  });

  if (state.sortBy === "oldest") {
    list.sort((a, b) => (a.timestamp || a.title || "").localeCompare(b.timestamp || b.title || ""));
  } else if (state.sortBy === "longest") {
    list.sort((a, b) => (b.approx_duration || 0) - (a.approx_duration || 0));
  } else if (state.sortBy === "category") {
    list.sort(
      (a, b) =>
        (a.category || "").localeCompare(b.category || "") ||
        (b.timestamp || b.title || "").localeCompare(a.timestamp || a.title || "")
    );
  }
  return list;
}

function updateSelectionUI(filtered) {
  const totalCount = filtered.length;
  elLblEventCount.textContent = `${totalCount} ${totalCount === 1 ? "Aufnahme" : "Aufnahmen"}`;

  const selectedVisibleCount = filtered.filter((ev) => state.selectedEventIds.has(ev.id)).length;
  elChkSelectAll.checked = totalCount > 0 && selectedVisibleCount === totalCount;
  elChkSelectAll.indeterminate = selectedVisibleCount > 0 && selectedVisibleCount < totalCount;

  const totalSelected = state.selectedEventIds.size;
  elBatchActionBar.classList.toggle("hidden", totalSelected === 0);
  elLblBatchSelected.textContent = `${totalSelected} gewählt`;
}

function toggleEventSelection(eventId, shiftKey = false) {
  const filtered = getFilteredSortedEvents();
  if (shiftKey && state.lastSelectedEventId) {
    const aIdx = filtered.findIndex((e) => e.id === state.lastSelectedEventId);
    const bIdx = filtered.findIndex((e) => e.id === eventId);
    if (aIdx !== -1 && bIdx !== -1) {
      const [lo, hi] = aIdx <= bIdx ? [aIdx, bIdx] : [bIdx, aIdx];
      for (let i = lo; i <= hi; i++) {
        state.selectedEventIds.add(filtered[i].id);
      }
      state.lastSelectedEventId = eventId;
      renderEventList();
      return;
    }
  }
  if (state.selectedEventIds.has(eventId)) {
    state.selectedEventIds.delete(eventId);
  } else {
    state.selectedEventIds.add(eventId);
  }
  state.lastSelectedEventId = eventId;
  renderEventList();
}

async function loadEvents() {
  elEventList.innerHTML = '<div class="empty-hint">Scanne Aufnahmen...</div>';
  try {
    const data = await apiJson("/api/events");
    state.currentRootDir = data.root_dir || "";
    elFolderPath.textContent = state.currentRootDir || "Kein Ordner gewählt";
    elFolderPath.title = state.currentRootDir || "Noch kein TeslaCam-Ordner gewählt";
    updateFavoriteStarUI();

    state.events = data.events || [];
    const validIds = new Set(state.events.map((e) => e.id));
    for (const id of Array.from(state.selectedEventIds)) {
      if (!validIds.has(id)) state.selectedEventIds.delete(id);
    }

    renderEventList();

    if (state.events.length > 0 && (!state.activeEventId || !state.events.some((e) => e.id === state.activeEventId))) {
      await openEvent(state.events[0].id);
    } else if (state.events.length === 0) {
      state.activeEventId = null;
      state.detail = null;
      unloadAllVideos();
      elVideoGrid.innerHTML = "";
      elHdrTitle.textContent = "Keine Aufnahme gewählt";
      elHdrReasonBadge.classList.add("hidden");
      elHdrWallClock.textContent = "--.--.---- --:--:--";
      elHdrLocation.textContent = state.currentRootDir ? "Keine Aufnahmen im Ordner" : "Bitte TeslaCam-Ordner wählen";
      elEmptyStage.classList.remove("hidden");
      if (!state.currentRootDir) {
        elEventList.innerHTML = '<div class="empty-hint">Wähle oben einen TeslaCam-Ordner aus.</div>';
      }
    }
  } catch (err) {
    elEventList.innerHTML = `<div class="empty-hint">Fehler beim Laden: ${escapeHtml(err.message)}</div>`;
  }
}

function renderEventList() {
  const filtered = getFilteredSortedEvents();
  updateSelectionUI(filtered);

  if (!filtered.length) {
    elEventList.innerHTML = '<div class="empty-hint">Keine passenden Aufnahmen gefunden.</div>';
    return;
  }

  elEventList.innerHTML = "";
  for (const ev of filtered) {
    const isSelected = state.selectedEventIds.has(ev.id);
    const card = document.createElement("div");
    card.className = `event-card ${ev.id === state.activeEventId ? "active" : ""} ${isSelected ? "selected" : ""}`;
    card.setAttribute("role", "button");
    card.tabIndex = 0;
    card.addEventListener("click", (e) => {
      if (e.ctrlKey || e.metaKey || e.shiftKey) {
        e.preventDefault();
        toggleEventSelection(ev.id, e.shiftKey);
        return;
      }
      openEvent(ev.id);
    });
    card.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openEvent(ev.id);
      }
    });

    const locText = [ev.street, ev.city].filter(Boolean).join(", ") || ev.title;
    const reasonCls = ev.category === "SavedClips" ? "saved" : ev.category === "RecentClips" ? "recent" : "";

    card.innerHTML = `
      <input type="checkbox" class="event-select-chk" ${isSelected ? "checked" : ""} aria-label="Aufnahme auswählen" />
      <div class="event-thumb">
        <img src="/api/events/${encodeURIComponent(ev.id)}/thumb" alt="Vorschau" loading="lazy" />
        <span class="cat-dot ${escapeHtml(ev.category)}"></span>
      </div>
      <div class="event-card-info">
        <div class="event-card-top">
          <span class="event-card-date">${escapeHtml(ev.display_date)} ${escapeHtml(String(ev.display_time || "").slice(0, 5))}</span>
          <div class="event-card-actions">
            <span class="event-card-dur">${formatDuration(ev.approx_duration)}</span>
            <button type="button" class="event-del-btn" title="Aufnahme löschen" aria-label="Aufnahme löschen">
              <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>
            </button>
          </div>
        </div>
        <div class="event-card-reason ${reasonCls}">${escapeHtml(ev.reason_label)}</div>
        <div class="event-card-loc">${escapeHtml(locText)}</div>
      </div>
    `;

    const chk = card.querySelector(".event-select-chk");
    chk.addEventListener("click", (e) => {
      e.stopPropagation();
      toggleEventSelection(ev.id, e.shiftKey);
    });

    const img = card.querySelector(".event-thumb img");
    img.addEventListener("error", () => {
      img.replaceWith(
        Object.assign(document.createElement("span"), {
          innerHTML:
            '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="#667085" stroke-width="1.8"><path d="M23 7l-7 5 7 5V7z"/><rect x="1" y="5" width="15" height="14" rx="2" ry="2"/></svg>',
        })
      );
    });

    const delBtn = card.querySelector(".event-del-btn");
    delBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      openDeleteModal(ev.id, "single");
    });

    elEventList.appendChild(card);
  }
}

async function switchRootFolder(newDir) {
  await commitPendingUndo();
  await apiJson("/api/config", { method: "POST", body: JSON.stringify({ root_dir: newDir }) });
  state.activeEventId = null;
  state.selectedEventIds.clear();
  elQuickFoldersMenu.classList.add("hidden");
  await loadEvents();
}

async function openQuickFoldersMenu() {
  const wasHidden = elQuickFoldersMenu.classList.contains("hidden");
  if (!wasHidden) {
    elQuickFoldersMenu.classList.add("hidden");
    return;
  }
  elQuickFoldersMenu.innerHTML = '<div class="qf-section-label">Lade Ordner...</div>';
  elQuickFoldersMenu.classList.remove("hidden");

  try {
    const data = await apiJson("/api/folders/quick-access");
    elQuickFoldersMenu.innerHTML = "";
    const curLower = (data.current_dir || "").trim().toLowerCase();

    const addSection = (title, items, emptyText) => {
      const hdr = document.createElement("div");
      hdr.className = "qf-section-label";
      hdr.textContent = title;
      elQuickFoldersMenu.appendChild(hdr);
      if (!items.length && emptyText) {
        const em = document.createElement("div");
        em.className = "qf-item-sub";
        em.style.padding = "3px 6px 6px";
        em.textContent = emptyText;
        elQuickFoldersMenu.appendChild(em);
        return;
      }
      for (const item of items) {
        const btn = document.createElement("button");
        btn.type = "button";
        const isActive = item.path.trim().toLowerCase() === curLower;
        const offline = item.exists === false;
        btn.className = `qf-item ${isActive ? "active" : ""} ${offline ? "offline" : ""}`;
        btn.disabled = offline;
        btn.title = item.path;
        btn.innerHTML = `<span>${escapeHtml(item.label)}</span><span class="qf-item-sub">${offline ? "Nicht verbunden" : escapeHtml(item.path)}</span>`;
        btn.addEventListener("click", () => switchRootFolder(item.path));
        elQuickFoldersMenu.appendChild(btn);
      }
    };

    addSection("Erkannte TeslaCam / USB", data.detected_drives || [], "Kein USB-Stick erkannt");
    addSection("Favoriten (Stern)", data.favorites || [], "Noch keine Favoriten gemerkt");
  } catch (err) {
    elQuickFoldersMenu.innerHTML = `<div class="qf-item-sub">Fehler: ${escapeHtml(err.message)}</div>`;
  }
}

async function stepEventInList(delta) {
  const filtered = getFilteredSortedEvents();
  if (!filtered.length) return;
  const curIdx = filtered.findIndex((ev) => ev.id === state.activeEventId);
  const nextIdx =
    curIdx === -1 ? 0 : Math.max(0, Math.min(filtered.length - 1, curIdx + delta));
  const target = filtered[nextIdx];
  if (!target || target.id === state.activeEventId) return;
  await openEvent(target.id);
  const activeCard = elEventList.querySelector(".event-card.active");
  if (activeCard) activeCard.scrollIntoView({ block: "nearest" });
}

// Open Event & Build Multi-Camera Stage
async function openEvent(eventId, customStartTime = null) {
  pausePlayback(false);
  state.activeEventId = eventId;
  renderEventList();

  elHdrTitle.textContent = "Lade Telemetrie & Segmente...";
  elEmptyStage.classList.add("hidden");

  try {
    const detail = await apiJson(`/api/events/${encodeURIComponent(eventId)}/detail`);
    state.detail = detail;
    state.globalTime = 0;
    state.activeSegIndex = 0;
    state.preloadedSegIndex = -1;
    lastUiSec = -1;
    lastUiLoc = "";
    lastProgressStr = "";

    const evOff = detail.event_offset_sec ?? Math.max(0, detail.total_duration - 15);
    state.trimStart = Math.max(0, Math.floor(evOff - 15));
    state.trimEnd = Math.min(detail.total_duration, Math.max(state.trimStart + 5, Math.ceil(evOff + 15)));

    elHdrTitle.textContent = detail.reason_label || detail.title;
    elHdrReasonBadge.textContent =
      detail.category === "SentryClips" ? "Wächter" : detail.category === "RecentClips" ? "Letzte Fahrt" : "Dashcam";
    elHdrReasonBadge.className = `reason-pill ${detail.category === "SavedClips" ? "saved" : ""}`;
    elHdrReasonBadge.classList.remove("hidden");

    elLblTotalTime.textContent = formatDuration(detail.total_duration);

    buildCameraTiles(detail);
    state.zoomScale = 1;
    state.zoomPanX = 0;
    state.zoomPanY = 0;
    state.zoomCam = null;
    state.trimLoop = false;
    buildTimeline(detail);
    hud.setTelemetry(detail.telemetry);
    minimap.setData(detail.route, detail.peaks, detail.event_offset_sec);

    applyLayout(state.layout, false);
    applyZoomAndFilterUI();
    updateTrimUI();

    const initialTime =
      customStartTime !== null
        ? Math.max(0, Math.min(detail.total_duration, customStartTime))
        : detail.event_offset_sec !== null
        ? Math.max(0, detail.event_offset_sec - 10)
        : 0;
    await syncAndSeekSegment(findSegmentIndexAt(initialTime), initialTime, false);
  } catch (err) {
    elHdrTitle.textContent = `Fehler: ${err.message}`;
  }
}

function resolveTriggerCamera(detail, cameras) {
  const cam = String(detail?.trigger_camera ?? "").trim();
  return cam && cameras.includes(cam) ? cam : null;
}

function buildCameraTiles(detail) {
  elVideoGrid.innerHTML = "";
  elSingleCamBar.innerHTML = "";
  for (const k of Object.keys(camSlots)) delete camSlots[k];

  const cameras = detail.cameras || ["front"];
  const triggerCam = resolveTriggerCamera(detail, cameras);

  if (detail.category === "SentryClips" && triggerCam) {
    state.mainCamera = triggerCam;
  } else if (cameras.includes(state.userMainCamera)) {
    state.mainCamera = state.userMainCamera;
  } else if (!cameras.includes(state.mainCamera)) {
    state.mainCamera = cameras[0];
  }
  elVideoGrid.classList.toggle("six-cams", cameras.length > 4);

  for (let i = 0; i < cameras.length; i++) {
    const cam = cameras[i];
    const tile = document.createElement("div");
    tile.className = "cam-tile";
    if (cam === state.mainCamera) tile.classList.add("is-main");
    if (cam === triggerCam) tile.classList.add("is-trigger");
    if (state.mirrorRearSide && MIRRORABLE_CAMS.has(cam)) tile.classList.add("mirrored");
    tile.dataset.cam = cam;

    const stage = document.createElement("div");
    stage.className = "cam-video-stage";

    const v0 = document.createElement("video");
    v0.className = "active-vid";
    v0.muted = true;
    v0.playsInline = true;
    v0.preload = "auto";

    const v1 = document.createElement("video");
    v1.className = "standby";
    v1.muted = true;
    v1.playsInline = true;
    v1.preload = "auto";

    stage.appendChild(v0);
    stage.appendChild(v1);

    const badge = document.createElement("div");
    badge.className = "cam-label";
    badge.textContent = CAMERA_LABELS[cam] || cam;

    tile.appendChild(stage);
    tile.appendChild(badge);
    elVideoGrid.appendChild(tile);

    camSlots[cam] = { tile, stage, videos: [v0, v1], activeSlot: 0 };

    tile.addEventListener("wheel", (e) => {
      if (!state.detail) return;
      e.preventDefault();
      const rect = tile.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const cx = (e.clientX - rect.left) / rect.width - 0.5;
      const cy = (e.clientY - rect.top) / rect.height - 0.5;
      const sameTarget = state.layout !== "grid" || !state.zoomCam || state.zoomCam === cam;
      const oldScale = sameTarget ? state.zoomScale : 1;
      const delta = e.deltaY < 0 ? 0.35 : -0.35;
      const newScale = Math.min(6, Math.max(1, Number((oldScale + delta).toFixed(2))));

      if (!sameTarget) {
        state.zoomPanX = 0;
        state.zoomPanY = 0;
      }
      state.zoomCam = cam;
      if (newScale <= 1.001) {
        state.zoomScale = 1;
        state.zoomPanX = 0;
        state.zoomPanY = 0;
      } else {
        const oldPanX = sameTarget ? state.zoomPanX : 0;
        const oldPanY = sameTarget ? state.zoomPanY : 0;
        state.zoomPanX = cx - ((cx - oldPanX) * newScale) / oldScale;
        state.zoomPanY = cy - ((cy - oldPanY) * newScale) / oldScale;
        state.zoomScale = newScale;
      }
      applyZoomAndFilterUI();
    }, { passive: false });

    tile.addEventListener("mousedown", (e) => {
      if (e.button !== 0 || state.zoomScale <= 1.01) return;
      const activeZoomCam = state.layout === "grid" ? (state.zoomCam || state.mainCamera) : state.mainCamera;
      if (cam !== activeZoomCam) return;
      e.preventDefault();
      panDrag = {
        cam,
        startX: e.clientX,
        startY: e.clientY,
        startPanX: state.zoomPanX,
        startPanY: state.zoomPanY,
        moved: false,
        rect: tile.getBoundingClientRect(),
      };
    });

    tile.addEventListener("click", () => {
      if (suppressNextTileClick) return;
      if (state.layout === "pip") {
        setMainCamera(cam);
      }
    });
    tile.addEventListener("dblclick", () => {
      if (state.layout === "grid" || state.layout === "pip") {
        setMainCamera(cam);
        applyLayout("single");
      } else {
        applyLayout("grid");
      }
    });

    const sBtn = document.createElement("button");
    sBtn.type = "button";
    sBtn.className = `single-cam-btn ${cam === state.mainCamera ? "active" : ""}`;
    sBtn.textContent = `${i + 1}. ${CAMERA_LABELS[cam] || cam}`;
    sBtn.addEventListener("click", () => setMainCamera(cam));
    elSingleCamBar.appendChild(sBtn);
  }
}

function setMainCamera(cam, persistUserChoice = true) {
  if (!camSlots[cam]) return;
  const changed = state.mainCamera !== cam;
  state.mainCamera = cam;
  if (persistUserChoice) {
    state.userMainCamera = cam;
  }
  for (const [c, slot] of Object.entries(camSlots)) {
    slot.tile.classList.toggle("is-main", c === cam);
  }
  const btns = elSingleCamBar.querySelectorAll(".single-cam-btn");
  const cams = state.detail?.cameras || [];
  btns.forEach((b, idx) => b.classList.toggle("active", cams[idx] === cam));

  if (changed && state.layout === "single" && state.detail) {
    syncAndSeekSegment(state.activeSegIndex, state.globalTime, state.isPlaying);
  }
  applyZoomAndFilterUI();
}

function getActiveZoomCam() {
  return state.layout === "grid" ? (state.zoomCam || state.mainCamera) : state.mainCamera;
}

function applyZoomAndFilterUI() {
  const isDefaultFilter = state.imgBrightness === 100 && state.imgContrast === 100;
  elVideoGrid.style.setProperty(
    "--vid-filter",
    isDefaultFilter ? "none" : `brightness(${state.imgBrightness}%) contrast(${state.imgContrast}%)`
  );

  const z = state.zoomScale;
  if (z <= 1.001) {
    state.zoomScale = 1;
    state.zoomPanX = 0;
    state.zoomPanY = 0;
  } else {
    const maxPan = (z - 1) / 2;
    state.zoomPanX = Math.max(-maxPan, Math.min(maxPan, state.zoomPanX));
    state.zoomPanY = Math.max(-maxPan, Math.min(maxPan, state.zoomPanY));
  }

  const targetCam = getActiveZoomCam();
  for (const [cam, slot] of Object.entries(camSlots)) {
    const zoomedThis = state.zoomScale > 1.001 && cam === targetCam;
    slot.tile.classList.toggle("is-zoomed", zoomedThis);
    if (slot.stage) {
      slot.stage.style.transform = zoomedThis
        ? `translate(${(state.zoomPanX * 100).toFixed(2)}%, ${(state.zoomPanY * 100).toFixed(2)}%) scale(${state.zoomScale})`
        : "";
    }
  }

  document.getElementById("rngZoom").value = String(state.zoomScale);
  document.getElementById("lblZoomVal").textContent = `${state.zoomScale.toFixed(1)}×`;
  document.getElementById("rngBrightness").value = String(state.imgBrightness);
  document.getElementById("lblBrightnessVal").textContent = `${state.imgBrightness}%`;
  document.getElementById("rngContrast").value = String(state.imgContrast);
  document.getElementById("lblContrastVal").textContent = `${state.imgContrast}%`;

  const modified = state.zoomScale > 1.001 || !isDefaultFilter;
  document.getElementById("btnImageTools").classList.toggle("active", modified);
  elZoomActiveBadge.classList.toggle("hidden", !modified);
  if (modified) {
    const parts = [];
    if (state.zoomScale > 1.001) parts.push(`${state.zoomScale.toFixed(1)}×`);
    if (!isDefaultFilter) parts.push(`${state.imgBrightness}%/${state.imgContrast}%`);
    elZoomActiveBadge.textContent = `${parts.join(" • ")} • Reset`;
  }
}

function resetImageTools() {
  state.zoomScale = 1;
  state.zoomPanX = 0;
  state.zoomPanY = 0;
  state.zoomCam = null;
  state.imgBrightness = 100;
  state.imgContrast = 100;
  applyZoomAndFilterUI();
}

function applyLayout(layout, resync = true) {
  const prevLayout = state.layout;
  state.layout = layout;
  elVideoGrid.classList.remove("layout-single", "layout-grid", "layout-pip");
  elVideoGrid.classList.add(`layout-${layout}`);
  elSingleCamBar.classList.toggle("hidden", layout !== "single");

  document.querySelectorAll(".seg-btn[data-layout]").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.layout === layout);
  });

  if (prevLayout !== layout) {
    applyZoomAndFilterUI();
  }

  if (resync && state.detail && (prevLayout === "single" || layout === "single") && prevLayout !== layout) {
    syncAndSeekSegment(state.activeSegIndex, state.globalTime, state.isPlaying);
  }
}

// Multi-Camera Synchronized Seek & Barrier Engine
function getMasterCam(seg) {
  if (seg.cameras[state.mainCamera]) return state.mainCamera;
  if (seg.cameras.front) return "front";
  return Object.keys(seg.cameras)[0];
}

function isCameraActiveInLayout(cam, seg) {
  if (state.layout !== "single") return true;
  return cam === getMasterCam(seg);
}

function waitForVideoSeek(video, targetTime, timeoutMs = 2200) {
  return new Promise((resolve) => {
    let settled = false;
    const finish = () => {
      if (settled) return;
      settled = true;
      video.removeEventListener("seeked", finish);
      video.removeEventListener("loadedmetadata", onLoaded);
      video.removeEventListener("error", finish);
      clearTimeout(timer);
      resolve();
    };
    const timer = setTimeout(finish, timeoutMs);

    const doSeek = () => {
      try {
        if (Math.abs(video.currentTime - targetTime) <= 0.015 && !video.seeking && video.readyState >= 2) {
          finish();
          return;
        }
        video.addEventListener("seeked", finish, { once: true });
        video.currentTime = targetTime;
      } catch (_) {
        finish();
      }
    };

    const onLoaded = () => doSeek();
    video.addEventListener("error", finish, { once: true });

    if (video.readyState >= 1) {
      doSeek();
    } else {
      video.addEventListener("loadedmetadata", onLoaded, { once: true });
    }
  });
}

async function syncAndSeekSegment(segIdx, targetGlobalTime, shouldPlay) {
  const segs = state.detail?.segments || [];
  if (!segs.length || segIdx < 0 || segIdx >= segs.length) return;

  const myGen = ++state.seekGen;
  const seg = segs[segIdx];
  const segmentChanged = state.activeSegIndex !== segIdx;
  state.activeSegIndex = segIdx;
  if (segmentChanged) {
    state.preloadedSegIndex = -1;
  }

  state.globalTime = Math.max(0, Math.min(state.detail.total_duration, targetGlobalTime));
  const segRel = Math.max(0, state.globalTime - seg.timeline_start);

  updateHeaderAndTimeline(state.globalTime);
  hud.update(state.globalTime);
  minimap.render(state.globalTime);

  const seekPromises = [];

  for (const [cam, slot] of Object.entries(camSlots)) {
    const cInfo = seg.cameras[cam];
    const activeVid = slot.videos[slot.activeSlot];
    const standbyVid = slot.videos[1 - slot.activeSlot];

    // Pause immediately so no camera runs ahead while others decode their H.264 keyframe
    activeVid.pause();
    activeVid.playbackRate = state.playbackRate;

    if (segmentChanged) {
      standbyVid.pause();
      delete standbyVid.dataset.segIdx;
      standbyVid.removeAttribute("src");
      standbyVid.load();
    }

    if (!cInfo) {
      delete activeVid.dataset.segIdx;
      activeVid.removeAttribute("src");
      activeVid.load();
      continue;
    }

    if (!isCameraActiveInLayout(cam, seg)) {
      continue;
    }

    const seekT = Math.min(
      Math.max(0, segRel + (cInfo.offset || 0)),
      Math.max(0, cInfo.duration - 0.04)
    );

    if (activeVid.dataset.segIdx !== String(segIdx)) {
      activeVid.dataset.segIdx = String(segIdx);
      activeVid.src = cInfo.url;
    }

    seekPromises.push(waitForVideoSeek(activeVid, seekT));
  }

  await Promise.all(seekPromises);
  if (myGen !== state.seekGen) return;

  if (shouldPlay) {
    state.isPlaying = true;
    elIconPlay.classList.add("hidden");
    elIconPause.classList.remove("hidden");
    for (const [cam, slot] of Object.entries(camSlots)) {
      const cInfo = seg.cameras[cam];
      if (!cInfo || !isCameraActiveInLayout(cam, seg)) continue;
      const v = slot.videos[slot.activeSlot];
      v.playbackRate = state.playbackRate;
      if (segRel + (cInfo.offset || 0) >= -0.02 || cam === getMasterCam(seg)) {
        v.play().catch(() => {});
      }
    }
    startLoop();
  }
}

function preloadNextSegment(nextIdx) {
  const segs = state.detail?.segments || [];
  if (nextIdx >= segs.length || state.preloadedSegIndex === nextIdx) return;

  state.preloadedSegIndex = nextIdx;
  const nextSeg = segs[nextIdx];

  for (const [cam, slot] of Object.entries(camSlots)) {
    const cInfo = nextSeg.cameras[cam];
    const standbyVid = slot.videos[1 - slot.activeSlot];
    if (!cInfo || !isCameraActiveInLayout(cam, nextSeg)) continue;

    standbyVid.dataset.segIdx = String(nextIdx);
    standbyVid.playbackRate = state.playbackRate;
    standbyVid.src = cInfo.url;
    standbyVid.addEventListener(
      "loadedmetadata",
      () => {
        if (standbyVid.dataset.segIdx === String(nextIdx)) {
          standbyVid.currentTime = Math.max(0, cInfo.offset || 0);
          standbyVid.pause();
        }
      },
      { once: true }
    );
  }
}

function switchToPreloadedSegment(nextIdx) {
  const segs = state.detail?.segments || [];
  if (nextIdx >= segs.length) {
    pausePlayback(true);
    return;
  }

  if (state.preloadedSegIndex !== nextIdx) {
    syncAndSeekSegment(nextIdx, segs[nextIdx].timeline_start, state.isPlaying);
    return;
  }

  state.seekGen++;
  state.activeSegIndex = nextIdx;
  state.preloadedSegIndex = -1;
  const nextSeg = segs[nextIdx];
  state.globalTime = nextSeg.timeline_start;

  for (const [cam, slot] of Object.entries(camSlots)) {
    const oldVid = slot.videos[slot.activeSlot];
    const newSlot = 1 - slot.activeSlot;
    const newVid = slot.videos[newSlot];
    slot.activeSlot = newSlot;

    const cInfo = nextSeg.cameras[cam];
    if (cInfo && isCameraActiveInLayout(cam, nextSeg)) {
      const targetStart = Math.max(0, cInfo.offset || 0);
      if (newVid.readyState >= 1 && Math.abs(newVid.currentTime - targetStart) > 0.08) {
        newVid.currentTime = targetStart;
      }
      newVid.playbackRate = state.playbackRate;
      if (state.isPlaying && ((cInfo.offset || 0) >= -0.02 || cam === getMasterCam(nextSeg))) {
        newVid.play().catch(() => {});
      }
    }
    newVid.classList.remove("standby");
    newVid.classList.add("active-vid");
    oldVid.classList.remove("active-vid");
    oldVid.classList.add("standby");
    oldVid.pause();
  }
}

function seekGlobal(tGlobal, shouldPlay = state.isPlaying) {
  if (!state.detail) return;
  const clamped = Math.max(0, Math.min(state.detail.total_duration, tGlobal));
  const segIdx = findSegmentIndexAt(clamped);

  if (segIdx !== state.activeSegIndex && segIdx === state.preloadedSegIndex) {
    switchToPreloadedSegment(segIdx);
    const segRel = Math.max(0, clamped - state.detail.segments[segIdx].timeline_start);
    if (segRel > 0.05) {
      syncAndSeekSegment(segIdx, clamped, shouldPlay);
    }
    return;
  }

  syncAndSeekSegment(segIdx, clamped, shouldPlay);
}

// Coalesced scrubbing during timeline drag so 4 HD decoders never queue up lag
function scrubTo(tGlobal) {
  if (!state.detail) return;
  const clamped = Math.max(0, Math.min(state.detail.total_duration, tGlobal));
  state.globalTime = clamped;
  updateHeaderAndTimeline(clamped);
  hud.update(clamped);
  minimap.render(clamped);

  pendingScrubTime = clamped;
  const now = performance.now();
  if (!isScrubSeeking && now - lastScrubDispatchMs >= 70) {
    flushPendingScrub();
  } else if (!scrubTimer) {
    scrubTimer = setTimeout(flushPendingScrub, 70);
  }
}

async function flushPendingScrub() {
  if (scrubTimer) {
    clearTimeout(scrubTimer);
    scrubTimer = null;
  }
  if (pendingScrubTime === null || isScrubSeeking || !state.detail) return;
  const target = pendingScrubTime;
  pendingScrubTime = null;
  isScrubSeeking = true;
  lastScrubDispatchMs = performance.now();
  try {
    await syncAndSeekSegment(findSegmentIndexAt(target), target, false);
  } finally {
    isScrubSeeking = false;
    if (pendingScrubTime !== null) {
      flushPendingScrub();
    }
  }
}

function startPlayback() {
  if (!state.detail) return;
  let startT = state.globalTime;
  if (startT >= state.detail.total_duration - 0.1) {
    startT = 0;
  }

  const targetSegIdx = findSegmentIndexAt(startT);
  const seg = state.detail.segments?.[targetSegIdx];

  // Fast resume without re-seeking if all active cameras are already positioned on this segment
  if (seg && targetSegIdx === state.activeSegIndex) {
    const segRel = Math.max(0, startT - seg.timeline_start);
    let allReady = true;
    for (const [cam, slot] of Object.entries(camSlots)) {
      if (!seg.cameras[cam] || !isCameraActiveInLayout(cam, seg)) continue;
      const v = slot.videos[slot.activeSlot];
      const expected = Math.min(
        Math.max(0, segRel + (seg.cameras[cam].offset || 0)),
        Math.max(0, seg.cameras[cam].duration - 0.04)
      );
      if (
        v.dataset.segIdx !== String(targetSegIdx) ||
        v.readyState < 2 ||
        v.seeking ||
        Math.abs(v.currentTime - expected) > 0.15
      ) {
        allReady = false;
        break;
      }
    }

    if (allReady) {
      state.isPlaying = true;
      elIconPlay.classList.add("hidden");
      elIconPause.classList.remove("hidden");
      for (const [cam, slot] of Object.entries(camSlots)) {
        const cInfo = seg.cameras[cam];
        if (!cInfo || !isCameraActiveInLayout(cam, seg)) continue;
        const v = slot.videos[slot.activeSlot];
        v.playbackRate = state.playbackRate;
        if (segRel + (cInfo.offset || 0) >= -0.02 || cam === getMasterCam(seg)) {
          v.play().catch(() => {});
        }
      }
      startLoop();
      return;
    }
  }

  syncAndSeekSegment(targetSegIdx, startT, true);
}

function pausePlayback(snapFrames = true) {
  state.isPlaying = false;
  elIconPlay.classList.remove("hidden");
  elIconPause.classList.add("hidden");
  if (rafId) {
    cancelAnimationFrame(rafId);
    rafId = null;
  }

  const seg = state.detail?.segments?.[state.activeSegIndex];
  if (seg && snapFrames) {
    const masterCam = getMasterCam(seg);
    const masterSlot = camSlots[masterCam];
    const masterVid = masterSlot?.videos[masterSlot.activeSlot];
    const masterInfo = seg.cameras[masterCam];
    if (masterVid && masterInfo && masterVid.readyState >= 1) {
      const segRel = Math.max(0, masterVid.currentTime - (masterInfo.offset || 0));
      state.globalTime = Math.min(state.detail.total_duration, seg.timeline_start + segRel);
    }
  }

  const segRel = seg ? Math.max(0, state.globalTime - seg.timeline_start) : 0;

  for (const [cam, slot] of Object.entries(camSlots)) {
    slot.videos[0].pause();
    slot.videos[1].pause();
    slot.videos[0].playbackRate = state.playbackRate;
    slot.videos[1].playbackRate = state.playbackRate;

    if (seg && snapFrames && seg.cameras[cam]) {
      const cInfo = seg.cameras[cam];
      const activeVid = slot.videos[slot.activeSlot];
      const expected = Math.min(
        Math.max(0, segRel + (cInfo.offset || 0)),
        Math.max(0, cInfo.duration - 0.04)
      );
      if (activeVid.readyState >= 1 && Math.abs(activeVid.currentTime - expected) > 0.025) {
        activeVid.currentTime = expected;
      }
    }
  }

  if (state.detail && snapFrames) {
    updateHeaderAndTimeline(state.globalTime);
    hud.update(state.globalTime);
    minimap.render(state.globalTime);
  }
}

function togglePlayPause() {
  if (state.isPlaying) pausePlayback(true);
  else startPlayback();
}

function stepFrame(deltaFrames) {
  if (!state.detail) return;
  pausePlayback(false);
  seekGlobal(state.globalTime + deltaFrames / 36.0, false);
}

function startLoop() {
  if (rafId) cancelAnimationFrame(rafId);
  let lastMasterCt = -1;
  let lastMasterAdvanceMs = performance.now();

  const tick = (nowMs) => {
    if (!state.isPlaying || !state.detail) return;

    const segs = state.detail.segments;
    const seg = segs[state.activeSegIndex];
    if (!seg) return;

    const masterCam = getMasterCam(seg);
    const masterSlot = camSlots[masterCam];
    const masterVid = masterSlot?.videos[masterSlot.activeSlot];
    const masterInfo = seg.cameras[masterCam];

    if (masterVid && masterInfo) {
      const ct = masterVid.currentTime;
      if (Math.abs(ct - lastMasterCt) > 0.002) {
        lastMasterCt = ct;
        lastMasterAdvanceMs = nowMs;
      }

      const segRel = Math.max(0, ct - (masterInfo.offset || 0));
      state.globalTime = Math.min(state.detail.total_duration, seg.timeline_start + segRel);

      // In-Out Trim Loop
      if (state.trimLoop && state.trimEnd > state.trimStart + 0.5 && state.globalTime >= state.trimEnd - 0.05) {
        seekGlobal(state.trimStart, true);
        return;
      }

      // Preload next segment 3.5 seconds before boundary
      if (state.activeSegIndex + 1 < segs.length && segRel >= seg.duration - 3.5) {
        preloadNextSegment(state.activeSegIndex + 1);
      }

      // Transition at end of segment
      if (masterVid.ended || segRel >= seg.duration - 0.04) {
        if (state.activeSegIndex + 1 < segs.length) {
          switchToPreloadedSegment(state.activeSegIndex + 1);
        } else {
          pausePlayback(true);
          return;
        }
      } else if (nowMs - lastDriftCheckMs > 160) {
        // Smooth zero-lag drift control across visible cameras
        lastDriftCheckMs = nowMs;
        const masterStalled =
          masterVid.readyState < 2 ||
          masterVid.seeking ||
          (!masterVid.paused && nowMs - lastMasterAdvanceMs > 320);

        for (const [cam, slot] of Object.entries(camSlots)) {
          if (cam === masterCam) continue;
          const cInfo = seg.cameras[cam];
          const vid = slot.videos[slot.activeSlot];
          if (!cInfo || !isCameraActiveInLayout(cam, seg)) {
            if (!vid.paused) vid.pause();
            continue;
          }
          if (vid.readyState < 2 || vid.seeking) continue;

          if (masterStalled) {
            if (!vid.paused) vid.pause();
            continue;
          }

          const rawExpected = segRel + (cInfo.offset || 0);
          if (rawExpected < -0.02) {
            if (!vid.paused) vid.pause();
            continue;
          }

          const expected = Math.max(0, rawExpected);
          if (expected >= cInfo.duration - 0.12) continue;

          if (vid.paused && state.isPlaying && vid.currentTime < cInfo.duration - 0.08) {
            vid.play().catch(() => {});
          }

          const diff = vid.currentTime - expected; // >0 means vid is ahead of master
          const absDiff = Math.abs(diff);

          if (absDiff > 0.28) {
            // Hard snap only on large desync (>280ms)
            vid.playbackRate = state.playbackRate;
            vid.currentTime = expected;
          } else if (absDiff > 0.045) {
            // Gentle pitch-free rate nudge (±5%) to converge without GOP re-decode lag!
            const factor = diff > 0 ? 0.95 : 1.05;
            vid.playbackRate = Number((state.playbackRate * factor).toFixed(3));
          } else if (vid.playbackRate !== state.playbackRate) {
            vid.playbackRate = state.playbackRate;
          }
        }
      }
    }

    updateHeaderAndTimeline(state.globalTime);
    if (nowMs - lastHudUpdateMs >= 55) {
      lastHudUpdateMs = nowMs;
      hud.update(state.globalTime);
    }
    if (nowMs - lastMapUpdateMs >= 100) {
      lastMapUpdateMs = nowMs;
      minimap.render(state.globalTime);
    }

    rafId = requestAnimationFrame(tick);
  };
  rafId = requestAnimationFrame(tick);
}

// Timeline & Header Updates
function buildTimeline(detail) {
  elTimelineSegments.innerHTML = "";
  elTimelineMarkers.innerHTML = "";
  const total = Math.max(1, detail.total_duration);

  for (let i = 1; i < detail.segments.length; i++) {
    const pct = (detail.segments[i].timeline_start / total) * 100;
    const tick = document.createElement("div");
    tick.className = "seg-tick";
    tick.style.left = `${pct}%`;
    elTimelineSegments.appendChild(tick);
  }

  for (const pk of detail.peaks || []) {
    const pct = Math.min(100, Math.max(0, (pk.t / total) * 100));
    const dot = document.createElement("div");
    dot.className = `marker-dot ${pk.type}`;
    dot.style.left = `${pct}%`;
    dot.dataset.tip = `${formatDuration(pk.t)} • ${pk.label}`;
    dot.addEventListener("click", (e) => {
      e.stopPropagation();
      seekGlobal(Math.max(0, pk.t - 3));
    });
    elTimelineMarkers.appendChild(dot);
  }

  if (detail.event_offset_sec !== null && detail.event_offset_sec !== undefined) {
    const pct = Math.min(100, Math.max(0, (detail.event_offset_sec / total) * 100));
    const dot = document.createElement("div");
    dot.className = "marker-dot event";
    dot.style.left = `${pct}%`;
    dot.dataset.tip = `${formatDuration(detail.event_offset_sec)} • ${detail.reason_label}`;
    dot.addEventListener("click", (e) => {
      e.stopPropagation();
      seekGlobal(Math.max(0, detail.event_offset_sec - 8));
    });
    elTimelineMarkers.appendChild(dot);
  }
}

function updateHeaderAndTimeline(tGlobal) {
  const total = Math.max(0.01, state.detail?.total_duration || 1);
  const pct = Math.min(100, Math.max(0, (tGlobal / total) * 100));
  const pctStr = `${pct.toFixed(2)}%`;
  if (lastProgressStr !== pctStr) {
    lastProgressStr = pctStr;
    elTimelineProgress.style.width = pctStr;
    elTimelinePlayhead.style.left = pctStr;
  }

  const wholeSec = Math.floor(tGlobal);
  if (lastUiSec !== wholeSec) {
    lastUiSec = wholeSec;
    elLblCurrentTime.textContent = formatDuration(tGlobal);
    elHdrWallClock.textContent = formatWallClockAt(tGlobal);
  }

  const seg = findSegmentAt(tGlobal);
  if (seg) {
    const loc = [seg.street, seg.city].filter(Boolean).join(", ") || state.detail.city || state.detail.title;
    if (lastUiLoc !== loc) {
      lastUiLoc = loc;
      elHdrLocation.textContent = loc;
    }
  }
}

function updateTrimUI() {
  const total = Math.max(0.01, state.detail?.total_duration || 1);
  const sPct = Math.min(100, Math.max(0, (state.trimStart / total) * 100));
  const ePct = Math.min(100, Math.max(0, (state.trimEnd / total) * 100));

  elTimelineTrimRange.style.left = `${sPct}%`;
  elTimelineTrimRange.style.width = `${Math.max(0, ePct - sPct)}%`;
  elTrimHandleStart.style.left = `${sPct}%`;
  elTrimHandleEnd.style.left = `${ePct}%`;

  const show = state.trimVisible;
  elTimelineTrimRange.classList.toggle("hidden", !show);
  elTrimHandleStart.classList.toggle("hidden", !show);
  elTrimHandleEnd.classList.toggle("hidden", !show);
  document.getElementById("btnToggleTrim").classList.toggle("active", show);
  document.getElementById("btnLoopTrim").classList.toggle("active", state.trimLoop);

  elLblTrimSpan.textContent = `${formatDuration(state.trimStart)} – ${formatDuration(state.trimEnd)}`;
}

// Snapshot Capture
function takeSnapshot() {
  if (!state.detail) return;
  const cameras = state.detail.cameras || [];
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d");

  const visibleCams = state.layout === "single" ? [state.mainCamera] : cameras;
  const pipSecCams = state.layout === "pip" ? visibleCams.filter((c) => c !== state.mainCamera).slice(0, 5) : [];
  const pipSecH = pipSecCams.length > 3 ? Math.floor(960 / pipSecCams.length) : 240;
  const pipSecW = pipSecCams.length > 3 ? Math.round(pipSecH * (4 / 3)) : 320;
  if (state.layout === "single") {
    canvas.width = 1280;
    canvas.height = 960;
  } else if (state.layout === "pip") {
    canvas.width = 1280 + pipSecW;
    canvas.height = 960;
  } else {
    const cols = visibleCams.length <= 4 ? 2 : 3;
    const rows = visibleCams.length === 1 ? 1 : 2;
    canvas.width = cols * 640;
    canvas.height = rows * 480;
  }

  ctx.fillStyle = "#080a0f";
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  const zoomTarget = getActiveZoomCam();
  const useFilter = state.imgBrightness !== 100 || state.imgContrast !== 100;

  const drawTile = (cam, x, y, w, h) => {
    const slot = camSlots[cam];
    if (!slot) return;
    const v = slot.videos[slot.activeSlot];
    if (!v || v.readyState < 2) return;
    ctx.save();
    ctx.beginPath();
    ctx.rect(x, y, w, h);
    ctx.clip();
    if (useFilter) {
      ctx.filter = `brightness(${state.imgBrightness}%) contrast(${state.imgContrast}%)`;
    }
    const z = state.zoomScale > 1.001 && cam === zoomTarget ? state.zoomScale : 1;
    const px = z > 1 ? state.zoomPanX * w : 0;
    const py = z > 1 ? state.zoomPanY * h : 0;
    const sx = (state.mirrorRearSide && MIRRORABLE_CAMS.has(cam) ? -1 : 1) * z;
    ctx.translate(x + w / 2 + px, y + h / 2 + py);
    ctx.scale(sx, z);
    ctx.drawImage(v, -w / 2, -h / 2, w, h);
    ctx.restore();

    if (state.layout !== "single") {
      ctx.fillStyle = "rgba(10, 12, 18, 0.72)";
      ctx.fillRect(x + 10, y + 10, 76, 22);
      ctx.fillStyle = "#eef2f8";
      ctx.font = "bold 11px Segoe UI, sans-serif";
      ctx.fillText((CAMERA_LABELS[cam] || cam).toUpperCase(), x + 18, y + 25);
    }
  };

  if (state.layout === "single") {
    drawTile(state.mainCamera, 0, 0, 1280, 960);
  } else if (state.layout === "pip") {
    drawTile(state.mainCamera, 0, 0, 1280, 960);
    const y0 = Math.round((960 - pipSecCams.length * pipSecH) / 2);
    pipSecCams.forEach((c, idx) => drawTile(c, 1280, y0 + idx * pipSecH, pipSecW, pipSecH));
  } else {
    const cols = visibleCams.length <= 4 ? 2 : 3;
    visibleCams.forEach((c, idx) => {
      const tx = (idx % cols) * 640;
      const ty = Math.floor(idx / cols) * 480;
      drawTile(c, tx, ty, 640, 480);
    });
  }

  hud.drawSnapshotOverlay(
    ctx,
    canvas.width,
    canvas.height,
    state.globalTime,
    formatWallClockAt(state.globalTime),
    elHdrLocation.textContent
  );

  const link = document.createElement("a");
  link.download = `TCam_Foto_${state.detail.title}_${formatDuration(state.globalTime).replace(":", "-")}.png`;
  link.href = canvas.toDataURL("image/png");
  link.click();
}

// Delete, Batch-Delete, Recycle Bin & Undo Toast Logic
function openDeleteModal(targetEventId = state.activeEventId, mode = "single") {
  pausePlayback(true);
  state.pendingDeleteMode = mode;
  document.getElementById("chkUseRecycleBin").checked = state.useRecycleBin;

  const dlg = document.getElementById("deleteDialog");
  const singleWrap = document.getElementById("delSingleChoices");
  const batchWrap = document.getElementById("delBatchSummary");

  if (mode === "batch") {
    const count = state.selectedEventIds.size;
    if (!count) return;
    state.deleteTargetEventId = null;
    singleWrap.classList.add("hidden");
    batchWrap.classList.remove("hidden");
    document.getElementById("delEventSubtitle").textContent = `${count} ausgewählte Aufnahmen`;
    document.getElementById("delBatchText").textContent =
      `Es werden ${count} ausgewählte Aufnahmen (alle Segmente und Ordner) gelöscht.`;
    dlg.showModal();
    return;
  }

  if (!targetEventId) return;
  const ev = state.events.find((e) => e.id === targetEventId);
  if (!ev) return;

  state.deleteTargetEventId = targetEventId;
  batchWrap.classList.add("hidden");
  singleWrap.classList.remove("hidden");

  const loc = [ev.street, ev.city].filter(Boolean).join(", ");
  document.getElementById("delEventSubtitle").textContent = `${ev.reason_label} • ${ev.display_date} ${ev.display_time} ${loc ? `(${loc})` : ""}`;
  document.getElementById("delFullDesc").textContent = `Löscht alle ${ev.segment_count} Segmente (${formatDuration(ev.approx_duration)}).`;

  const isCurrentActive = targetEventId === state.activeEventId && state.detail;
  const canDeleteSingleSeg = isCurrentActive && state.detail.segments.length > 1;
  const segWrap = document.getElementById("delSegmentChoiceWrap");
  segWrap.classList.toggle("hidden", !canDeleteSingleSeg);

  const eventRadio = dlg.querySelector('input[name="deleteScope"][value="event"]');
  if (eventRadio) eventRadio.checked = true;

  if (canDeleteSingleSeg) {
    const curSeg = state.detail.segments[state.activeSegIndex];
    document.getElementById("delSegmentDesc").textContent = `Löscht nur das aktuelle Segment "${curSeg?.name || ""}" (${Math.round(curSeg?.duration || 60)} Sek.).`;
  }

  dlg.showModal();
}

function showEmptyStageState(locMsg = "Keine Aufnahmen im Ordner") {
  state.activeEventId = null;
  state.detail = null;
  renderEventList();
  elVideoGrid.innerHTML = "";
  elHdrTitle.textContent = "Keine Aufnahme gewählt";
  elHdrReasonBadge.classList.add("hidden");
  elHdrWallClock.textContent = "--.--.---- --:--:--";
  elHdrLocation.textContent = locMsg;
  elEmptyStage.classList.remove("hidden");
}

/**
 * Delete a whole event or a single 1-minute segment, releasing active video handles first.
 */
async function deleteEventOrSegment(targetId, scope = "event", recycle = state.useRecycleBin) {
  if (!targetId || isDeleting) return false;
  isDeleting = true;

  try {
    let query = `?recycle=${recycle ? "true" : "false"}`;
    const prevGlobalTime = state.globalTime;
    const isActive = targetId === state.activeEventId;
    if (scope === "segment" && isActive && state.detail) {
      const curSeg = state.detail.segments[state.activeSegIndex];
      if (curSeg) {
        query += `&segment_name=${encodeURIComponent(curSeg.name)}`;
      }
    }

    const filteredBefore = getFilteredSortedEvents();
    const prevFilteredIdx = filteredBefore.findIndex((ev) => ev.id === targetId);

    // Release active video streams first so Windows allows immediate file deletion
    if (isActive) {
      unloadAllVideos();
    } else {
      pausePlayback(false);
    }

    const res = await apiJson(`/api/events/${encodeURIComponent(targetId)}${query}`, {
      method: "DELETE",
    });

    state.events = res.events || [];
    state.selectedEventIds.delete(targetId);
    const stillExists = state.events.some((ev) => ev.id === targetId);

    if (res.deleted === "segment" && stillExists) {
      renderEventList();
      if (isActive) {
        await openEvent(targetId, Math.max(0, prevGlobalTime - 2));
      }
    } else if (isActive) {
      const filteredAfter = getFilteredSortedEvents();
      const nextEv =
        prevFilteredIdx >= 0 && filteredAfter.length > 0
          ? filteredAfter[Math.min(prevFilteredIdx, filteredAfter.length - 1)]
          : filteredAfter[0] || state.events[0] || null;

      if (nextEv) {
        await openEvent(nextEv.id);
      } else {
        showEmptyStageState();
      }
    } else {
      renderEventList();
    }
    return true;
  } catch (err) {
    alert(`Löschen fehlgeschlagen: ${err.message}`);
    return false;
  } finally {
    isDeleting = false;
  }
}

async function deleteBatchEvents(eventIds, recycle = state.useRecycleBin) {
  if (!eventIds.length || isDeleting) return false;
  isDeleting = true;
  try {
    const activeWasSelected = Boolean(state.activeEventId && eventIds.includes(state.activeEventId));
    const filteredBefore = getFilteredSortedEvents();
    const prevActiveIdx = filteredBefore.findIndex((e) => e.id === state.activeEventId);

    if (activeWasSelected) {
      unloadAllVideos();
    } else {
      pausePlayback(false);
    }

    const res = await apiJson("/api/events/batch-delete", {
      method: "POST",
      body: JSON.stringify({ event_ids: eventIds, recycle }),
    });

    state.events = res.events || [];
    for (const id of eventIds) state.selectedEventIds.delete(id);

    if (activeWasSelected) {
      const filteredAfter = getFilteredSortedEvents();
      const nextEv =
        prevActiveIdx >= 0 && filteredAfter.length > 0
          ? filteredAfter[Math.min(prevActiveIdx, filteredAfter.length - 1)]
          : filteredAfter[0] || state.events[0] || null;
      if (nextEv) {
        await openEvent(nextEv.id);
      } else {
        showEmptyStageState();
      }
    } else {
      renderEventList();
    }
    return true;
  } catch (err) {
    alert(`Mehrfach-Löschen fehlgeschlagen: ${err.message}`);
    return false;
  } finally {
    isDeleting = false;
  }
}

async function commitPendingUndo() {
  if (!state.pendingUndo) return;
  const pending = state.pendingUndo;
  clearTimeout(pending.timerId);
  state.pendingUndo = null;
  elUndoToast.classList.add("hidden");

  try {
    const res = await apiJson(
      `/api/events/${encodeURIComponent(pending.eventId)}?recycle=${state.useRecycleBin ? "true" : "false"}`,
      { method: "DELETE" }
    );
    state.events = res.events || [];
    state.selectedEventIds.delete(pending.eventId);
    renderEventList();
  } catch (err) {
    console.error("Deferred delete failed:", err);
    renderEventList();
  }
}

async function undoPendingDelete() {
  if (!state.pendingUndo) return;
  const restoredId = state.pendingUndo.eventId;
  clearTimeout(state.pendingUndo.timerId);
  state.pendingUndo = null;
  elUndoToast.classList.add("hidden");
  renderEventList();
  await openEvent(restoredId);
}

async function triggerQuickDeleteWithUndo() {
  if (!state.activeEventId || isDeleting) return;
  if (state.pendingUndo) {
    await commitPendingUndo();
  }

  const targetId = state.activeEventId;
  const ev = state.events.find((e) => e.id === targetId);
  if (!ev) return;

  const filteredBefore = getFilteredSortedEvents();
  const prevIdx = filteredBefore.findIndex((e) => e.id === targetId);

  unloadAllVideos();
  state.selectedEventIds.delete(targetId);

  const timerId = setTimeout(() => {
    commitPendingUndo();
  }, 5000);
  state.pendingUndo = { eventId: targetId, eventObj: ev, timerId };

  elUndoToastText.textContent = `"${ev.reason_label || ev.title}" gelöscht${state.useRecycleBin ? " (Papierkorb)" : ""}`;
  elUndoToast.classList.remove("hidden");

  const filteredAfter = getFilteredSortedEvents();
  const nextEv =
    prevIdx >= 0 && filteredAfter.length > 0
      ? filteredAfter[Math.min(prevIdx, filteredAfter.length - 1)]
      : filteredAfter[0] || state.events.find((e) => e.id !== targetId) || null;

  if (nextEv) {
    await openEvent(nextEv.id);
  } else {
    showEmptyStageState();
  }
}

async function handleDeleteSubmit(e) {
  e.preventDefault();
  const dlg = document.getElementById("deleteDialog");
  const recycleChecked = document.getElementById("chkUseRecycleBin").checked;
  if (recycleChecked !== state.useRecycleBin) {
    state.useRecycleBin = recycleChecked;
    saveConfigPatch({ use_recycle_bin: recycleChecked });
  }

  await commitPendingUndo();

  const btnConfirm = document.getElementById("btnConfirmDelete");
  btnConfirm.disabled = true;
  btnConfirm.textContent = "Lösche...";

  try {
    let ok = false;
    if (state.pendingDeleteMode === "batch") {
      ok = await deleteBatchEvents(Array.from(state.selectedEventIds), recycleChecked);
    } else {
      const targetId = state.deleteTargetEventId;
      if (!targetId) return;
      const scope = dlg.querySelector('input[name="deleteScope"]:checked')?.value || "event";
      ok = await deleteEventOrSegment(targetId, scope, recycleChecked);
    }
    if (ok) {
      dlg.close();
    }
  } finally {
    btnConfirm.disabled = false;
    btnConfirm.textContent = "Endgültig löschen";
  }
}

// Export Modal Logic
function openExportModal() {
  if (!state.detail) return;
  pausePlayback(true);

  const dlg = document.getElementById("exportDialog");
  document.getElementById("expStartInput").value = formatDuration(state.trimStart);
  document.getElementById("expEndInput").value = formatDuration(state.trimEnd);

  const layoutRadio = document.querySelector(`input[name="expLayout"][value="${state.layout}"]`);
  if (layoutRadio) layoutRadio.checked = true;

  const selMain = document.getElementById("expMainCam");
  selMain.innerHTML = "";
  const checksWrap = document.getElementById("expCamChecks");
  checksWrap.innerHTML = "";

  for (const cam of state.detail.cameras || []) {
    const opt = document.createElement("option");
    opt.value = cam;
    opt.textContent = CAMERA_LABELS[cam] || cam;
    if (cam === state.mainCamera) opt.selected = true;
    selMain.appendChild(opt);

    const lbl = document.createElement("label");
    lbl.className = "cam-check-pill";
    lbl.innerHTML = `<input type="checkbox" value="${escapeHtml(cam)}" checked /><span>${escapeHtml(CAMERA_LABELS[cam] || cam)}</span>`;
    checksWrap.appendChild(lbl);
  }

  document.getElementById("expIncludeHud").checked = state.showHud;
  document.getElementById("expIncludeMinimap").checked =
    state.showMinimap && Boolean(state.detail?.route?.length >= 2);
  document.getElementById("expMirror").checked = state.mirrorRearSide;
  document.getElementById("exportProgressBox").classList.add("hidden");
  document.getElementById("exportDoneActions").classList.add("hidden");
  document.getElementById("btnStartExport").disabled = false;
  document.getElementById("btnCancelExportJob").classList.add("hidden");
  document.getElementById("btnMinimizeExport").classList.add("hidden");

  dlg.showModal();
}

function downloadTelemetry(fmt, useTrimRange = false) {
  if (!state.activeEventId) return;
  let url = `/api/events/${encodeURIComponent(state.activeEventId)}/telemetry?fmt=${encodeURIComponent(fmt)}`;
  if (useTrimRange) {
    const sVal = parseTimeString(document.getElementById("expStartInput").value);
    const eVal = parseTimeString(document.getElementById("expEndInput").value);
    if (sVal !== null && eVal !== null && eVal > sVal) {
      url += `&start_sec=${sVal}&end_sec=${eVal}`;
    }
  }
  const a = document.createElement("a");
  a.href = url;
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

async function handleExportSubmit(e) {
  e.preventDefault();
  if (!state.detail) return;

  const sVal = parseTimeString(document.getElementById("expStartInput").value);
  const eVal = parseTimeString(document.getElementById("expEndInput").value);
  if (sVal === null || eVal === null || eVal <= sVal) {
    alert("Bitte gültige Start- und Endzeit angeben (Endzeit muss größer als Startzeit sein).");
    return;
  }

  const layout = document.querySelector('input[name="expLayout"]:checked')?.value || "grid";
  const mainCam = document.getElementById("expMainCam").value;
  const cameras = Array.from(document.querySelectorAll("#expCamChecks input:checked")).map((el) => el.value);
  if (!cameras.length) {
    alert("Bitte mindestens eine Kamera für den Export auswählen.");
    return;
  }

  const body = {
    event_id: state.activeEventId,
    start_sec: sVal,
    end_sec: eVal,
    layout,
    main_camera: mainCam,
    cameras,
    mirror_rear_side: document.getElementById("expMirror").checked,
    include_hud: document.getElementById("expIncludeHud").checked,
    include_timestamp: document.getElementById("expIncludeTimestamp").checked,
    include_minimap: document.getElementById("expIncludeMinimap").checked,
    speed_unit: state.speedUnit,
    quality: document.getElementById("expQuality").value,
  };

  const progBox = document.getElementById("exportProgressBox");
  const doneBox = document.getElementById("exportDoneActions");
  const statusTxt = document.getElementById("exportStatusText");
  const pctTxt = document.getElementById("exportPctText");
  const fill = document.getElementById("exportProgressFill");

  progBox.classList.remove("hidden");
  doneBox.classList.add("hidden");
  document.getElementById("btnStartExport").disabled = true;
  document.getElementById("btnCancelExportJob").classList.remove("hidden");
  document.getElementById("btnMinimizeExport").classList.remove("hidden");
  statusTxt.textContent = "Starte Export...";
  pctTxt.textContent = "0%";
  fill.style.width = "0%";

  try {
    const res = await apiJson("/api/export", { method: "POST", body: JSON.stringify(body) });
    state.activeExportJobId = res.job_id;
    state.exportJobs.unshift({
      job_id: res.job_id,
      filename: res.filename,
      event_title: res.event_title || state.detail.reason_label || state.detail.title,
      status: res.status || "queued",
      progress: 0,
      message: "Starte Export...",
      output_path: res.output_path || "",
    });
    renderBgExportTray();
    ensureExportPoller();
  } catch (err) {
    statusTxt.textContent = `Fehler: ${err.message}`;
    document.getElementById("btnStartExport").disabled = false;
    document.getElementById("btnCancelExportJob").classList.add("hidden");
    document.getElementById("btnMinimizeExport").classList.add("hidden");
  }
}

function renderBgExportTray() {
  if (!state.exportJobs.length) {
    elBgExportTray.classList.add("hidden");
    elBgExportTray.innerHTML = "";
    return;
  }
  elBgExportTray.classList.remove("hidden");
  elBgExportTray.innerHTML = "";

  for (const job of state.exportJobs.slice(0, 4)) {
    const card = document.createElement("div");
    card.className = "bg-export-card";
    const pct = Math.round(job.progress || 0);
    const isActive = job.status === "queued" || job.status === "running";

    card.innerHTML = `
      <div class="bg-export-top">
        <span class="bg-export-title" title="${escapeHtml(job.filename)}">${escapeHtml(job.event_title || job.filename)}</span>
        <button type="button" class="icon-btn bg-exp-dismiss" title="Ausblenden">✕</button>
      </div>
      <div class="bg-export-sub">
        <span>${escapeHtml(job.message || job.status)}</span>
        <span class="mono-num">${pct}%</span>
      </div>
      <div class="progress-bar"><div class="progress-fill"></div></div>
      <div class="bg-export-actions"></div>
    `;

    // Set via CSSOM instead of an inline style attribute (works with a strict style CSP)
    card.querySelector(".progress-fill").style.width = `${pct}%`;

    card.querySelector(".bg-exp-dismiss").addEventListener("click", () => {
      state.exportJobs = state.exportJobs.filter((j) => j.job_id !== job.job_id);
      renderBgExportTray();
    });

    const acts = card.querySelector(".bg-export-actions");
    if (isActive) {
      const cancelBtn = document.createElement("button");
      cancelBtn.type = "button";
      cancelBtn.className = "btn btn-ghost btn-xs";
      cancelBtn.textContent = "Abbrechen";
      cancelBtn.addEventListener("click", () =>
        apiJson(`/api/export/${job.job_id}/cancel`, { method: "POST" })
      );
      acts.appendChild(cancelBtn);
    } else if (job.status === "done") {
      const folderBtn = document.createElement("button");
      folderBtn.type = "button";
      folderBtn.className = "btn btn-ghost btn-xs";
      folderBtn.textContent = "Ordner";
      folderBtn.addEventListener("click", () =>
        apiJson("/api/open-folder", { method: "POST", body: JSON.stringify({ path: job.output_path }) })
      );
      const dlLink = document.createElement("a");
      dlLink.className = "btn btn-primary btn-xs";
      dlLink.href = `/api/export/${job.job_id}/download`;
      dlLink.download = job.filename;
      dlLink.textContent = "MP4";
      acts.appendChild(folderBtn);
      acts.appendChild(dlLink);
    }

    elBgExportTray.appendChild(card);
  }
}

function syncExportModalProgress(job) {
  if (!job || job.job_id !== state.activeExportJobId) return;
  const statusTxt = document.getElementById("exportStatusText");
  const pctTxt = document.getElementById("exportPctText");
  const fill = document.getElementById("exportProgressFill");
  const doneBox = document.getElementById("exportDoneActions");

  statusTxt.textContent = job.message || job.status;
  pctTxt.textContent = `${Math.round(job.progress || 0)}%`;
  fill.style.width = `${job.progress || 0}%`;

  if (job.status === "done") {
    document.getElementById("btnStartExport").disabled = false;
    document.getElementById("btnCancelExportJob").classList.add("hidden");
    document.getElementById("btnMinimizeExport").classList.add("hidden");
    doneBox.classList.remove("hidden");

    const dl = document.getElementById("btnDownloadExport");
    dl.href = `/api/export/${job.job_id}/download`;
    dl.download = job.filename;
    document.getElementById("btnOpenExportFolder").onclick = () => {
      apiJson("/api/open-folder", {
        method: "POST",
        body: JSON.stringify({ path: job.output_path }),
      });
    };
  } else if (job.status === "error" || job.status === "cancelled") {
    document.getElementById("btnStartExport").disabled = false;
    document.getElementById("btnCancelExportJob").classList.add("hidden");
    document.getElementById("btnMinimizeExport").classList.add("hidden");
  }
}

function ensureExportPoller() {
  if (state.exportPollTimer) return;
  state.exportPollTimer = setInterval(async () => {
    const active = state.exportJobs.filter((j) => j.status === "queued" || j.status === "running");
    if (!active.length) {
      clearInterval(state.exportPollTimer);
      state.exportPollTimer = null;
      return;
    }
    for (const entry of active) {
      try {
        const latest = await apiJson(`/api/export/${entry.job_id}`);
        Object.assign(entry, latest);
        syncExportModalProgress(entry);
      } catch (_) {}
    }
    renderBgExportTray();

    if (!state.exportJobs.some((j) => j.status === "queued" || j.status === "running")) {
      clearInterval(state.exportPollTimer);
      state.exportPollTimer = null;
    }
  }, 450);
}

// Event Bindings & Timeline Scrubbing
function bindUIEvents() {
  document.getElementById("btnToggleSidebar").addEventListener("click", () => {
    elAppShell.classList.toggle("sidebar-collapsed");
  });

  document.getElementById("btnPickFolder").addEventListener("click", async () => {
    try {
      await commitPendingUndo();
      const res = await apiJson("/api/pick-folder", { method: "POST" });
      if (!res.cancelled) {
        state.activeEventId = null;
        state.selectedEventIds.clear();
        await loadEvents();
      }
    } catch (err) {
      alert(err.message);
    }
  });

  elBtnFavFolder.addEventListener("click", async () => {
    const cur = state.currentRootDir.trim();
    if (!cur) return;
    const exists = state.favoriteDirs.some((d) => d.trim().toLowerCase() === cur.toLowerCase());
    state.favoriteDirs = exists
      ? state.favoriteDirs.filter((d) => d.trim().toLowerCase() !== cur.toLowerCase())
      : [...state.favoriteDirs, cur];
    updateFavoriteStarUI();
    await saveConfigPatch({ favorite_dirs: state.favoriteDirs });
  });

  document.getElementById("btnQuickFolders").addEventListener("click", (e) => {
    e.stopPropagation();
    openQuickFoldersMenu();
  });

  document.getElementById("btnEmptyPickFolder").addEventListener("click", () => {
    document.getElementById("btnPickFolder").click();
  });

  document.getElementById("btnEmptyQuickFolders").addEventListener("click", (e) => {
    e.stopPropagation();
    elAppShell.classList.remove("sidebar-collapsed");
    openQuickFoldersMenu();
  });

  document.getElementById("btnRefresh").addEventListener("click", () => loadEvents());

  const pathDlg = document.getElementById("pathDialog");
  document.getElementById("btnEditPath").addEventListener("click", () => {
    document.getElementById("manualPathInput").value = elFolderPath.textContent || "";
    pathDlg.showModal();
  });
  document.getElementById("btnClosePath").addEventListener("click", () => pathDlg.close());
  document.getElementById("btnCancelPath").addEventListener("click", () => pathDlg.close());
  document.getElementById("pathForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const val = document.getElementById("manualPathInput").value.trim();
    if (!val) return;
    try {
      await switchRootFolder(val);
      pathDlg.close();
    } catch (err) {
      alert(err.message);
    }
  });

  // Search, sort & batch selection bindings
  elSearchInput.addEventListener("input", () => {
    state.searchQuery = elSearchInput.value;
    elBtnClearSearch.classList.toggle("hidden", !state.searchQuery);
    renderEventList();
  });
  elBtnClearSearch.addEventListener("click", () => {
    state.searchQuery = "";
    elSearchInput.value = "";
    elBtnClearSearch.classList.add("hidden");
    renderEventList();
  });
  elEventSortSelect.addEventListener("change", () => {
    state.sortBy = elEventSortSelect.value;
    renderEventList();
  });
  elChkSelectAll.addEventListener("change", () => {
    const filtered = getFilteredSortedEvents();
    if (elChkSelectAll.checked) {
      for (const ev of filtered) state.selectedEventIds.add(ev.id);
    } else {
      for (const ev of filtered) state.selectedEventIds.delete(ev.id);
    }
    renderEventList();
  });
  document.getElementById("btnBatchClear").addEventListener("click", () => {
    state.selectedEventIds.clear();
    renderEventList();
  });
  document.getElementById("btnBatchDelete").addEventListener("click", () => {
    if (state.selectedEventIds.size > 0) openDeleteModal(null, "batch");
  });

  // Undo toast & flush on page hide
  document.getElementById("btnUndoDelete").addEventListener("click", undoPendingDelete);
  document.getElementById("btnDismissUndo").addEventListener("click", commitPendingUndo);
  window.addEventListener("pagehide", () => {
    if (state.pendingUndo) {
      const id = state.pendingUndo.eventId;
      clearTimeout(state.pendingUndo.timerId);
      state.pendingUndo = null;
      fetch(`/api/events/${encodeURIComponent(id)}?recycle=${state.useRecycleBin ? "true" : "false"}`, {
        method: "DELETE",
        keepalive: true,
      }).catch(() => {});
    }
  });

  // Delete modal bindings
  const delDlg = document.getElementById("deleteDialog");
  document.getElementById("btnDeleteClip").addEventListener("click", () => openDeleteModal(state.activeEventId, "single"));
  document.getElementById("btnCloseDelete").addEventListener("click", () => delDlg.close());
  document.getElementById("btnCancelDelete").addEventListener("click", () => delDlg.close());
  document.getElementById("deleteForm").addEventListener("submit", handleDeleteSubmit);

  // Category filter tabs
  document.querySelectorAll(".filter-tab").forEach((tab) => {
    tab.addEventListener("click", () => {
      state.filter = tab.dataset.filter;
      document.querySelectorAll(".filter-tab").forEach((t) => {
        t.classList.toggle("active", t === tab);
        t.setAttribute("aria-selected", t === tab ? "true" : "false");
      });
      renderEventList();
    });
  });

  // Layout mode buttons
  document.querySelectorAll(".seg-btn[data-layout]").forEach((btn) => {
    btn.addEventListener("click", () => applyLayout(btn.dataset.layout));
  });

  // Quick toggles
  document.getElementById("btnToggleHud").addEventListener("click", () => {
    state.showHud = !state.showHud;
    syncToggleStates();
    hud.update(state.globalTime);
    saveConfigPatch({ show_hud: state.showHud });
  });

  document.getElementById("btnToggleMap").addEventListener("click", () => {
    state.showMinimap = !state.showMinimap;
    syncToggleStates();
    saveConfigPatch({ show_minimap: state.showMinimap });
  });

  document.getElementById("btnToggleMirror").addEventListener("click", () => {
    state.mirrorRearSide = !state.mirrorRearSide;
    syncToggleStates();
    saveConfigPatch({ mirror_rear_side: state.mirrorRearSide });
  });

  document.getElementById("btnUnitToggle").addEventListener("click", () => {
    state.speedUnit = state.speedUnit === "kmh" ? "mph" : "kmh";
    syncToggleStates();
    hud.update(state.globalTime);
    saveConfigPatch({ speed_unit: state.speedUnit });
  });

  document.getElementById("btnSnapshot").addEventListener("click", takeSnapshot);
  document.getElementById("btnOpenExport").addEventListener("click", openExportModal);

  // Image Tools (Zoom, Brightness, Contrast)
  document.getElementById("btnImageTools").addEventListener("click", (e) => {
    e.stopPropagation();
    elImageToolsPopover.classList.toggle("hidden");
  });
  document.getElementById("btnCloseImageTools").addEventListener("click", () => {
    elImageToolsPopover.classList.add("hidden");
  });
  elZoomActiveBadge.addEventListener("click", resetImageTools);
  document.getElementById("rngZoom").addEventListener("input", (e) => {
    state.zoomScale = parseFloat(e.target.value) || 1;
    applyZoomAndFilterUI();
  });
  elImageToolsPopover.querySelectorAll("[data-zoom]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.zoomScale = parseFloat(btn.dataset.zoom) || 1;
      if (state.zoomScale <= 1) {
        state.zoomPanX = 0;
        state.zoomPanY = 0;
      }
      applyZoomAndFilterUI();
    });
  });
  document.getElementById("rngBrightness").addEventListener("input", (e) => {
    state.imgBrightness = parseInt(e.target.value, 10) || 100;
    applyZoomAndFilterUI();
  });
  document.getElementById("rngContrast").addEventListener("input", (e) => {
    state.imgContrast = parseInt(e.target.value, 10) || 100;
    applyZoomAndFilterUI();
  });
  document.getElementById("btnNightPreset").addEventListener("click", () => {
    state.imgBrightness = 145;
    state.imgContrast = 125;
    applyZoomAndFilterUI();
  });
  document.getElementById("btnResetImageTools").addEventListener("click", resetImageTools);

  // Close popovers on outside click
  document.addEventListener("click", (e) => {
    if (
      !elQuickFoldersMenu.classList.contains("hidden") &&
      !elQuickFoldersMenu.contains(e.target) &&
      !e.target.closest("#btnQuickFolders, #btnEmptyQuickFolders")
    ) {
      elQuickFoldersMenu.classList.add("hidden");
    }
    if (
      !elImageToolsPopover.classList.contains("hidden") &&
      !elImageToolsPopover.contains(e.target) &&
      !document.getElementById("btnImageTools").contains(e.target)
    ) {
      elImageToolsPopover.classList.add("hidden");
    }
  });

  // Shortcuts help dialog
  const scDlg = document.getElementById("shortcutsDialog");
  document.getElementById("btnShortcutsHelp").addEventListener("click", () => scDlg.showModal());
  document.getElementById("btnCloseShortcuts").addEventListener("click", () => scDlg.close());
  document.getElementById("btnOkShortcuts").addEventListener("click", () => scDlg.close());
  const chkUpdates = document.getElementById("chkCheckUpdates");
  const updStatus = document.getElementById("updateStatusText");
  chkUpdates.addEventListener("change", async () => {
    try {
      const cfg = await apiJson("/api/config", {
        method: "POST",
        body: JSON.stringify({ check_updates: chkUpdates.checked }),
      });
      state.config = cfg;
      if (chkUpdates.checked) {
        await runUpdateCheck(false, updStatus);
      } else {
        updStatus.textContent = "";
      }
    } catch (err) {
      chkUpdates.checked = !chkUpdates.checked;
      updStatus.textContent = `Einstellung konnte nicht gespeichert werden: ${err.message}`;
    }
  });
  document.getElementById("btnCheckUpdateNow").addEventListener("click", () => runUpdateCheck(true, updStatus));
  document.getElementById("btnDismissUpdate").addEventListener("click", () =>
    document.getElementById("updateBanner").classList.add("hidden")
  );

  document.getElementById("btnCopyDiagnostics").addEventListener("click", async () => {
    const btn = document.getElementById("btnCopyDiagnostics");
    const orig = btn.textContent;
    try {
      const res = await apiJson("/api/diagnostics");
      await navigator.clipboard.writeText(res.text || "");
      btn.textContent = "Kopiert ✓";
    } catch (err) {
      btn.textContent = "Fehler";
      console.warn("Diagnose kopieren fehlgeschlagen:", err);
    }
    setTimeout(() => {
      btn.textContent = orig;
    }, 1800);
  });

  // Transport controls
  document.getElementById("btnPlayPause").addEventListener("click", togglePlayPause);
  document.getElementById("btnSkipBack").addEventListener("click", () => seekGlobal(state.globalTime - 15));
  document.getElementById("btnSkipFwd").addEventListener("click", () => seekGlobal(state.globalTime + 15));
  document.getElementById("btnStepBack").addEventListener("click", () => stepFrame(-1));
  document.getElementById("btnStepFwd").addEventListener("click", () => stepFrame(1));

  document.getElementById("selSpeed").addEventListener("change", (e) => {
    state.playbackRate = parseFloat(e.target.value) || 1;
    for (const slot of Object.values(camSlots)) {
      slot.videos[0].playbackRate = state.playbackRate;
      slot.videos[1].playbackRate = state.playbackRate;
    }
  });

  document.getElementById("btnJumpEvent").addEventListener("click", () => {
    if (!state.detail) return;
    const ev = state.detail.event_offset_sec ?? 0;
    seekGlobal(Math.max(0, ev - 8));
  });

  // Trim controls
  document.getElementById("btnToggleTrim").addEventListener("click", () => {
    state.trimVisible = !state.trimVisible;
    updateTrimUI();
  });

  document.getElementById("btnSetIn").addEventListener("click", () => {
    state.trimVisible = true;
    state.trimStart = Math.max(0, Math.min(state.globalTime, state.trimEnd - 1));
    updateTrimUI();
  });

  document.getElementById("btnSetOut").addEventListener("click", () => {
    state.trimVisible = true;
    const maxT = state.detail?.total_duration || 60;
    state.trimEnd = Math.min(maxT, Math.max(state.globalTime, state.trimStart + 1));
    updateTrimUI();
  });

  document.getElementById("btnLoopTrim").addEventListener("click", () => {
    state.trimLoop = !state.trimLoop;
    if (state.trimLoop) {
      state.trimVisible = true;
      if (state.detail && (state.globalTime < state.trimStart || state.globalTime >= state.trimEnd - 0.1)) {
        seekGlobal(state.trimStart, state.isPlaying);
      }
    }
    updateTrimUI();
  });

  // Export & Telemetry modal bindings
  const expDlg = document.getElementById("exportDialog");
  document.getElementById("btnCloseExport").addEventListener("click", () => expDlg.close());
  document.getElementById("btnDismissExport").addEventListener("click", () => expDlg.close());
  document.getElementById("btnMinimizeExport").addEventListener("click", () => expDlg.close());
  document.getElementById("exportForm").addEventListener("submit", handleExportSubmit);
  document.getElementById("btnCancelExportJob").addEventListener("click", async () => {
    if (state.activeExportJobId) {
      await apiJson(`/api/export/${state.activeExportJobId}/cancel`, { method: "POST" });
    }
  });
  document.getElementById("btnExportCsv").addEventListener("click", () => downloadTelemetry("csv", true));
  document.getElementById("btnExportGpx").addEventListener("click", () => downloadTelemetry("gpx", true));
  document.getElementById("btnQuickCsv").addEventListener("click", () => downloadTelemetry("csv", false));
  document.getElementById("btnQuickGpx").addEventListener("click", () => downloadTelemetry("gpx", false));

  // Timeline interactive scrubbing & trim handle dragging
  let dragMode = null; // null | "seek" | "trimStart" | "trimEnd"
  let wasPlayingBeforeDrag = false;

  const ratioFromPointer = (clientX) => {
    const rect = elTimelineTrack.getBoundingClientRect();
    return Math.min(1, Math.max(0, (clientX - rect.left) / Math.max(1, rect.width)));
  };

  elTrimHandleStart.addEventListener("mousedown", (e) => {
    e.stopPropagation();
    dragMode = "trimStart";
  });
  elTrimHandleEnd.addEventListener("mousedown", (e) => {
    e.stopPropagation();
    dragMode = "trimEnd";
  });
  elTimelineTrack.addEventListener("mousedown", (e) => {
    if (!state.detail) return;
    dragMode = "seek";
    wasPlayingBeforeDrag = state.isPlaying;
    if (state.isPlaying) {
      pausePlayback(false);
    }
    scrubTo(ratioFromPointer(e.clientX) * state.detail.total_duration);
  });

  window.addEventListener("mousemove", (e) => {
    if (panDrag && state.detail) {
      const dx = e.clientX - panDrag.startX;
      const dy = e.clientY - panDrag.startY;
      if (Math.hypot(dx, dy) > 4) {
        panDrag.moved = true;
        camSlots[panDrag.cam]?.tile.classList.add("is-panning");
      }
      if (panDrag.moved && panDrag.rect.width && panDrag.rect.height) {
        state.zoomPanX = panDrag.startPanX + dx / panDrag.rect.width;
        state.zoomPanY = panDrag.startPanY + dy / panDrag.rect.height;
        applyZoomAndFilterUI();
      }
      return;
    }
    if (!state.detail || !dragMode) return;
    const total = state.detail.total_duration;
    if (dragMode === "seek") {
      scrubTo(ratioFromPointer(e.clientX) * total);
    } else if (dragMode === "trimStart") {
      state.trimStart = Math.min(ratioFromPointer(e.clientX) * total, state.trimEnd - 1);
      updateTrimUI();
    } else if (dragMode === "trimEnd") {
      state.trimEnd = Math.max(ratioFromPointer(e.clientX) * total, state.trimStart + 1);
      updateTrimUI();
    }
  });

  window.addEventListener("mouseup", () => {
    if (panDrag) {
      camSlots[panDrag.cam]?.tile.classList.remove("is-panning");
      if (panDrag.moved) {
        suppressNextTileClick = true;
        setTimeout(() => {
          suppressNextTileClick = false;
        }, 50);
      }
      panDrag = null;
    }
    if (!dragMode) return;
    const prevMode = dragMode;
    dragMode = null;
    if (prevMode === "seek" && state.detail) {
      if (scrubTimer) {
        clearTimeout(scrubTimer);
        scrubTimer = null;
      }
      pendingScrubTime = null;
      seekGlobal(state.globalTime, wasPlayingBeforeDrag);
    }
  });

  elTimelineTrack.addEventListener("mousemove", (e) => {
    if (!state.detail) return;
    const target = e.target;
    const ratio = ratioFromPointer(e.clientX);
    const tHover = ratio * state.detail.total_duration;

    elTimelineTooltip.style.left = `${ratio * 100}%`;
    if (target.classList.contains("marker-dot") && target.dataset.tip) {
      elTimelineTooltip.textContent = target.dataset.tip;
    } else {
      const wc = formatWallClockAt(tHover).split("  ")[1] || "";
      elTimelineTooltip.textContent = `${formatDuration(tHover)} (${wc})`;
    }
    elTimelineTooltip.classList.remove("hidden");
  });

  elTimelineTrack.addEventListener("mouseleave", () => {
    elTimelineTooltip.classList.add("hidden");
  });

  // Keyboard shortcuts
  window.addEventListener("keydown", (e) => {
    if (e.key === "?" && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) {
      e.preventDefault();
      if (scDlg.open) scDlg.close();
      else scDlg.showModal();
      return;
    }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && state.pendingUndo) {
      e.preventDefault();
      undoPendingDelete();
      return;
    }
    if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;
    if (document.querySelector("dialog[open]")) return;

    if (e.code === "Space") {
      e.preventDefault();
      togglePlayPause();
    } else if (e.key === "ArrowLeft") {
      e.preventDefault();
      seekGlobal(state.globalTime - 5);
    } else if (e.key === "ArrowRight") {
      e.preventDefault();
      seekGlobal(state.globalTime + 5);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      stepEventInList(-1);
    } else if (e.key === "ArrowDown") {
      e.preventDefault();
      stepEventInList(1);
    } else if (e.key === ",") {
      stepFrame(-1);
    } else if (e.key === ".") {
      stepFrame(1);
    } else if (e.key === "Delete") {
      e.preventDefault();
      if (!e.repeat && state.activeEventId) {
        triggerQuickDeleteWithUndo();
      }
    } else if (e.key.toLowerCase() === "g") {
      applyLayout(state.layout === "grid" ? "single" : "grid");
    } else if (e.key.toLowerCase() === "f") {
      applyLayout(state.layout === "pip" ? "grid" : "pip");
    } else if (e.key.toLowerCase() === "h") {
      document.getElementById("btnToggleHud").click();
    } else if (e.key.toLowerCase() === "m") {
      document.getElementById("btnToggleMap").click();
    } else if (e.key.toLowerCase() === "b") {
      elImageToolsPopover.classList.toggle("hidden");
    } else if (e.key.toLowerCase() === "l") {
      document.getElementById("btnLoopTrim").click();
    } else if (e.key.toLowerCase() === "e") {
      document.getElementById("btnJumpEvent").click();
    } else if (e.key.toLowerCase() === "i") {
      document.getElementById("btnSetIn").click();
    } else if (e.key.toLowerCase() === "o") {
      document.getElementById("btnSetOut").click();
    } else if (e.key === "+" || e.key === "=") {
      e.preventDefault();
      state.zoomScale = Math.min(6, Number((state.zoomScale + 0.5).toFixed(2)));
      applyZoomAndFilterUI();
    } else if (e.key === "-") {
      e.preventDefault();
      state.zoomScale = Math.max(1, Number((state.zoomScale - 0.5).toFixed(2)));
      applyZoomAndFilterUI();
    } else if (e.key === "0") {
      resetImageTools();
    } else if (["1", "2", "3", "4", "5", "6"].includes(e.key)) {
      const cams = state.detail?.cameras || [];
      const cam = cams[Number(e.key) - 1];
      if (cam) {
        setMainCamera(cam);
        if (state.layout === "grid") applyLayout("single");
      }
    }
  });
}

init();
