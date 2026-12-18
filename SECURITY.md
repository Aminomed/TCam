# Sicherheitsrichtlinie / Security Policy

## Unterstützte Versionen

Sicherheitskorrekturen gibt es nur für die **jeweils neueste Version** von TCam. Bitte aktualisiere immer auf das aktuelle Release unter <https://github.com/Aminomed/TCam/releases>.

| Version | Unterstützt |
|---|---|
| neueste 1.x | ✅ |
| ältere Versionen | ❌ (bitte aktualisieren) |

## Sicherheitslücke melden

Bitte melde Sicherheitsprobleme **nicht** als öffentliches Issue.

1. **Bevorzugt:** Über GitHub vertraulich melden – im Repository auf **Security → Report a vulnerability** (Private Vulnerability Reporting).
2. **Falls das nicht verfügbar ist:** Ein Issue mit dem Titel „Security contact“ eröffnen, **ohne Details** – wir melden uns dann für einen vertraulichen Austausch.

Hilfreich sind: betroffene Version, Windows-Version, Schritte zum Nachstellen und – falls vorhanden – eine präparierte Beispieldatei (bitte **ohne** echte Aufnahmen, Kennzeichen oder Standortdaten).

TCam ist ein privates Freizeitprojekt. Wir antworten so schnell wie möglich (in der Regel innerhalb weniger Tage), können aber keine festen Fristen zusagen. Nach der Behebung wird die Lücke im [CHANGELOG](CHANGELOG.md) und in den Release-Notes beschrieben; auf Wunsch wirst du dort genannt.

## Was als Sicherheitsproblem zählt

TCam läuft vollständig lokal: Ein kleiner Server lauscht ausschließlich auf `127.0.0.1`, die Oberfläche läuft im WebView2-Fenster. Relevant sind insbesondere:

- Ausführen von Code oder HTML über präparierte Aufnahmen/`event.json`-Dateien (z. B. von einem fremden USB-Stick),
- Zugriff auf Dateien außerhalb des gewählten TeslaCam- bzw. Export-Ordners,
- Zugriff anderer Webseiten oder Rechner auf den lokalen TCam-Server,
- unbeabsichtigte Übertragung von Daten (Videos, GPS, Pfade) ins Internet.

## Bekannte, behobene Lücken

- **1.0.1:** Texte aus `event.json` (Straße, Stadt, Auslöser) wurden ungefiltert als HTML angezeigt. Eine präparierte Datei konnte dadurch Skriptcode in der App ausführen. Behoben durch konsequentes Escaping und eine strikte Content-Security-Policy. Betroffen: 1.0.0.

---

### English summary

Only the latest release receives security fixes. Please report vulnerabilities privately via **Security → Report a vulnerability** on GitHub (or open an issue titled "Security contact" without details). Do not attach real dashcam footage, licence plates or location data.
