# Changelog

## [1.0.0] – 2026-12-13

### Erstes öffentliches Release
- **Desktop-App (Windows 10/11):** Natives WebView2-Fenster (`pywebview`) ohne Konsolenfenster, als Portable-ZIP (`TCam.exe` + `_internal/`) über GitHub Actions gebaut.
- **Multi-Kamera-Player:** `Einzel`, `2×2`/`3×2`-`Raster` (HW3 & HW4) und `Fokus`-Layout inkl. automatischer Wächtermodus-Trigger-Kamera und synchronisierten Kamera-Offsets.
- **Live-HUD & Minimap:** Geschwindigkeit (`km/h`/`mph`), Gang, Autopilot, Blinker, Lenkwinkel, Pedal/Bremse, G-Kräfte (H.264-SEI) sowie OpenStreetMap-Minimap mit Click-to-Seek.
- **Analyse & Schnitt:** `6×` Kennzeichen-Lupe (Zoom/Schwenken), Nacht-Boost (Helligkeit/Kontrast), PNG-Schnappschüsse, `In`/`Out`-Trimmung mit Loop-Modus sowie automatische Zeitleisten-Marker für starkes Bremsen und Querbeschleunigung.
- **Export:** MP4-Export in voller Tesla-Bildrate (36 fps; `fast_copy`, `NVENC`, `AMF`, `QSV`, `libx264`) mit optionalem HUD, Zeitstempel, Minimap & Hintergrund-Warteschlange sowie CSV-/GPX-Telemetrie-Export.
- **Verwaltung & Sicherheit:** Suche/Sortierung, Fallback-Thumbnails, Ordner-Favoriten & USB-Erkennung, Windows-Papierkorb-Löschung + Batch-Löschen + 5s-Undo (`Strg+Z`), `%LOCALAPPDATA%\TCam`-Datentrennung, Loopback-`Host`/`Origin`-Schutz, Fehlerprotokoll (`logs\tcam.log`) und Diagnose-Export mit anonymisierten Benutzerpfaden (`?`-Dialog).
- **Robustheit:** Beschädigte Clips oder `event.json`-Dateien werden übersprungen, statt die Aufnahmeliste zu blockieren; reproduzierbarer Release-Build mit exakt festgelegten Paketversionen.
