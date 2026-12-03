# 🐍 PyDeck

*English* | [Deutsch](README.de.md)

**PyDeck** is a lightweight, local web interface to **run, document and manage** your Python scripts — fully offline and with **no external dependencies** (standard library only).

Start it with a double-click and, in your browser, you see all your scripts, what they are for, which functions they have and how to use them — and you can run them right away.

---

## ✨ Features

- **Script overview** – automatically finds all `.py` files in the folder (incl. subfolders), grouped by directory, with search.
- **Automatic docs** – shows a description per script (from docstring/comments), functions, classes and detected command-line arguments.
- **Custom descriptions** – override script and function descriptions manually (your `.py` files stay untouched).
- **Run with live output** – execute scripts with a click, output in real time, pass arguments, interactive input supported, stop button.
- **Argument presets** – save frequent invocations per script.
- **Syntax highlighting** – colored source view **and** an editor with live highlighting (server-side via `tokenize`).
- **Edit code** – directly in the browser, with automatic backup, find/replace and a syntax check before saving.
- **Full-text code search** across all scripts.
- **File management** – create, rename, duplicate, delete scripts (with backup).
- **Package / import check** – shows required third-party packages and whether they are installed; install missing ones via `pip` with one click.
- **Dashboard** – key metrics, distribution by folder, recently changed scripts, run history (exit code & duration).
- **Process panel** – all running scripts with a stop button.
- **Tags & filter**, **favorites**, **recently used**.
- **Log** – copy the console output or save it as `.txt`.
- **Settings page** – configure the scripts folder, excluded folders, port, Python interpreter and language.
- **Restart button** – restarts the app without manual stop/start.
- **Language** – interface available in English and German, switchable in settings.

---

## 🚀 Installation & Start

Requirement: **Python 3.8+** (no further packages needed).

```bash
python app.py
```

Or on Windows: **double-click `start.bat`**.

The browser then opens automatically at:

```
http://127.0.0.1:8765
```

By default PyDeck manages the **parent folder**. You can change the path anytime in the **settings**.

---

## 🔒 Notes

- Runs purely **locally** (reachable only via `127.0.0.1`).
- Local data (favorites, descriptions, tags, history, settings) lives in `store.json` / `settings.json` and is excluded via `.gitignore`.
- `pip install` is only ever run on your explicit click.

---

## 📄 License

[MIT](LICENSE) © 2026 **Rene Ingenpaß**

When using or redistributing, the copyright notice must be retained.
