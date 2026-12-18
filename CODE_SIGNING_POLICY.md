# Code signing policy

> **Status:** Die Windows-Releases von TCam sind derzeit **nicht** Authenticode-signiert. Eine kostenlose Signatur über das Open-Source-Programm der [SignPath Foundation](https://signpath.org) ist geplant, aber **noch nicht beantragt bzw. bewilligt**. Sobald sie aktiv ist, wird dieser Abschnitt aktualisiert und die vorgeschriebene Nennung („Free code signing provided by SignPath.io, certificate by SignPath Foundation“) ergänzt.

Bis dahin kannst du die Herkunft jedes Downloads auf zwei Wegen prüfen:

1. **Prüfsumme:** Jedes Release enthält `SHA256SUMS.txt`.
   ```powershell
   Get-FileHash .\TCam-v1.0.1-Windows-Portable.zip -Algorithm SHA256
   ```
2. **GitHub-Herkunftsnachweis (Build Provenance):** Ab v1.0.1 wird jedes Release-ZIP und `TCam.exe` per [GitHub Artifact Attestation](https://docs.github.com/en/actions/security-guides/using-artifact-attestations-to-establish-provenance-for-builds) bestätigt. Mit der GitHub CLI:
   ```powershell
   gh attestation verify .\TCam-v1.0.1-Windows-Portable.zip --repo Aminomed/TCam
   ```
   Das beweist, dass die Datei von GitHub Actions aus diesem öffentlichen Repository gebaut wurde.

## Wie Releases entstehen

- Alle Release-Dateien werden **ausschließlich von GitHub Actions** (`.github/workflows/release.yml`) aus dem öffentlichen Quellcode dieses Repositorys gebaut – beim Pushen eines Versions-Tags `vX.Y.Z`.
- Der Build installiert exakt festgelegte Paketversionen (`build/requirements-lock.txt`), führt die Tests aus (die Oberflächentests mit Browser laufen bei jedem Push in der CI), startet `TCam.exe` zur Probe und prüft, dass Lizenzhinweise enthalten sind.
- Jedes Release wird vor dem Taggen manuell freigegeben.

## Team und Rollen

| Rolle | Person | Aufgabe |
|---|---|---|
| Autor (Committer) | [@Aminomed](https://github.com/Aminomed) | Darf Code ohne weitere Prüfung ändern |
| Reviewer | [@Aminomed](https://github.com/Aminomed) | Prüft jede Änderung von außen (Pull Requests) vor dem Merge |
| Approver | [@Aminomed](https://github.com/Aminomed) | Gibt jedes Release bzw. jede Signaturanfrage frei |

Alle Konten mit Schreibrechten nutzen Zwei-Faktor-Authentifizierung.

## Was signiert würde – und was nicht

- Signiert würden nur Dateien, die aus dem Quellcode dieses Projekts gebaut werden (`TCam.exe`).
- Mitgelieferte Programme und Bibliotheken anderer Projekte (z. B. FFmpeg, Python-Laufzeit, Microsoft-WebView2-Bibliotheken) werden **nicht** mit dem Zertifikat dieses Projekts signiert. Ihre Lizenzen stehen in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) bzw. im Release neben `TCam.exe`.
- Offener Punkt vor einem Antrag: Die SignPath Foundation verlangt OSI-Lizenzen für alle Komponenten. Ob die mitgelieferten Microsoft-WebView2-Bibliotheken (über `pywebview`) dafür als zulässig gelten, muss beim Antrag mit SignPath geklärt werden.

## Datenschutz

TCam überträgt **keine** Aufnahmen, Telemetrie- oder Standortdaten an Server des Projekts. Netzwerkzugriffe gibt es nur in zwei Fällen:

- **Kartenkacheln** von `tile.openstreetmap.org`, solange die GPS-Karte eingeblendet ist (abschaltbar mit `M`; dann finden keine Kartenanfragen statt). Dabei erfährt der Kartenserver – wie bei jeder Webkarte – deine IP-Adresse und den angezeigten Kartenausschnitt. Es gilt die [Datenschutzerklärung der OSM Foundation](https://osmfoundation.org/wiki/Privacy_Policy).
- **Update-Prüfung** bei `api.github.com` – nur wenn du sie im `?`-Dialog ausdrücklich einschaltest (Standard: aus) oder dort selbst auf „Jetzt nach Updates suchen“ klickst.
