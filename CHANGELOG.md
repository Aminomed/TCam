# Changelog

## [1.0.1] – 2026-12-15

### Sicherheit
- **Behoben: Code-Einschleusung über präparierte `event.json`-Dateien.** Straße, Stadt und Auslöser wurden ungefiltert als HTML angezeigt; eine manipulierte Datei (z. B. auf einem fremden USB-Stick) konnte dadurch Skriptcode in TCam ausführen. Alle Texte werden jetzt sicher dargestellt. Betroffen: 1.0.0 – bitte aktualisieren.
- Strikte **Content-Security-Policy** und weitere Sicherheits-Header für die lokale Oberfläche.
- Neue [`SECURITY.md`](https://github.com/Aminomed/TCam/blob/main/SECURITY.md) mit Meldeweg für Sicherheitslücken; Dependabot hält Python-Pakete und GitHub-Actions aktuell.

### Neu
- **Update-Hinweis (optional):** Im `?`-Dialog lässt sich „Beim Start nach Updates suchen“ einschalten (Standard: aus); bei einer neuen Version erscheint ein Hinweis mit Link zur Download-Seite.
- **Herkunftsnachweis:** Release-ZIP und `TCam.exe` werden per GitHub Artifact Attestation bestätigt (`gh attestation verify`); siehe [Code signing policy](https://github.com/Aminomed/TCam/blob/main/CODE_SIGNING_POLICY.md).

### Lizenzen & Quellenangaben
- Das Release enthält jetzt alle Lizenztexte der mitgelieferten Software neben `TCam.exe` (`LICENSE.txt`, `THIRD_PARTY_NOTICES.txt`, Ordner `licenses\`), inkl. GPL-3.0-Hinweisen und Quellcode-Angaben für FFmpeg.
- GPS-Minimap: Quellenangabe „© OpenStreetMap contributors“ mit Link in der App und eingebrannt in Video-Exporte mit Karte.

### Qualität & Doku
- Automatische Tests für den kompletten Video-Export (mit synthetischen Clips) und die Oberfläche im Browser (inkl. Sicherheits-Regressionstest).
- README: FAQ (WebView2, SmartScreen, Karte offline, Fahrzeuge/Encoder, Updates, Deinstallation) und Abschnitt Datenschutz.

## [1.0.0] – 2026-12-13

### Erstes öffentliches Release
- **Desktop-App (Windows 10/11):** Natives WebView2-Fenster (`pywebview`) ohne Konsolenfenster, als Portable-ZIP (`TCam.exe` + `_internal/`) über GitHub Actions gebaut.
- **Multi-Kamera-Player:** `Einzel`, `2×2`/`3×2`-`Raster` (HW3 & HW4) und `Fokus`-Layout inkl. automatischer Wächtermodus-Trigger-Kamera und synchronisierten Kamera-Offsets.
- **Live-HUD & Minimap:** Geschwindigkeit (`km/h`/`mph`), Gang, Autopilot, Blinker, Lenkwinkel, Pedal/Bremse, G-Kräfte (H.264-SEI) sowie OpenStreetMap-Minimap mit Click-to-Seek.
- **Analyse & Schnitt:** `6×` Kennzeichen-Lupe (Zoom/Schwenken), Nacht-Boost (Helligkeit/Kontrast), PNG-Schnappschüsse, `In`/`Out`-Trimmung mit Loop-Modus sowie automatische Zeitleisten-Marker für starkes Bremsen und Querbeschleunigung.
- **Export:** MP4-Export in voller Tesla-Bildrate (36 fps; `fast_copy`, `NVENC`, `AMF`, `QSV`, `libx264`) mit optionalem HUD, Zeitstempel, Minimap & Hintergrund-Warteschlange sowie CSV-/GPX-Telemetrie-Export.
- **Verwaltung & Sicherheit:** Suche/Sortierung, Fallback-Thumbnails, Ordner-Favoriten & USB-Erkennung, Windows-Papierkorb-Löschung + Batch-Löschen + 5s-Undo (`Strg+Z`), `%LOCALAPPDATA%\TCam`-Datentrennung, Loopback-`Host`/`Origin`-Schutz, Fehlerprotokoll (`logs\tcam.log`) und Diagnose-Export mit anonymisierten Benutzerpfaden (`?`-Dialog).
- **Robustheit:** Beschädigte Clips oder `event.json`-Dateien werden übersprungen, statt die Aufnahmeliste zu blockieren; reproduzierbarer Release-Build mit exakt festgelegten Paketversionen.
