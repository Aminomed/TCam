# TCam – Lokaler Tesla Dashcam & Wächter-Viewer (Windows)

🇬🇧 [English README](README_EN.md) • 📦 [Download (GitHub Releases)](https://github.com/Aminomed/TCam/releases)

**TCam** ist eine schnelle, komplett lokal laufende Windows-Desktop-App im Tesla-Look zum Sichten, Analysieren, Zuschneiden und Exportieren von TeslaCam-Aufnahmen (`SavedClips`, `SentryClips`, `RecentClips`) – inklusive eingebetteter Fahrzeug-Telemetrie (H.264-SEI).

> **100 % lokal & privat:** Alle Videos und Telemetriedaten bleiben ausschließlich auf deinem PC. Es gibt kein Tracking, keinen Cloud-Upload und keinen Account-Zwang (lediglich für die optionale GPS-Minimap werden Kartenkacheln von OpenStreetMap geladen).

<!-- Screenshot-Platzhalter: Sobald ein anonymisierter Screenshot unter docs/preview.png liegt, hier einbinden:
![TCam Vorschau](docs/preview.png)
-->

---

## Was TCam kann

- **Alle Ansichten wie im Auto:** `Einzel`, `2×2`/`3×2`-`Raster` und `Fokus` (Hauptkamera groß + Seitenkameras). Bei **Wächtermodus-Events** wird automatisch die auslösende Kamera in den Fokus gelegt.
- **Synchronisierte Wiedergabe:** Automatischer Ausgleich von Kamera-Startoffsets, nahtloser 1-Minuten-Segmentwechsel (Dual-Buffer), Einzelbild-Steuerung (`,`/`.`) und Geschwindigkeit `0.25×` bis `4×`.
- **Authentisches Live-HUD:** Geschwindigkeit (`km/h` / `mph`), Gang (`P/D/R/N`), Autopilot-Status, Blinker, Lenkradwinkel, Strompedal/Bremse und G-Kräfte direkt aus den H.264-SEI-Daten.
- **Analyse & Beweissicherung:**
  - **Kennzeichen-Lupe & Nacht-Boost:** Digital-Zoom bis `6×` (Mausrad + Ziehen zum Schwenken) sowie Helligkeits-/Kontrastregler – beides wird auch in PNG-Schnappschüsse (**Foto**) übernommen.
  - **Event- & G-Kraft-Marker** in der Zeitleiste sowie interaktive **GPS-Minimap** (Klick auf Strecke springt direkt an die Stelle).
- **Video- & Daten-Export:**
  - MP4-Schnitt mit `In`/`Out`-Markern und **Loop**-Vorschau (`Einzel`, `Raster` oder `Fokus`), wahlweise verlustfrei (`fast_copy`), per Hardware-Encoder (`NVENC`/`AMF`/`QSV`) oder `libx264` – inklusive optional eingebranntem HUD, Zeitstempel, Straßenname und GPS-Minimap.
  - Läuft auf Wunsch **im Hintergrund** weiter, während man schon den nächsten Clip prüft.
  - **Telemetrie-Export als CSV** (Excel-kompatibel) oder **GPX 1.1 Track**.
- **Schnelle Clip-Verwaltung:**
  - Suche nach Straße, Stadt, Auslöser oder Datum; Sortierung; Vorschaubilder auch für normale Fahrten; USB-Stick-Schnellerkennung & Ordner-Favoriten.
  - Einzel- oder **Batch-Löschen** standardmäßig sicher über den **Windows-Papierkorb**; schnelles Ausmisten per `Entf`-Taste mit **5-Sekunden-Rückgängig-Toast (`Strg+Z`)**.

---

## Installation & Start (Portable-ZIP, kein Python nötig)

1. Lade unter [**Releases**](https://github.com/Aminomed/TCam/releases) die aktuelle **`TCam-v...-Windows-Portable.zip`** herunter und entpacke sie in einen beliebigen Ordner (z. B. `C:\Tools\TCam`).
2. Der entpackte Ordner ist bewusst schlicht aufgebaut:
   ```text
   TCam/
   ├── TCam.exe      ← Starten (öffnet natives WebView2-Fenster)
   └── _internal/    ← Laufzeitumgebung, FFmpeg & Web-UI
   ```
3. Starte **`TCam.exe`** per Doppelklick. Beim Schließen des Fensters wird der lokale Server sofort sauber beendet.

### Hinweis zu Windows SmartScreen
Da dieses kostenlose Open-Source-Projekt kein kostenpflichtiges Code-Signing-Zertifikat besitzt, zeigt Windows 10/11 beim allerersten Start meist einmalig das SmartScreen-Fenster (*„Der Computer wurde durch Windows geschützt“* → *„Weitere Informationen“* → *„Trotzdem ausführen“*).
- Die ZIP-Releases werden **automatisch über GitHub Actions direkt aus dem hier sichtbaren Quellcode** erstellt (inkl. `SHA256SUMS.txt`).
- Alternativ kannst du TCam jederzeit direkt aus dem Python-Quellcode starten (siehe unten).

---

## Alternativ: Aus dem Quellcode starten

Voraussetzungen: **Windows 10/11** und **Python 3.12+** (andere Plattformen werden aktuell nicht unterstützt).

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python run.py
```

Optional: `python run.py --browser` öffnet TCam statt im WebView2-Fenster in Edge/Chrome im `--app=`-Modus.

---

## Speicherorte auf deinem PC

- **Konfiguration & Cache (Thumbs/Telemetrie):** `%LOCALAPPDATA%\TCam\`
- **Protokoll für Fehlermeldungen:** `%LOCALAPPDATA%\TCam\logs\tcam.log` (in der App: `?` → **Diagnose kopieren**)
- **Video-Exporte:** `%USERPROFILE%\Videos\TCam\` (dein Tesla-USB-Stick bleibt unangetastet)

---

## Tastenkürzel

| Taste | Aktion |
|---|---|
| `Leertaste` | Abspielen / Pause |
| `←` / `→` | ±5 Sekunden |
| `,` / `.` | ±1 Frame |
| `↑` / `↓` | Vorheriges / Nächstes Event |
| `G` / `F` / `1–6` | Raster ↔ Einzel / Fokus / Kamera wählen |
| `H` / `M` / `B` | HUD / Karte / Bild & Lupe ein/aus |
| `+` / `-` / `0` | Zoom / Bild-Reset |
| `E` | Zum Event-Auslöser springen |
| `I` / `O` / `L` | Schnitt-In / Out / Loop |
| `Entf` / `Strg+Z` | Aktives Event löschen / Rückgängig (5 s) |
| `?` | Tastenkürzel-Hilfe im Programm |

---

## Lizenz & Hinweis

Veröffentlicht unter der [MIT-Lizenz](LICENSE).

*Unabhängiges Open-Source-Community-Projekt. Es besteht keine Verbindung zu oder Unterstützung durch Tesla, Inc. Kartendaten in der Minimap: © OpenStreetMap-Mitwirkende.*
