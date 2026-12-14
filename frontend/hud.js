/**
 * Tesla HUD telemetry lookup, live DOM renderer, and snapshot overlay helper.
 */

const GEAR_LABELS = { 0: "P", 1: "D", 2: "R", 3: "N" };
const GEAR_CLASSES = { 0: "gear-p", 1: "gear-d", 2: "gear-r", 3: "gear-n" };

export class HudController {
  constructor() {
    this.elOverlay = document.getElementById("hudOverlay");
    this.elGear = document.getElementById("hudGear");
    this.elAp = document.getElementById("hudAp");
    this.elBlinkLeft = document.getElementById("hudBlinkLeft");
    this.elBlinkRight = document.getElementById("hudBlinkRight");
    this.elSpeed = document.getElementById("hudSpeed");
    this.elUnit = document.getElementById("hudUnit");
    this.elPedalFill = document.getElementById("hudPedalFill");
    this.elWheel = document.getElementById("hudWheel");
    this.elAngleText = document.getElementById("hudAngleText");
    this.elBrakeTag = document.getElementById("hudBrakeTag");
    this.elThrottleTag = document.getElementById("hudThrottleTag");
    this.elGForceTag = document.getElementById("hudGForceTag");

    this.telemetry = [];
    this.visible = true;
    this.speedUnit = "kmh";
    this.lastFrame = null;
    this._cache = {};
  }

  _setText(key, el, val) {
    if (this._cache[key] !== val) {
      this._cache[key] = val;
      el.textContent = val;
    }
  }

  setTelemetry(telemetry) {
    this.telemetry = telemetry || [];
    this.lastFrame = null;
    this._cache = {};
  }

  setVisible(visible) {
    this.visible = Boolean(visible);
    this.elOverlay.classList.toggle("hidden", !this.visible);
  }

  setSpeedUnit(unit) {
    this.speedUnit = unit === "mph" ? "mph" : "kmh";
    this.elUnit.textContent = this.speedUnit === "mph" ? "mph" : "km/h";
  }

  /**
   * Binary search nearest telemetry entry and interpolate continuous values.
   */
  lookupAt(t) {
    const arr = this.telemetry;
    if (!arr || arr.length === 0) return null;

    let lo = 0;
    let hi = arr.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (arr[mid].t < t) lo = mid + 1;
      else hi = mid;
    }

    const curr = arr[lo];
    const prev = lo > 0 ? arr[lo - 1] : curr;
    const nearest = Math.abs(t - prev.t) < Math.abs(curr.t - t) ? prev : curr;
    if (Math.abs(nearest.t - t) > 1.5) {
      return null;
    }

    const span = curr.t - prev.t;
    if (span > 0.001 && span < 0.5 && t >= prev.t && t <= curr.t) {
      const alpha = (t - prev.t) / span;
      return {
        ...nearest,
        speed_mps: prev.speed_mps + (curr.speed_mps - prev.speed_mps) * alpha,
        steering: prev.steering + (curr.steering - prev.steering) * alpha,
        throttle: prev.throttle + (curr.throttle - prev.throttle) * alpha,
      };
    }
    return nearest;
  }

  update(globalTime) {
    if (!this.visible) return;

    const tel = this.lookupAt(globalTime);
    this.lastFrame = tel;

    if (!tel) {
      this._setText("gear", this.elGear, "P");
      if (this._cache.gearCls !== "hud-gear gear-p") {
        this._cache.gearCls = "hud-gear gear-p";
        this.elGear.className = "hud-gear gear-p";
      }
      if (this._cache.ap !== false) {
        this._cache.ap = false;
        this.elAp.classList.remove("active");
      }
      if (this._cache.bl !== false) {
        this._cache.bl = false;
        this.elBlinkLeft.classList.remove("lit");
      }
      if (this._cache.br !== false) {
        this._cache.br = false;
        this.elBlinkRight.classList.remove("lit");
      }
      this._setText("speed", this.elSpeed, "0");
      if (this._cache.pedalW !== "0%") {
        this._cache.pedalW = "0%";
        this.elPedalFill.style.width = "0%";
      }
      if (this._cache.braking !== false) {
        this._cache.braking = false;
        this.elPedalFill.classList.remove("braking");
        this.elBrakeTag.classList.remove("active");
      }
      if (this._cache.wheel !== "rotate(0deg)") {
        this._cache.wheel = "rotate(0deg)";
        this.elWheel.style.transform = "rotate(0deg)";
      }
      this._setText("angle", this.elAngleText, "0°");
      this._setText("throttle", this.elThrottleTag, "Telemetrie: Parken / Aus");
      this._setText("gforce", this.elGForceTag, "G: 0.00");
      return;
    }

    const gearCode = tel.gear ?? 0;
    const gearTxt = GEAR_LABELS[gearCode] || "P";
    const gearCls = `hud-gear ${GEAR_CLASSES[gearCode] || "gear-p"}`;
    this._setText("gear", this.elGear, gearTxt);
    if (this._cache.gearCls !== gearCls) {
      this._cache.gearCls = gearCls;
      this.elGear.className = gearCls;
    }

    const apOn = (tel.ap ?? 0) > 0;
    if (this._cache.ap !== apOn) {
      this._cache.ap = apOn;
      this.elAp.classList.toggle("active", apOn);
    }

    // Blinker pulse (~2.4 Hz)
    const blinkPhase = Math.floor(globalTime * 2.4) % 2 === 0;
    const blOn = Boolean(tel.bl) && blinkPhase;
    const brOn = Boolean(tel.br) && blinkPhase;
    if (this._cache.bl !== blOn) {
      this._cache.bl = blOn;
      this.elBlinkLeft.classList.toggle("lit", blOn);
    }
    if (this._cache.br !== brOn) {
      this._cache.br = brOn;
      this.elBlinkRight.classList.toggle("lit", brOn);
    }

    const factor = this.speedUnit === "mph" ? 2.23694 : 3.6;
    const speedVal = Math.round((tel.speed_mps || 0) * factor);
    this._setText("speed", this.elSpeed, String(speedVal));

    const braking = Boolean(tel.brake);
    const throttle = Math.max(0, Math.min(100, tel.throttle || 0));
    const pedalW = braking ? "100%" : `${throttle.toFixed(0)}%`;
    if (this._cache.braking !== braking) {
      this._cache.braking = braking;
      this.elPedalFill.classList.toggle("braking", braking);
      this.elBrakeTag.classList.toggle("active", braking);
    }
    if (this._cache.pedalW !== pedalW) {
      this._cache.pedalW = pedalW;
      this.elPedalFill.style.width = pedalW;
    }

    const steer = tel.steering || 0;
    const wheelTf = `rotate(${(-steer).toFixed(1)}deg)`;
    if (this._cache.wheel !== wheelTf) {
      this._cache.wheel = wheelTf;
      this.elWheel.style.transform = wheelTf;
    }
    this._setText("angle", this.elAngleText, `${Math.round(steer)}°`);
    this._setText("throttle", this.elThrottleTag, `Strom: ${Math.round(throttle)}%`);
    const gTotal = Math.hypot(tel.ax || 0, tel.ay || 0) / 9.81;
    this._setText("gforce", this.elGForceTag, `G: ${gTotal.toFixed(2)}`);
  }

  /**
   * Draw HUD pill & timestamp onto an export/snapshot 2D canvas.
   */
  drawSnapshotOverlay(ctx, width, height, globalTime, wallClockText, locationText) {
    if (!this.visible) return;
    const tel = this.lookupAt(globalTime);
    const pillW = 340;
    const pillH = 68;
    const x0 = Math.round((width - pillW) / 2);
    const y0 = 16;

    ctx.save();
    ctx.fillStyle = "rgba(13, 16, 23, 0.85)";
    ctx.strokeStyle = "rgba(255, 255, 255, 0.18)";
    ctx.lineWidth = 1.5;
    roundRect(ctx, x0, y0, pillW, pillH, 20);
    ctx.fill();
    ctx.stroke();

    const gearCode = tel ? tel.gear ?? 0 : 0;
    const gearLabel = GEAR_LABELS[gearCode] || "P";
    ctx.fillStyle = gearCode === 1 ? "#3e6ae1" : gearCode === 2 ? "#e31937" : "#2f3542";
    roundRect(ctx, x0 + 16, y0 + 16, 32, 32, 9);
    ctx.fill();

    ctx.fillStyle = "#ffffff";
    ctx.font = "bold 17px Segoe UI, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(gearLabel, x0 + 32, y0 + 33);

    const factor = this.speedUnit === "mph" ? 2.23694 : 3.6;
    const speedVal = tel ? Math.round((tel.speed_mps || 0) * factor) : 0;
    const cx = x0 + pillW / 2;
    ctx.fillStyle = "#f8fafc";
    ctx.font = "800 30px Segoe UI, sans-serif";
    ctx.fillText(String(speedVal), cx, y0 + 26);

    ctx.fillStyle = "#98a2b3";
    ctx.font = "600 11px Segoe UI, sans-serif";
    ctx.fillText(this.speedUnit === "mph" ? "mph" : "km/h", cx, y0 + 48);

    // Steering angle readout on right
    const steer = tel ? Math.round(tel.steering || 0) : 0;
    ctx.fillStyle = "#e2e8f0";
    ctx.font = "700 13px Segoe UI, sans-serif";
    ctx.fillText(`${steer}°`, x0 + pillW - 36, y0 + 34);

    // Bottom timestamp bar
    const meta = [wallClockText, locationText].filter(Boolean).join("   •   ");
    if (meta) {
      ctx.font = "600 14px Segoe UI, sans-serif";
      const tw = ctx.measureText(meta).width;
      const bx = 18;
      const by = height - 48;
      ctx.fillStyle = "rgba(13, 16, 23, 0.82)";
      roundRect(ctx, bx, by, tw + 24, 32, 9);
      ctx.fill();
      ctx.fillStyle = "#eef2f8";
      ctx.textAlign = "left";
      ctx.fillText(meta, bx + 12, by + 17);
    }
    ctx.restore();
  }
}

function roundRect(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.lineTo(x + w - r, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + r);
  ctx.lineTo(x + w, y + h - r);
  ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  ctx.lineTo(x + r, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - r);
  ctx.lineTo(x, y + r);
  ctx.quadraticCurveTo(x, y, x + r, y);
  ctx.closePath();
}
