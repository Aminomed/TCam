/**
 * Interactive GPS Minimap with Dark Web-Mercator tiles, offline vector grid fallback,
 * driven route polyline, event/peak pins, vehicle heading arrow, and click-to-seek.
 */

export class MinimapController {
  constructor(onSeek) {
    this.onSeek = onSeek;
    this.elWidget = document.getElementById("minimapWidget");
    this.elCanvas = document.getElementById("minimapCanvas");
    this.elEmpty = document.getElementById("minimapEmpty");
    this.elSpeedInfo = document.getElementById("mapSpeedInfo");
    this.ctx = this.elCanvas.getContext("2d");

    this.visible = true;
    this.route = [];
    this.peaks = [];
    this.eventOffset = null;
    this.speedUnit = "kmh";
    this.currentTime = 0;

    // Mercator bounds & tile cache
    this.zoom = 14;
    this.centerX = 0;
    this.centerY = 0;
    this.scalePxPerTile = 256;
    this.tileCache = new Map();
    this.bgCanvas = document.createElement("canvas");
    this.bgCanvas.width = this.elCanvas.width || 212;
    this.bgCanvas.height = this.elCanvas.height || 148;
    this.bgDirty = true;
    this._lastSpeedStr = "";

    this.elCanvas.addEventListener("click", (e) => this._handleClick(e));
  }

  setVisible(visible) {
    this.visible = Boolean(visible);
    this.elWidget.classList.toggle("hidden", !this.visible);
    if (this.visible) {
      // Kacheln erst laden, wenn die Karte wirklich sichtbar ist (Datenschutz:
      // bei ausgeblendeter Karte keine Anfragen an tile.openstreetmap.org).
      if (this.route.length) this._prefetchTiles();
      this.render(this.currentTime);
    }
  }

  setSpeedUnit(unit) {
    this.speedUnit = unit === "mph" ? "mph" : "kmh";
    this.render(this.currentTime);
  }

  setData(route, peaks, eventOffset) {
    this.route = route || [];
    this.peaks = peaks || [];
    this.eventOffset = eventOffset;
    this.bgDirty = true;
    this._lastSpeedStr = "";

    if (!this.route.length) {
      this.elEmpty.classList.remove("hidden");
      this.elSpeedInfo.textContent = "";
      this._clearCanvas();
      return;
    }

    this.elEmpty.classList.add("hidden");
    this._fitRouteBounds();
    if (this.visible) this._prefetchTiles();
    this.render(0);
  }

  _lonToWorldX(lon, z) {
    return ((lon + 180) / 360) * Math.pow(2, z);
  }

  _latToWorldY(lat, z) {
    const rad = (lat * Math.PI) / 180;
    return (
      ((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2) *
      Math.pow(2, z)
    );
  }

  _fitRouteBounds() {
    let minLat = 90, maxLat = -90, minLon = 180, maxLon = -180;
    for (const pt of this.route) {
      if (pt.lat < minLat) minLat = pt.lat;
      if (pt.lat > maxLat) maxLat = pt.lat;
      if (pt.lon < minLon) minLon = pt.lon;
      if (pt.lon > maxLon) maxLon = pt.lon;
    }

    const w = this.elCanvas.width - 36;
    const h = this.elCanvas.height - 36;

    let bestZ = 15;
    for (let z = 17; z >= 10; z--) {
      const dx = (this._lonToWorldX(maxLon, z) - this._lonToWorldX(minLon, z)) * 256;
      const dy = (this._latToWorldY(minLat, z) - this._latToWorldY(maxLat, z)) * 256;
      if (dx <= w && dy <= h) {
        bestZ = z;
        break;
      }
    }

    this.zoom = bestZ;
    const midLat = (minLat + maxLat) / 2;
    const midLon = (minLon + maxLon) / 2;
    this.centerX = this._lonToWorldX(midLon, bestZ);
    this.centerY = this._latToWorldY(midLat, bestZ);
  }

  _toCanvasXY(lat, lon) {
    const wx = this._lonToWorldX(lon, this.zoom);
    const wy = this._latToWorldY(lat, this.zoom);
    const cx = this.elCanvas.width / 2 + (wx - this.centerX) * 256;
    const cy = this.elCanvas.height / 2 + (wy - this.centerY) * 256;
    return [cx, cy];
  }

  _prefetchTiles() {
    const cw = this.elCanvas.width;
    const ch = this.elCanvas.height;
    const minTileX = Math.floor(this.centerX - cw / 512);
    const maxTileX = Math.floor(this.centerX + cw / 512);
    const minTileY = Math.floor(this.centerY - ch / 512);
    const maxTileY = Math.floor(this.centerY + ch / 512);
    const maxN = Math.pow(2, this.zoom);

    for (let tx = minTileX; tx <= maxTileX; tx++) {
      for (let ty = minTileY; ty <= maxTileY; ty++) {
        if (ty < 0 || ty >= maxN) continue;
        const wrappedX = ((tx % maxN) + maxN) % maxN;
        const key = `${this.zoom}/${wrappedX}/${ty}`;
        if (this.tileCache.has(key)) continue;

        const img = new Image();
        img.crossOrigin = "anonymous";
        const entry = { img, loaded: false, failed: false };
        this.tileCache.set(key, entry);

        img.onload = () => {
          entry.loaded = true;
          this.bgDirty = true;
          if (this.visible) this.render(this.currentTime);
        };
        img.onerror = () => {
          entry.failed = true;
        };
        img.src = `https://tile.openstreetmap.org/${key}.png`;
      }
    }
  }

  _clearCanvas() {
    const { width: w, height: h } = this.elCanvas;
    this.ctx.fillStyle = "#0d1118";
    this.ctx.fillRect(0, 0, w, h);
  }

  _findRoutePointAt(t) {
    if (!this.route.length) return null;
    let lo = 0;
    let hi = this.route.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (this.route[mid].t < t) lo = mid + 1;
      else hi = mid;
    }
    const curr = this.route[lo];
    const prev = lo > 0 ? this.route[lo - 1] : curr;
    return Math.abs(t - prev.t) < Math.abs(curr.t - t) ? prev : curr;
  }

  _rebuildBackground() {
    const w = this.elCanvas.width;
    const h = this.elCanvas.height;
    if (this.bgCanvas.width !== w || this.bgCanvas.height !== h) {
      this.bgCanvas.width = w;
      this.bgCanvas.height = h;
    }
    const ctx = this.bgCanvas.getContext("2d");
    ctx.fillStyle = "#0d1118";
    ctx.fillRect(0, 0, w, h);

    // Draw OpenStreetMap tiles with Tesla dark-mode filter once into offscreen cache
    let anyTile = false;
    const minTileX = Math.floor(this.centerX - w / 512);
    const maxTileX = Math.floor(this.centerX + w / 512);
    const minTileY = Math.floor(this.centerY - h / 512);
    const maxTileY = Math.floor(this.centerY + h / 512);
    const maxN = Math.pow(2, this.zoom);

    ctx.save();
    ctx.filter = "invert(92%) hue-rotate(180deg) brightness(0.9) contrast(1.06) saturate(0.42)";
    for (let tx = minTileX; tx <= maxTileX; tx++) {
      for (let ty = minTileY; ty <= maxTileY; ty++) {
        if (ty < 0 || ty >= maxN) continue;
        const wrappedX = ((tx % maxN) + maxN) % maxN;
        const entry = this.tileCache.get(`${this.zoom}/${wrappedX}/${ty}`);
        if (entry && entry.loaded) {
          const dx = w / 2 + (tx - this.centerX) * 256;
          const dy = h / 2 + (ty - this.centerY) * 256;
          ctx.drawImage(entry.img, dx, dy, 256, 256);
          anyTile = true;
        }
      }
    }
    ctx.restore();

    // Subtle radar grid fallback when offline
    if (!anyTile) {
      ctx.strokeStyle = "rgba(255,255,255,0.045)";
      ctx.lineWidth = 1;
      for (let gx = 24; gx < w; gx += 32) {
        ctx.beginPath();
        ctx.moveTo(gx, 0);
        ctx.lineTo(gx, h);
        ctx.stroke();
      }
      for (let gy = 24; gy < h; gy += 32) {
        ctx.beginPath();
        ctx.moveTo(0, gy);
        ctx.lineTo(w, gy);
        ctx.stroke();
      }
    }

    // Full driven route polyline
    ctx.beginPath();
    this.route.forEach((pt, idx) => {
      const [px, py] = this._toCanvasXY(pt.lat, pt.lon);
      if (idx === 0) ctx.moveTo(px, py);
      else ctx.lineTo(px, py);
    });
    ctx.strokeStyle = "rgba(96, 165, 250, 0.38)";
    ctx.lineWidth = 4;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.stroke();

    // Peak markers
    for (const pk of this.peaks) {
      const rp = this._findRoutePointAt(pk.t);
      if (!rp) continue;
      const [px, py] = this._toCanvasXY(rp.lat, rp.lon);
      ctx.beginPath();
      ctx.arc(px, py, 3.5, 0, Math.PI * 2);
      ctx.fillStyle = pk.type === "brake" ? "#fb923c" : "#facc15";
      ctx.fill();
    }

    // Event marker pin
    if (this.eventOffset !== null && this.eventOffset !== undefined) {
      const evPt = this._findRoutePointAt(this.eventOffset);
      if (evPt) {
        const [ex, ey] = this._toCanvasXY(evPt.lat, evPt.lon);
        ctx.beginPath();
        ctx.arc(ex, ey, 6.5, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(227, 25, 55, 0.35)";
        ctx.fill();
        ctx.beginPath();
        ctx.arc(ex, ey, 4, 0, Math.PI * 2);
        ctx.fillStyle = "#e31937";
        ctx.strokeStyle = "#ffffff";
        ctx.lineWidth = 1.5;
        ctx.fill();
        ctx.stroke();
      }
    }

    this.bgDirty = false;
  }

  render(globalTime) {
    this.currentTime = globalTime;
    if (!this.visible || !this.route.length) return;

    if (this.bgDirty) {
      this._rebuildBackground();
    }

    const ctx = this.ctx;
    ctx.drawImage(this.bgCanvas, 0, 0);

    // Driven portion up to currentTime
    ctx.beginPath();
    let started = false;
    for (const pt of this.route) {
      if (pt.t > globalTime + 0.5) break;
      const [px, py] = this._toCanvasXY(pt.lat, pt.lon);
      if (!started) {
        ctx.moveTo(px, py);
        started = true;
      } else {
        ctx.lineTo(px, py);
      }
    }
    if (started) {
      ctx.strokeStyle = "#3e82f7";
      ctx.lineWidth = 3;
      ctx.lineCap = "round";
      ctx.lineJoin = "round";
      ctx.stroke();
    }

    // Current vehicle arrow
    const curPt = this._findRoutePointAt(globalTime);
    if (curPt) {
      const [vx, vy] = this._toCanvasXY(curPt.lat, curPt.lon);
      const rad = ((curPt.hdg || 0) * Math.PI) / 180;
      ctx.save();
      ctx.translate(vx, vy);
      ctx.rotate(rad);
      ctx.beginPath();
      ctx.moveTo(0, -8);
      ctx.lineTo(6, 7);
      ctx.lineTo(0, 4);
      ctx.lineTo(-6, 7);
      ctx.closePath();
      ctx.fillStyle = "#ffffff";
      ctx.strokeStyle = "#3e6ae1";
      ctx.lineWidth = 2;
      ctx.fill();
      ctx.stroke();
      ctx.restore();

      const val =
        this.speedUnit === "mph"
          ? Math.round((curPt.speed_kmh || 0) * 0.621371)
          : Math.round(curPt.speed_kmh || 0);
      const speedStr = `${val} ${this.speedUnit === "mph" ? "mph" : "km/h"}`;
      if (this._lastSpeedStr !== speedStr) {
        this._lastSpeedStr = speedStr;
        this.elSpeedInfo.textContent = speedStr;
      }
    }
  }

  _handleClick(e) {
    if (!this.route.length || !this.onSeek) return;
    const rect = this.elCanvas.getBoundingClientRect();
    const clickX = ((e.clientX - rect.left) / rect.width) * this.elCanvas.width;
    const clickY = ((e.clientY - rect.top) / rect.height) * this.elCanvas.height;

    let bestPt = null;
    let bestDist = Infinity;
    for (const pt of this.route) {
      const [px, py] = this._toCanvasXY(pt.lat, pt.lon);
      const d = Math.hypot(px - clickX, py - clickY);
      if (d < bestDist) {
        bestDist = d;
        bestPt = pt;
      }
    }
    if (bestPt && bestDist < 28) {
      this.onSeek(bestPt.t);
    }
  }
}
