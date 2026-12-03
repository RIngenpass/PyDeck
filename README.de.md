# 🐍 PyDeck

[English](README.md) | *Deutsch*

**PyDeck** ist ein schlankes, lokales Webinterface zum **Starten, Dokumentieren und Verwalten** deiner Python-Scripte – komplett offline und **ohne externe Abhängigkeiten** (nur die Python-Standardbibliothek).

Du startest es mit einem Doppelklick, und im Browser siehst du alle deine Scripte, wofür sie da sind, welche Funktionen sie haben und wie man sie benutzt – und kannst sie direkt ausführen.

---

## ✨ Features

- **Script-Übersicht** – findet automatisch alle `.py`-Dateien im Ordner (inkl. Unterordner), gruppiert nach Verzeichnis, mit Suche.
- **Automatische Doku** – zeigt pro Script Beschreibung (aus Docstring/Kommentaren), Funktionen, Klassen und erkannte Kommandozeilen-Argumente.
- **Eigene Beschreibungen** – Script- und Funktionsbeschreibungen manuell überschreiben (die `.py`-Dateien bleiben unverändert).
- **Starten mit Live-Ausgabe** – Scripte per Klick ausführen, Ausgabe in Echtzeit, Argumente mitgeben, interaktive Eingaben möglich, Stop-Knopf.
- **Argument-Vorlagen** – häufige Aufrufe pro Script speichern.
- **Syntax-Highlighting** – farbige Code-Ansicht **und** ein Editor mit Live-Highlighting (serverseitig via `tokenize`).
- **Code bearbeiten** – direkt im Browser, mit automatischem Backup, Suchen/Ersetzen und Syntax-Prüfung vor dem Speichern.
- **Volltext-Codesuche** über alle Scripte.
- **Datei-Verwaltung** – Scripte anlegen, umbenennen, duplizieren, löschen (mit Sicherung).
- **Paket-/Import-Check** – zeigt benötigte externe Pakete und ob sie installiert sind; fehlende per Klick via `pip` installieren.
- **Dashboard** – Kennzahlen, Verteilung nach Ordner, zuletzt geänderte Scripte, Lauf-Historie (Exit-Code & Dauer).
- **Prozess-Panel** – alle laufenden Scripte mit Stop-Knopf.
- **Tags & Filter**, **Favoriten**, **zuletzt genutzt**.
- **Log** kopieren oder als `.txt` speichern.
- **Einstellungsseite** – Scripte-Ordner, ausgeschlossene Ordner, Port, Python-Interpreter und Sprache konfigurieren.
- **Neustart-Button** – startet die App neu, ohne manuell Beenden/Starten.
- **Sprache** – Oberfläche auf Deutsch oder Englisch, umschaltbar in den Einstellungen.

---

## 🚀 Installation & Start

Voraussetzung: **Python 3.8+** (keine weiteren Pakete nötig).

```bash
python app.py
```

Oder unter Windows: **Doppelklick auf `start.bat`**.

Danach öffnet sich der Browser automatisch unter:

```
http://127.0.0.1:8765
```

Standardmäßig verwaltet PyDeck den **übergeordneten Ordner**. Den Pfad kannst du jederzeit in den **Einstellungen** ändern.

---

## 🔒 Hinweise

- Läuft rein **lokal** (nur über `127.0.0.1` erreichbar).
- Lokale Daten (Favoriten, Beschreibungen, Tags, Historie, Einstellungen) liegen in `store.json` / `settings.json` und sind via `.gitignore` ausgeschlossen.
- `pip install` wird ausschließlich auf deinen expliziten Klick hin ausgeführt.

---

## 📄 Lizenz

[MIT](LICENSE) © 2026 **Rene Ingenpaß**

Bei Nutzung oder Weitergabe muss der Copyright-Hinweis erhalten bleiben.
