#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Python Verwaltung - lokales Webinterface zum Starten und Dokumentieren
der Python-Scripte in diesem Ordner.

Start:  python app.py
Dann im Browser oeffnen:  http://127.0.0.1:8765

Keine externen Pakete noetig - nur die Python-Standardbibliothek.
"""

import ast
import json
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
import tokenize
import keyword as _kw
import builtins as _bi
import importlib.util
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

# ---------------------------------------------------------------------------
# Konfiguration
# ---------------------------------------------------------------------------
HOST = "127.0.0.1"
PORT = 8765

HERE = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.abspath(os.path.join(HERE, ".."))
STORE_PATH = os.path.join(HERE, "store.json")
RESTART_FLAG = os.path.join(HERE, ".restart")
SETTINGS_PATH = os.path.join(HERE, "settings.json")
DEFAULT_BASE_DIR = BASE_DIR
SRV = [None]

EXCLUDE_DIRS = {
    "_script_manager", "__pycache__", ".git", ".idea", ".vscode",
    "venv", ".venv", "env", "node_modules", "site-packages",
    "vendor", "thirdparty", "dist", "build", ".pytest_cache",
    "esptool-master", "esptool", "espefuse", "espsecure",
    "hashcat", "hashcat-7.1.2", "sqlmapproject-sqlmap-d9d9b5e",
}
EXCLUDE_CONTAINS = ("sqlmap", "esptool", "hashcat")

PYTHON = sys.executable or "python"
RECENT_MAX = 12

RUNS = {}
RUN_LOCK = threading.Lock()
RUN_COUNTER = [0]

# ---------------------------------------------------------------------------
# Persistenter Speicher (Favoriten / Zuletzt / Argument-Vorlagen)
# ---------------------------------------------------------------------------
STORE_LOCK = threading.Lock()


def load_store():
    try:
        with open(STORE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data.setdefault("favorites", [])
    data.setdefault("recent", [])
    data.setdefault("presets", {})   # rel -> [arg-string, ...]
    data.setdefault("descriptions", {})  # rel -> eigener Beschreibungstext
    data.setdefault("tags", {})          # rel -> [tag, ...]
    data.setdefault("history", [])       # letzte Ausfuehrungen
    data.setdefault("func_desc", {})     # rel -> {funktionsname: text}
    return data


def save_store(data):
    tmp = STORE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STORE_PATH)


def store_toggle_fav(rel):
    with STORE_LOCK:
        d = load_store()
        if rel in d["favorites"]:
            d["favorites"].remove(rel)
        else:
            d["favorites"].insert(0, rel)
        save_store(d)
        return d


def store_add_recent(rel):
    with STORE_LOCK:
        d = load_store()
        if rel in d["recent"]:
            d["recent"].remove(rel)
        d["recent"].insert(0, rel)
        d["recent"] = d["recent"][:RECENT_MAX]
        save_store(d)
        return d


def store_add_preset(rel, value):
    with STORE_LOCK:
        d = load_store()
        lst = d["presets"].setdefault(rel, [])
        if value and value not in lst:
            lst.insert(0, value)
        save_store(d)
        return d


def store_del_preset(rel, value):
    with STORE_LOCK:
        d = load_store()
        lst = d["presets"].get(rel, [])
        if value in lst:
            lst.remove(value)
        if not lst and rel in d["presets"]:
            del d["presets"][rel]
        save_store(d)
        return d


def store_set_desc(rel, text):
    text = (text or "").strip()
    with STORE_LOCK:
        d = load_store()
        if text:
            d["descriptions"][rel] = text
        elif rel in d["descriptions"]:
            del d["descriptions"][rel]
        save_store(d)
        return d


def build_dashboard():
    scripts = list_scripts()
    store = load_store()
    descs = store.get("descriptions", {})
    with_args = inter = direct = undoc = 0
    by_folder = {}
    for s in scripts:
        by_folder[s["folder"]] = by_folder.get(s["folder"], 0) + 1
        full = os.path.join(BASE_DIR, s["rel"])
        fa = fi = fm = False
        doc = bool(s["summary"])
        try:
            txt = _read_text(full)
            tree = ast.parse(txt)
            fa = bool(_find_argparse(tree))
            fi = "input(" in txt
            fm = "__main__" in txt
        except Exception:
            pass
        if descs.get(s["rel"]):
            doc = True
        with_args += 1 if fa else 0
        inter += 1 if fi else 0
        direct += 1 if fm else 0
        undoc += 0 if doc else 1

    def slim(s):
        return {"rel": s["rel"], "name": s["name"], "folder": s["folder"],
                "mtime": s["mtime"], "size": s["size"]}

    return {
        "total": len(scripts),
        "folders": len(by_folder),
        "with_args": with_args, "interactive": inter,
        "direct": direct, "undocumented": undoc,
        "by_folder": sorted(by_folder.items(), key=lambda x: -x[1])[:10],
        "recent_modified": [slim(s) for s in sorted(scripts, key=lambda x: -x["mtime"])[:8]],
        "biggest": [slim(s) for s in sorted(scripts, key=lambda x: -x["size"])[:5]],
        "undocumented_list": [slim(s) for s in scripts
                              if not (descs.get(s["rel"]) or s["summary"])][:15],
        "favorites": store.get("favorites", []),
        "recent": store.get("recent", []),
    }


# ---------------------------------------------------------------------------
# Scripte finden
# ---------------------------------------------------------------------------
def _skip_dir(name):
    low = name.lower()
    if low in EXCLUDE_DIRS:
        return True
    for part in EXCLUDE_CONTAINS:
        if part in low:
            return True
    return False


def list_scripts():
    items = []
    for root, dirs, files in os.walk(BASE_DIR):
        dirs[:] = [d for d in dirs if not _skip_dir(d)]
        for fn in files:
            if not fn.lower().endswith(".py"):
                continue
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, BASE_DIR)
            folder = os.path.dirname(rel) or "."
            try:
                size = os.path.getsize(full)
                mtime = os.path.getmtime(full)
            except OSError:
                size, mtime = 0, 0
            items.append({
                "rel": rel.replace("\\", "/"),
                "name": fn,
                "folder": folder.replace("\\", "/"),
                "size": size,
                "mtime": mtime,
                "summary": quick_summary(full),
            })
    items.sort(key=lambda x: (x["folder"].lower(), x["name"].lower()))
    return items


def _read_text(path):
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            with open(path, "r", encoding=enc) as f:
                return f.read()
        except (UnicodeDecodeError, LookupError):
            continue
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def _leading_comment(src):
    lines = []
    for raw in src.splitlines():
        s = raw.strip()
        if s.startswith("#!"):
            continue
        if s.startswith("# -*-") or "coding:" in s:
            continue
        if s.startswith("#"):
            lines.append(s.lstrip("#").strip())
            continue
        if s == "":
            if lines:
                break
            continue
        break
    return "\n".join(lines).strip()


def quick_summary(path):
    try:
        src = _read_text(path)
    except OSError:
        return ""
    try:
        doc = ast.get_docstring(ast.parse(src))
    except (SyntaxError, ValueError):
        doc = None
    text = (doc or "").strip() or _leading_comment(src)
    if not text:
        return ""
    return text.splitlines()[0].strip()[:160]


def _arg_signature(func):
    a = func.args
    parts = []
    posonly = getattr(a, "posonlyargs", [])
    for arg in posonly:
        parts.append(arg.arg)
    if posonly:
        parts.append("/")
    defaults = list(a.defaults)
    pos = list(a.args)
    n_without = len(pos) - len(defaults)
    for i, arg in enumerate(pos):
        parts.append(arg.arg + "=..." if i >= n_without else arg.arg)
    if a.vararg:
        parts.append("*" + a.vararg.arg)
    elif a.kwonlyargs:
        parts.append("*")
    for arg in a.kwonlyargs:
        parts.append(arg.arg + "=...")
    if a.kwarg:
        parts.append("**" + a.kwarg.arg)
    return "(" + ", ".join(parts) + ")"


def _const_str(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _find_argparse(tree):
    args = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "add_argument"):
            names = [v for v in (_const_str(a) for a in node.args) if v]
            help_txt, default, required = "", None, False
            for kw in node.keywords:
                if kw.arg == "help":
                    help_txt = _const_str(kw.value) or ""
                elif kw.arg == "default":
                    c = _const_str(kw.value)
                    default = c if c is not None else "..."
                elif kw.arg == "required":
                    required = isinstance(kw.value, ast.Constant) and bool(kw.value.value)
            if names:
                args.append({"names": names, "help": help_txt,
                             "default": default, "required": required})
    return args


def extract_metadata(rel):
    full = _safe_full(rel)
    src = _read_text(full)
    meta = {"rel": rel, "name": os.path.basename(full), "description": "",
            "functions": [], "classes": [], "argparse": [],
            "uses_input": False, "has_main": False, "error": ""}
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        meta["error"] = "Syntaxfehler beim Lesen: %s (Zeile %s)" % (e.msg, e.lineno)
        meta["description"] = _leading_comment(src)
        return meta

    meta["description"] = (ast.get_docstring(tree) or "").strip() or _leading_comment(src)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            pre = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
            doc = (ast.get_docstring(node) or "").strip().splitlines()
            meta["functions"].append({"name": pre + node.name,
                                      "signature": _arg_signature(node),
                                      "doc": doc[0] if doc else ""})
        elif isinstance(node, ast.ClassDef):
            methods = [n.name for n in node.body
                       if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
            meta["classes"].append({"name": node.name, "methods": methods})

    meta["argparse"] = _find_argparse(tree)
    meta["uses_input"] = "input(" in src
    meta["has_main"] = "__main__" in src
    return meta


# ---------------------------------------------------------------------------
# Prozesse starten / streamen
# ---------------------------------------------------------------------------
def _safe_full(rel):
    rel = rel.replace("\\", "/").lstrip("/")
    full = os.path.abspath(os.path.join(BASE_DIR, rel))
    if os.path.commonpath([full, BASE_DIR]) != BASE_DIR:
        raise ValueError("Pfad ausserhalb des Basisordners")
    if not os.path.isfile(full):
        raise FileNotFoundError(rel)
    return full


def _reader(rid, proc, q):
    try:
        for line in iter(proc.stdout.readline, ""):
            q.put(line.rstrip("\n"))
    finally:
        proc.stdout.close()
        proc.wait()
        q.put(None)
        with RUN_LOCK:
            r = RUNS.get(rid)
            if r:
                r["done"] = True
                dur = round(time.time() - r.get("start", time.time()), 1)
                store_add_history({
                    "rel": r.get("rel"), "args": r.get("args", ""),
                    "kind": r.get("kind", "script"),
                    "when": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "dur": dur, "exit": proc.returncode,
                })
        threading.Timer(15, lambda: RUNS.pop(rid, None)).start()


def _spawn(cmd, cwd, rel, args, kind="script"):
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace",
                            bufsize=1, env=env, **kwargs)
    q = queue.Queue()
    with RUN_LOCK:
        RUN_COUNTER[0] += 1
        rid = str(RUN_COUNTER[0])
        RUNS[rid] = {"proc": proc, "queue": q, "rel": rel, "args": args,
                     "kind": kind, "start": time.time(), "done": False}
    threading.Thread(target=_reader, args=(rid, proc, q), daemon=True).start()
    return rid


def start_run(rel, raw_args):
    full = _safe_full(rel)
    try:
        import shlex
        argv = shlex.split(raw_args, posix=False) if raw_args.strip() else []
    except ValueError:
        argv = raw_args.split()
    rid = _spawn([PYTHON, "-u", full] + argv, os.path.dirname(full),
                 rel.replace("\\", "/"), raw_args, "script")
    store_add_recent(rel.replace("\\", "/"))
    return rid


def start_pip(modules):
    pkgs = [PIP_MAP.get(m, m) for m in modules if m]
    if not pkgs:
        raise ValueError("keine Pakete angegeben")
    return _spawn([PYTHON, "-m", "pip", "install"] + pkgs, BASE_DIR,
                  "pip install " + " ".join(pkgs), " ".join(pkgs), "pip")


def stop_run(rid):
    with RUN_LOCK:
        run = RUNS.get(rid)
    if not run:
        return False
    proc = run["proc"]
    try:
        proc.terminate()
        time.sleep(0.3)
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass
    return True


def send_stdin(rid, data):
    with RUN_LOCK:
        run = RUNS.get(rid)
    if not run:
        return False
    try:
        run["proc"].stdin.write(data + "\n")
        run["proc"].stdin.flush()
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# HTTP-Handler
# ---------------------------------------------------------------------------
BUILTINS = set(dir(_bi))


def _hesc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def highlight_py(src):
    """Python-Quelltext token-genau als farbiges HTML (serverseitig, stdlib)."""
    import io
    src_t = src if src.endswith("\n") else src + "\n"
    line_starts = [0]
    for ln in src_t.splitlines(keepends=True):
        line_starts.append(line_starts[-1] + len(ln))

    def off(r, c):
        return line_starts[r - 1] + c

    out, last, prev = [], 0, None
    try:
        for tok in tokenize.generate_tokens(io.StringIO(src_t).readline):
            ttype, tstr, start, end, _ = tok
            so, eo = off(*start), off(*end)
            if so > last:
                out.append(_hesc(src_t[last:so]))
            name = tokenize.tok_name.get(ttype, "")
            text = src_t[so:eo]
            cls = None
            if name == "COMMENT":
                cls = "cm"
            elif "STRING" in name:
                cls = "s"
            elif name == "NUMBER":
                cls = "n"
            elif name == "OP":
                cls = "op"
            elif name == "NAME":
                if _kw.iskeyword(tstr):
                    cls = "k"
                elif tstr in BUILTINS:
                    cls = "b"
                elif prev in ("def", "class"):
                    cls = "fn"
                else:
                    cls = "id"
            if text:
                out.append('<span class="%s">%s</span>' % (cls, _hesc(text)) if cls else _hesc(text))
            if name in ("NAME", "OP"):
                prev = tstr
            elif name not in ("NL", "NEWLINE", "INDENT", "DEDENT", "COMMENT"):
                prev = None
            last = eo
        if last < len(src_t):
            out.append(_hesc(src_t[last:]))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return {"html": _hesc(src), "lines": src.count("\n") + 1}

    html = "".join(out)
    if not src.endswith("\n") and html.endswith("\n"):
        html = html[:-1]
    return {"html": html, "lines": html.count("\n") + 1}


def save_script(rel, content, force=False):
    full = _safe_full(rel)
    if not full.lower().endswith(".py"):
        raise ValueError("nur .py-Dateien erlaubt")
    syntax = None
    try:
        compile(content, full, "exec")
    except SyntaxError as e:
        syntax = {"line": e.lineno, "offset": e.offset, "msg": e.msg}
    if syntax and not force:
        return {"ok": False, "syntax_error": syntax}
    bdir = os.path.join(HERE, "_backups")
    try:
        os.makedirs(bdir, exist_ok=True)
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            old = f.read()
        ts = time.strftime("%Y%m%d-%H%M%S")
        bname = os.path.basename(full) + "." + ts + ".bak"
        with open(os.path.join(bdir, bname), "w", encoding="utf-8") as f:
            f.write(old)
    except OSError:
        pass
    with open(full, "w", encoding="utf-8", newline="") as f:
        f.write(content)
    return {"ok": True, "bytes": len(content.encode("utf-8")),
            "warned": bool(syntax), "syntax_error": syntax}


def reveal_path(rel):
    full = _safe_full(rel) if rel else BASE_DIR
    folder = os.path.dirname(full) if rel else BASE_DIR
    try:
        if os.name == "nt":
            cmd = ('explorer /select,"%s"' % full) if rel else ('explorer "%s"' % folder)
            subprocess.Popen(cmd)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", full] if rel else ["open", folder])
        else:
            subprocess.Popen(["xdg-open", folder])
    except Exception as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True}


def store_set_func_desc(rel, func, text):
    text = (text or "").strip()
    with STORE_LOCK:
        d = load_store()
        fd = d["func_desc"].setdefault(rel, {})
        if text:
            fd[func] = text
        elif func in fd:
            del fd[func]
        if not fd and rel in d["func_desc"]:
            del d["func_desc"][rel]
        save_store(d)
        return d


def load_settings():
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_settings(data):
    tmp = SETTINGS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SETTINGS_PATH)


def apply_settings():
    global BASE_DIR, PORT, PYTHON, EXCLUDE_DIRS
    s = load_settings()
    if s.get("base_dir") and os.path.isdir(s["base_dir"]):
        BASE_DIR = os.path.abspath(s["base_dir"])
    if s.get("port"):
        try:
            PORT = int(s["port"])
        except (ValueError, TypeError):
            pass
    if s.get("python"):
        PYTHON = s["python"]
    for x in (s.get("exclude_extra") or []):
        if x.strip():
            EXCLUDE_DIRS.add(x.strip().lower())


def get_settings():
    s = load_settings()
    return {"base_dir": BASE_DIR, "default_base_dir": DEFAULT_BASE_DIR,
            "port": PORT, "python": PYTHON,
            "exclude_extra": s.get("exclude_extra", []),
            "lang": s.get("lang", "de"),
            "base_valid": os.path.isdir(BASE_DIR)}


def set_settings(body):
    global BASE_DIR
    s = load_settings()
    restart = False
    bd = (body.get("base_dir") or "").strip()
    if bd:
        full = os.path.abspath(bd)
        if not os.path.isdir(full):
            return {"error": "Ordner existiert nicht: " + full}
        s["base_dir"] = full
    port = body.get("port")
    if port:
        try:
            if int(port) != PORT:
                s["port"] = int(port); restart = True
        except (ValueError, TypeError):
            return {"error": "ungueltiger Port"}
    py = (body.get("python") or "").strip()
    if py and py != PYTHON:
        s["python"] = py; restart = True
    ex = body.get("exclude_extra")
    if ex is not None:
        s["exclude_extra"] = [x.strip() for x in ex if x and x.strip()]
    lg = body.get("lang")
    if lg in ("de", "en"):
        s["lang"] = lg
    save_settings(s)
    apply_settings()
    return {"ok": True, "restart_needed": restart, "base_dir": BASE_DIR}


def store_set_tags(rel, tags):
    tags = [t.strip() for t in (tags or []) if t and t.strip()]
    seen, clean = set(), []
    for t in tags:
        if t.lower() not in seen:
            seen.add(t.lower()); clean.append(t)
    with STORE_LOCK:
        d = load_store()
        if clean:
            d["tags"][rel] = clean
        elif rel in d["tags"]:
            del d["tags"][rel]
        save_store(d)
        return d


def store_add_history(entry):
    with STORE_LOCK:
        d = load_store()
        d["history"].insert(0, entry)
        d["history"] = d["history"][:100]
        save_store(d)


def store_remove_rel(rel):
    with STORE_LOCK:
        d = load_store()
        d["favorites"] = [x for x in d["favorites"] if x != rel]
        d["recent"] = [x for x in d["recent"] if x != rel]
        for k in ("presets", "descriptions", "tags"):
            d[k].pop(rel, None)
        save_store(d)


def store_move_rel(rel, new):
    with STORE_LOCK:
        d = load_store()
        d["favorites"] = [new if x == rel else x for x in d["favorites"]]
        d["recent"] = [new if x == rel else x for x in d["recent"]]
        for k in ("presets", "descriptions", "tags"):
            if rel in d[k]:
                d[k][new] = d[k].pop(rel)
        save_store(d)


TEMPLATES = {
    "leer": "",
    "basic": '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""\nBeschreibung des Scripts.\n"""\n\n\ndef main():\n    pass\n\n\nif __name__ == "__main__":\n    main()\n',
    "argparse": '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""\nBeschreibung des Scripts.\n"""\nimport argparse\n\n\ndef main():\n    parser = argparse.ArgumentParser(description="Beschreibung")\n    parser.add_argument("--beispiel", help="ein Beispielargument")\n    args = parser.parse_args()\n    print(args)\n\n\nif __name__ == "__main__":\n    main()\n',
}


def _san_name(name):
    name = os.path.basename((name or "").replace("\\", "/")).strip()
    if not name.lower().endswith(".py"):
        name += ".py"
    if name in (".py", "") or re.search(r'[\\/:*?"<>|]', name):
        raise ValueError("ungueltiger Dateiname")
    return name


def _rel_of(full):
    return os.path.relpath(full, BASE_DIR).replace("\\", "/")


def new_script(folder, name, template):
    name = _san_name(name)
    reldir = "" if folder in (".", "", None) else folder.replace("\\", "/")
    target_dir = os.path.abspath(os.path.join(BASE_DIR, reldir))
    if os.path.commonpath([target_dir, BASE_DIR]) != BASE_DIR:
        raise ValueError("Ordner ausserhalb des Basisordners")
    os.makedirs(target_dir, exist_ok=True)
    full = os.path.join(target_dir, name)
    if os.path.exists(full):
        raise ValueError("Datei existiert bereits")
    with open(full, "w", encoding="utf-8", newline="") as f:
        f.write(TEMPLATES.get(template, ""))
    return {"ok": True, "rel": _rel_of(full)}


def rename_script(rel, newname):
    full = _safe_full(rel)
    nm = _san_name(newname)
    newfull = os.path.join(os.path.dirname(full), nm)
    if os.path.exists(newfull):
        raise ValueError("Zielname existiert bereits")
    os.rename(full, newfull)
    newrel = _rel_of(newfull)
    store_move_rel(rel, newrel)
    return {"ok": True, "rel": newrel}


def duplicate_script(rel):
    full = _safe_full(rel)
    d, base = os.path.dirname(full), os.path.basename(full)[:-3]
    cand = base + "_kopie.py"
    i = 2
    while os.path.exists(os.path.join(d, cand)):
        cand = base + "_kopie%d.py" % i
        i += 1
    newfull = os.path.join(d, cand)
    with open(full, "r", encoding="utf-8", errors="replace") as f:
        data = f.read()
    with open(newfull, "w", encoding="utf-8", newline="") as f:
        f.write(data)
    return {"ok": True, "rel": _rel_of(newfull)}


def delete_script(rel):
    full = _safe_full(rel)
    bdir = os.path.join(HERE, "_backups")
    try:
        os.makedirs(bdir, exist_ok=True)
        ts = time.strftime("%Y%m%d-%H%M%S")
        with open(full, "r", encoding="utf-8", errors="replace") as f:
            old = f.read()
        with open(os.path.join(bdir, os.path.basename(full) + ".DELETED." + ts + ".bak"), "w", encoding="utf-8") as f:
            f.write(old)
    except OSError:
        pass
    os.remove(full)
    store_remove_rel(rel)
    return {"ok": True}


def grep_scripts(q):
    q2 = (q or "").lower()
    if len(q2) < 2:
        return {"q": q, "results": [], "files": 0}
    res = []
    for s in list_scripts():
        full = os.path.join(BASE_DIR, s["rel"])
        try:
            txt = _read_text(full)
        except OSError:
            continue
        hits = []
        for i, line in enumerate(txt.splitlines(), 1):
            if q2 in line.lower():
                hits.append({"line": i, "text": line.strip()[:200]})
                if len(hits) >= 8:
                    break
        if hits:
            res.append({"rel": s["rel"], "name": s["name"], "folder": s["folder"], "hits": hits})
        if len(res) >= 40:
            break
    return {"q": q, "results": res, "files": len(res)}


PIP_MAP = {"cv2": "opencv-python", "bs4": "beautifulsoup4", "yaml": "pyyaml",
           "PIL": "pillow", "dotenv": "python-dotenv", "serial": "pyserial",
           "Crypto": "pycryptodome", "sklearn": "scikit-learn",
           "mysql": "mysql-connector-python", "dateutil": "python-dateutil",
           "win32com": "pywin32", "win32api": "pywin32", "docx": "python-docx"}


def imports_of(rel):
    full = _safe_full(rel)
    try:
        tree = ast.parse(_read_text(full))
    except SyntaxError as e:
        return {"error": "Syntaxfehler: %s" % e.msg, "modules": []}
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for n in node.names:
                mods.add(n.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module and node.level == 0:
                mods.add(node.module.split(".")[0])
    std = set(getattr(sys, "stdlib_module_names", ()))
    out = []
    for m in sorted(mods):
        if not m or m in std or m.startswith("_"):
            continue
        try:
            installed = importlib.util.find_spec(m) is not None
        except Exception:
            installed = False
        out.append({"module": m, "package": PIP_MAP.get(m, m), "installed": installed})
    return {"modules": out}


def running_list():
    now = time.time()
    out = []
    with RUN_LOCK:
        items = list(RUNS.items())
    for rid, r in items:
        try:
            alive = not r.get("done") and r["proc"].poll() is None
        except Exception:
            alive = False
        if alive:
            out.append({"id": rid, "rel": r.get("rel"), "args": r.get("args"),
                        "kind": r.get("kind", "script"), "elapsed": round(now - r.get("start", now), 1)})
    return {"running": out}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parsed = urlparse(self.path)
        qs = parse_qs(parsed.query)
        try:
            if parsed.path == "/":
                self._send(200, PAGE, "text/html; charset=utf-8")
            elif parsed.path == "/api/scripts":
                self._send(200, {"base": BASE_DIR, "python": PYTHON,
                                 "scripts": list_scripts(), "store": load_store()})
            elif parsed.path == "/api/meta":
                self._send(200, extract_metadata(qs.get("path", [""])[0]))
            elif parsed.path == "/api/source":
                self._send(200, {"source": _read_text(_safe_full(qs.get("path", [""])[0]))})
            elif parsed.path == "/api/highlight":
                self._send(200, highlight_py(_read_text(_safe_full(qs.get("path", [""])[0]))))
            elif parsed.path == "/api/dashboard":
                self._send(200, build_dashboard())
            elif parsed.path == "/api/grep":
                self._send(200, grep_scripts(qs.get("q", [""])[0]))
            elif parsed.path == "/api/imports":
                self._send(200, imports_of(qs.get("path", [""])[0]))
            elif parsed.path == "/api/running":
                self._send(200, running_list())
            elif parsed.path == "/api/history":
                self._send(200, {"history": load_store().get("history", [])})
            elif parsed.path == "/api/settings":
                self._send(200, get_settings())
            elif parsed.path == "/api/stream":
                self._stream(qs.get("id", [""])[0])
            else:
                self._send(404, {"error": "not found"})
        except Exception as e:
            self._send(400, {"error": str(e), "trace": traceback.format_exc()})

    def do_POST(self):
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except ValueError:
            body = {}
        try:
            p = parsed.path
            if p == "/api/run":
                self._send(200, {"id": start_run(body.get("path", ""), body.get("args", ""))})
            elif p == "/api/stop":
                self._send(200, {"ok": stop_run(body.get("id", ""))})
            elif p == "/api/stdin":
                self._send(200, {"ok": send_stdin(body.get("id", ""), body.get("data", ""))})
            elif p == "/api/fav":
                self._send(200, store_toggle_fav(body.get("path", "")))
            elif p == "/api/preset":
                rel, val, act = body.get("path", ""), body.get("value", ""), body.get("action", "add")
                self._send(200, store_del_preset(rel, val) if act == "del" else store_add_preset(rel, val))
            elif p == "/api/desc":
                self._send(200, store_set_desc(body.get("path", ""), body.get("value", "")))
            elif p == "/api/save":
                self._send(200, save_script(body.get("path", ""), body.get("content", ""), bool(body.get("force"))))
            elif p == "/api/new":
                self._send(200, new_script(body.get("folder", ""), body.get("name", ""), body.get("template", "basic")))
            elif p == "/api/rename":
                self._send(200, rename_script(body.get("path", ""), body.get("name", "")))
            elif p == "/api/duplicate":
                self._send(200, duplicate_script(body.get("path", "")))
            elif p == "/api/delete":
                self._send(200, delete_script(body.get("path", "")))
            elif p == "/api/pipinstall":
                self._send(200, {"id": start_pip(body.get("modules", []))})
            elif p == "/api/tags":
                self._send(200, store_set_tags(body.get("path", ""), body.get("tags", [])))
            elif p == "/api/funcdesc":
                self._send(200, store_set_func_desc(body.get("path", ""), body.get("func", ""), body.get("value", "")))
            elif p == "/api/settings":
                self._send(200, set_settings(body))
            elif p == "/api/check":
                err = None
                try:
                    compile(body.get("content", ""), "<check>", "exec")
                except SyntaxError as e:
                    err = {"line": e.lineno, "offset": e.offset, "msg": e.msg}
                self._send(200, {"ok": err is None, "syntax_error": err})
            elif p == "/api/reveal":
                self._send(200, reveal_path(body.get("path", "")))
            elif p == "/api/highlight_text":
                self._send(200, highlight_py(body.get("content", "")))
            elif p == "/api/restart":
                try:
                    with open(RESTART_FLAG, "w", encoding="utf-8") as f:
                        f.write("1")
                except OSError:
                    pass
                threading.Thread(target=lambda: (time.sleep(0.4), SRV[0] and SRV[0].shutdown()), daemon=True).start()
                self._send(200, {"ok": True})
            else:
                self._send(404, {"error": "not found"})
        except Exception as e:
            self._send(400, {"error": str(e)})

    def _stream(self, rid):
        with RUN_LOCK:
            run = RUNS.get(rid)
        if not run:
            self._send(404, {"error": "unbekannte Ausfuehrung"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        q = run["queue"]
        try:
            while True:
                try:
                    line = q.get(timeout=1.0)
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                if line is None:
                    self.wfile.write(b"event: done\ndata: end\n\n")
                    self.wfile.flush()
                    break
                self.wfile.write(("data: " + json.dumps(line, ensure_ascii=False) + "\n\n").encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with RUN_LOCK:
                RUNS.pop(rid, None)


# ---------------------------------------------------------------------------
# HTML / JS
# ---------------------------------------------------------------------------
PAGE = r"""<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Python Verwaltung</title>
<style>
  :root{
    --bg:#0f1115; --panel:#171a21; --panel2:#1d212b; --border:#2a2f3a;
    --txt:#e6e9ef; --muted:#9aa4b2; --accent:#6ea8fe; --green:#3fb950;
    --red:#f85149; --amber:#d29922; --star:#e3b341;
    --mono:ui-monospace,"Cascadia Code",Consolas,monospace;
  }
  *{box-sizing:border-box}
  body{margin:0;font-family:system-ui,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--txt);height:100vh;display:flex;flex-direction:column}
  header{padding:12px 18px;border-bottom:1px solid var(--border);display:flex;align-items:center;gap:14px;background:var(--panel)}
  header h1{font-size:16px;margin:0;font-weight:600}
  header .base{color:var(--muted);font-size:12px;font-family:var(--mono)}
  .layout{flex:1;display:flex;min-height:0}
  .sidebar{width:340px;border-right:1px solid var(--border);display:flex;flex-direction:column;background:var(--panel)}
  .search{padding:10px;border-bottom:1px solid var(--border)}
  .search input{width:100%;padding:8px 10px;border-radius:8px;border:1px solid var(--border);background:var(--panel2);color:var(--txt);font-size:13px}
  .list{overflow:auto;flex:1}
  .grp{padding:6px 12px;font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);background:var(--bg);position:sticky;top:0}
  .item{padding:8px 12px 8px 12px;border-bottom:1px solid var(--border);cursor:pointer;display:flex;align-items:flex-start;gap:8px}
  .item:hover{background:var(--panel2)}
  .item.active{background:#223049;border-left:3px solid var(--accent);padding-left:9px}
  .item .body{min-width:0;flex:1}
  .item .nm{font-size:13px;font-weight:600}
  .item .sm{font-size:11px;color:var(--muted);margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .star{cursor:pointer;color:var(--border);font-size:15px;line-height:1.3;user-select:none}
  .star.on{color:var(--star)}
  .main{flex:1;display:flex;flex-direction:column;min-width:0;overflow:auto}
  .empty{margin:auto;color:var(--muted);text-align:center;padding:40px}
  .detail{padding:20px 24px}
  .detail h2{margin:0 0 2px;font-size:20px;display:flex;align-items:center;gap:10px}
  .detail .path{font-family:var(--mono);font-size:12px;color:var(--muted);margin-bottom:16px}
  .card{background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:14px 16px;margin-bottom:14px}
  .card h3{margin:0 0 8px;font-size:13px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}
  .desc{white-space:pre-wrap;line-height:1.5;font-size:14px}
  .tag{display:inline-block;font-size:11px;padding:2px 8px;border-radius:20px;margin-right:6px;border:1px solid var(--border)}
  .tag.input{color:var(--amber);border-color:var(--amber)}
  .tag.args{color:var(--accent);border-color:var(--accent)}
  .tag.main{color:var(--green);border-color:var(--green)}
  table{width:100%;border-collapse:collapse;font-size:13px}
  td,th{text-align:left;padding:5px 8px;border-bottom:1px solid var(--border);vertical-align:top}
  th{color:var(--muted);font-weight:600;font-size:11px;text-transform:uppercase}
  code{font-family:var(--mono);font-size:12px;background:var(--panel2);padding:1px 5px;border-radius:5px}
  .fn{font-family:var(--mono);font-size:13px}
  .runbar{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
  .runbar input[type=text]{flex:1;min-width:200px;padding:8px 10px;border-radius:8px;border:1px solid var(--border);background:var(--panel2);color:var(--txt);font-family:var(--mono);font-size:13px}
  button{padding:8px 16px;border-radius:8px;border:1px solid var(--border);background:var(--panel2);color:var(--txt);cursor:pointer;font-size:13px;font-weight:600}
  button:hover{border-color:var(--accent)}
  button.run{background:var(--green);border-color:var(--green);color:#06230d}
  button.stop{background:var(--red);border-color:var(--red);color:#2b0606}
  button.small{padding:4px 10px;font-size:12px;font-weight:500}
  button:disabled{opacity:.4;cursor:not-allowed}
  .presets{margin-top:10px;display:flex;flex-direction:column;gap:6px}
  .preset{display:flex;align-items:center;gap:8px;font-family:var(--mono);font-size:12.5px;background:var(--panel2);border:1px solid var(--border);border-radius:8px;padding:5px 8px}
  .preset code{background:transparent;padding:0;flex:1;cursor:pointer;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .preset code:hover{color:var(--accent)}
  .preset .del{color:var(--muted);cursor:pointer;font-size:14px}
  .preset .del:hover{color:var(--red)}
  .codewrap{display:flex;gap:12px;background:#1e1e1e;margin:-12px;padding:12px;border-radius:9px;min-height:100%}
  .gutter{margin:0;color:#555;text-align:right;user-select:none;white-space:pre;line-height:1.5;font-family:var(--mono);font-size:12.5px}
  .code{margin:0;white-space:pre;line-height:1.5;font-family:var(--mono);font-size:12.5px;color:#d4d4d4;overflow-x:auto;flex:1}
  .code .k{color:#569cd6}.code .s{color:#ce9178}.code .cm{color:#6a9955;font-style:italic}
  .code .n{color:#b5cea8}.code .b{color:#4ec9b0}.code .fn{color:#dcdcaa}
  .code .op{color:#d4d4d4}.code .id{color:#9cdcfe}
  .console{background:#0a0c10;border:1px solid var(--border);border-radius:10px;margin-top:12px;font-family:var(--mono);font-size:12.5px;line-height:1.45;padding:12px;height:300px;overflow:auto;white-space:pre-wrap;word-break:break-word}
  .console .err{color:var(--red)}
  .console .ok{color:var(--green)}
  .codebar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:10px}
  .editwrap{display:flex;height:60vh;border:1px solid var(--border);border-radius:9px;background:#1e1e1e;overflow:hidden}
  .egutter{margin:0;padding:12px 8px;color:#555;text-align:right;user-select:none;white-space:pre;overflow:hidden;font-family:var(--mono);font-size:12.5px;line-height:1.5}
  .ebox{position:relative;flex:1;overflow:hidden}
  .hl{position:absolute;inset:0;margin:0;padding:12px;white-space:pre;overflow:hidden;pointer-events:none;border:0;tab-size:4}
  .editor{position:absolute;inset:0;margin:0;padding:12px;background:transparent;color:transparent;caret-color:#fff;white-space:pre;overflow:auto;border:0;resize:none;outline:none;font-family:var(--mono);font-size:12.5px;line-height:1.5;tab-size:4}
  .manage{display:flex;gap:8px;margin-bottom:14px;flex-wrap:wrap}
  .tagbar{display:flex;gap:6px;flex-wrap:wrap;padding:8px 10px;border-bottom:1px solid var(--border)}
  .tagbar:empty{display:none}
  .tagchip{font-size:11px;padding:3px 9px;border-radius:20px;border:1px solid var(--border);color:var(--muted);cursor:pointer}
  .tagchip.on{background:#223049;border-color:var(--accent);color:var(--accent)}
  .chip{display:inline-block;font-size:12px;padding:3px 9px;border-radius:20px;border:1px solid var(--accent);color:var(--accent);margin:0 6px 6px 0}
  .chip .x{cursor:pointer;margin-left:6px}
  .taginput{padding:4px 8px;border-radius:8px;border:1px solid var(--border);background:var(--panel2);color:var(--txt);font-size:12px}
  .pill{display:inline-block;font-size:11px;padding:2px 8px;border-radius:20px;border:1px solid;margin:0 4px 4px 0}
  .pill.ok{color:var(--green);border-color:var(--green)}
  .pill.no{color:var(--red);border-color:var(--red)}
  .grepinput{width:100%;padding:10px 12px;border-radius:8px;border:1px solid var(--border);background:var(--panel2);color:var(--txt);font-size:14px;margin-bottom:14px}
  .grephit{background:var(--panel);border:1px solid var(--border);border-radius:9px;margin-bottom:10px;overflow:hidden}
  .grephit .gh{padding:8px 12px;cursor:pointer;font-weight:600;font-size:13px;display:flex;justify-content:space-between;gap:10px}
  .grephit .gh:hover{background:var(--panel2)}
  .grephit .gl{padding:3px 12px;font-family:var(--mono);font-size:12px;color:var(--muted);border-top:1px solid var(--border);white-space:pre-wrap;word-break:break-word}
  .logbar{display:flex;gap:8px;margin-top:8px}
  .etoolbar{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:8px}
  .etool{padding:5px 8px;border-radius:7px;border:1px solid var(--border);background:var(--panel2);color:var(--txt);font-size:12px;font-family:var(--mono)}
  .procrow{display:flex;align-items:center;gap:10px;padding:8px 10px;border-bottom:1px solid var(--border);font-size:13px}
  .procrow .pm{color:var(--muted);font-family:var(--mono);font-size:12px}
  .status{font-size:12px;color:var(--muted);margin-left:auto}
  .dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px}
  .dot.run{background:var(--green);animation:pulse 1s infinite}
  .dot.idle{background:var(--muted)}
  @keyframes pulse{50%{opacity:.3}}
  .dash{padding:20px 24px}
  .dash h2{margin:0 0 16px;font-size:20px}
  .tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:12px;margin-bottom:22px}
  .tile{background:var(--panel);border:1px solid var(--border);border-radius:10px;padding:14px 16px}
  .tile .v{font-size:26px;font-weight:700}
  .tile .l{font-size:12px;color:var(--muted);margin-top:2px}
  .tile.accent .v{color:var(--accent)}.tile.amber .v{color:var(--amber)}
  .tile.green .v{color:var(--green)}.tile.red .v{color:var(--red)}
  .dgrid{display:grid;grid-template-columns:1fr 1fr;gap:14px}
  @media(max-width:900px){.dgrid{grid-template-columns:1fr}}
  .bars{display:flex;flex-direction:column;gap:7px}
  .bar{display:flex;align-items:center;gap:8px;font-size:12.5px}
  .bar .bl{width:150px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:var(--muted)}
  .bar .bt{flex:1;background:var(--panel2);border-radius:6px;overflow:hidden}
  .bar .bf{height:16px;background:var(--accent);border-radius:6px;min-width:2px}
  .bar .bn{width:28px;text-align:right}
  .linklist{display:flex;flex-direction:column}
  .linklist a{padding:7px 8px;border-bottom:1px solid var(--border);color:var(--txt);text-decoration:none;font-size:13px;cursor:pointer;display:flex;justify-content:space-between;gap:10px}
  .linklist a:last-child{border-bottom:0}
  .linklist a:hover{background:var(--panel2)}
  .linklist a .meta{color:var(--muted);font-size:11px;font-family:var(--mono);white-space:nowrap}
  .desc-edit{width:100%;min-height:90px;padding:10px;border-radius:8px;border:1px solid var(--border);background:var(--panel2);color:var(--txt);font-family:inherit;font-size:14px;line-height:1.5;resize:vertical}
  .desc-actions{margin-top:8px;display:flex;gap:8px;flex-wrap:wrap}
  .stdin{display:flex;gap:8px;margin-top:8px}
  .stdin input{flex:1;padding:6px 10px;border-radius:8px;border:1px solid var(--border);background:var(--panel2);color:var(--txt);font-family:var(--mono)}
  a.srclink{color:var(--accent);font-size:12px;text-decoration:none}
</style>
</head>
<body>
<header>
  <h1>🐍 Python Verwaltung</h1>
  <button class="small" id="tabScripts" onclick="showScripts()">📋 Scripte</button>
  <button class="small" id="tabDash" onclick="showDashboard()">📊 Dashboard</button>
  <button class="small" onclick="revealBase()">📂 Ordner</button>
  <button class="small" onclick="reloadList()">🔄 Neu laden</button>
  <button class="small" onclick="newScriptDialog()">➕ Neu</button>
  <button class="small" onclick="showGrep()">🔎 Codesuche</button>
  <button class="small" onclick="showProcs()">⚙️ Prozesse <span id="procBadge"></span></button>
  <button class="small" onclick="showSettings()">🛠 Einstellungen</button>
  <button class="small" onclick="doRestart()">⟳ Neustart</button>
  <span class="base" id="baseLabel"></span>
  <span class="status" id="count"></span>
</header>
<div class="layout">
  <div class="sidebar">
    <div class="search"><input id="q" placeholder="Suchen (Name / Beschreibung)…" autocomplete="off"></div>
    <div class="tagbar" id="tagbar"></div>
    <div class="list" id="list"></div>
  </div>
  <div class="main" id="main"><div class="empty">Waehle links ein Script aus.</div></div>
</div>
<script>
let SCRIPTS = [], STORE = {favorites:[],recent:[],presets:{},descriptions:{},tags:{},history:[],func_desc:{}}, CURRENT = null, CURRENT_META = null, TAGFILTER = null, RUNID = null, ES = null, PROCITV=null, PROCVIEW=null;

let LANG="de";
const EN={
"🐍 Python Verwaltung":"🐍 Python Manager",
"📋 Scripte":"📋 Scripts","📂 Ordner":"📂 Folder","🔄 Neu laden":"🔄 Reload",
"⚙️ Prozesse":"⚙️ Processes","🛠 Einstellungen":"🛠 Settings","⟳ Neustart":"⟳ Restart",
"➕ Neu":"➕ New","🔎 Codesuche":"🔎 Code search","Scripte":"scripts",
"Suchen (Name / Beschreibung)…":"Search (name / description)…",
"Waehle links ein Script aus.":"Select a script on the left.",
"⭐ Favoriten":"⭐ Favorites","🕘 Zuletzt genutzt":"🕘 Recently used",
"📁 (Hauptordner)":"📁 (Main folder)","(Hauptordner)":"(Main folder)","keine Beschreibung":"no description",
"direkt startbar":"directly runnable","CLI-Argumente":"CLI arguments","interaktiv (Eingaben)":"interactive (input)",
"Pflicht":"required","eigene Beschreibung":"custom description","eigen":"custom",
"✏️ Umbenennen":"✏️ Rename","⧉ Duplizieren":"⧉ Duplicate","🗑 Löschen":"🗑 Delete",
"Wofür ist das Script?":"What is this script for?","📦 Benötigte Pakete":"📦 Required packages",
"lädt…":"loading…","Nutzung – Kommandozeilen-Argumente":"Usage – command-line arguments",
"Funktionen":"Functions","Klassen":"Classes","Starten":"Run",
"Option":"Option","Hilfe":"Help","Standard":"Default","Funktion":"Function",
"Beschreibung":"Description","Klasse":"Class","Methoden":"Methods",
"Keine Beschreibung vorhanden.":"No description yet.","Keine Beschreibung im Code gefunden.":"No description found in the code.",
"✏️ Bearbeiten":"✏️ Edit","↺ Code-Beschreibung":"↺ Code description","💾 Speichern":"💾 Save","Abbrechen":"Cancel",
"Argumente (optional), z.B. --help":"Arguments (optional), e.g. --help","💾 Vorlage":"💾 Preset",
"▶ Starten":"▶ Run","■ Stoppen":"■ Stop","bereit":"ready","läuft…":"running…",
"Eingabe an das laufende Script…":"Input to the running script…","Senden":"Send",
"👁 Quellcode":"👁 Source","✏️ Code bearbeiten":"✏️ Edit code","📂 Ordner öffnen":"📂 Open folder",
"📋 Log kopieren":"📋 Copy log","💾 Log speichern":"💾 Save log","(ohne Argumente)":"(no arguments)",
"Suchen":"Search","Ersetzen":"Replace","Alle ersetzen":"Replace all","✅ Prüfen":"✅ Check",
"✓ kein Syntaxfehler":"✓ no syntax error","nicht gefunden":"not found","ersetzt":"replaced",
"📊 Dashboard":"📊 Dashboard","mit CLI-Argumenten":"with CLI arguments","Ordner":"folders",
"ohne Beschreibung":"without description","Scripte pro Ordner":"Scripts per folder",
"Zuletzt geändert":"Recently changed","Ohne Beschreibung – zum Dokumentieren":"Without description – to document",
"🕘 Lauf-Historie (Exit-Code · Dauer)":"🕘 Run history (exit code · duration)","noch keine":"none yet",
"Alle Scripte haben eine Beschreibung 🎉":"All scripts have a description 🎉",
"Nur Standardbibliothek – nichts zu installieren.":"Standard library only – nothing to install.",
"Alle Pakete vorhanden ✓":"All packages present ✓",
"Text in allen Scripten suchen (min. 2 Zeichen)…":"Search text across all scripts (min. 2 characters)…",
"Tippe einen Suchbegriff ein.":"Type a search term.","min. 2 Zeichen":"min. 2 characters",
"keine Treffer":"no hits","Treffer":"hits","⚙️ Laufende Prozesse":"⚙️ Running processes",
"Kein Script läuft gerade.":"No script is running.","■ Stop":"■ Stop",
"gespeichert ✓":"saved ✓","Log kopiert":"Log copied","nicht gespeichert (Syntaxfehler)":"not saved (syntax error)",
"gespeichert":"saved","Scripte-Ordner":"Scripts folder","Standard: ":"Default: ",
"Pfadänderung wirkt sofort (Liste wird neu geladen).":"Path change takes effect immediately (list reloads).",
"Zusätzlich ausgeschlossene Ordner (kommagetrennt)":"Additionally excluded folders (comma-separated)",
"z.B. archiv, test":"e.g. archive, test","Erweitert (Neustart nötig)":"Advanced (restart required)",
"aktueller Pfad existiert nicht!":"current path does not exist!","Script gelöscht.":"Script deleted.","Sprache":"Language",
"⟳ Neustart läuft… die Seite verbindet sich automatisch neu.":"⟳ Restarting… the page will reconnect automatically.",
"Neustart – bitte Seite manuell neu laden (F5).":"Restart – please reload the page manually (F5).",
"— fertig —":"— done —","— gestoppt —":"— stopped —","— pip fertig —":"— pip done —",
"Fehler: ":"Error: ","pip-Paket: ":"pip package: ","📦 Fehlende installieren (":"📦 Install missing (",
"Favorit":"Favorite","Übernehmen":"Apply","Vorlage löschen":"Delete preset","Beschreibung bearbeiten":"Edit description",
"✗ Zeile ":"✗ Line ","Syntaxfehler in Zeile ":"Syntax error on line ","Trotzdem speichern?":"Save anyway?",
"Script wirklich löschen?":"Delete this script?","Eine Sicherung wird in _backups angelegt.":"A backup will be created in _backups.",
"App neu starten? Die Seite lädt danach automatisch neu.":"Restart the app? The page will reload automatically.",
"Name des neuen Scripts (z.B. mein_script.py):":"Name of the new script (e.g. my_script.py):",
"Unterordner (leer = Hauptordner):":"Subfolder (empty = main folder):","Neuer Dateiname:":"New file name:",
"Port oder Python geändert. Jetzt neu starten?":"Port or Python changed. Restart now?",
" – Port/Python erst nach Neustart aktiv":" – port/Python active after restart"
};
function t(s){ return (LANG==="en" && EN[s]!==undefined) ? EN[s] : s; }
const I18N_SKIP={console:1,code:1,hl:1,egutter:1,gl:1,fn:1};
function i18nSkip(el){ while(el){ if(el.tagName==="TEXTAREA") return true; if(el.classList){ for(const c in I18N_SKIP){ if(el.classList.contains(c)) return true; } } el=el.parentElement; } return false; }
function i18nNode(node){
  if(node.nodeType===3){ const v=node.nodeValue; if(!v) return; const k=v.trim();
    if(k && EN[k]!==undefined && !i18nSkip(node.parentElement)) node.nodeValue=v.replace(k,EN[k]); return; }
  if(node.nodeType===1){ if(i18nSkip(node)) return;
    ["placeholder","title"].forEach(a=>{ if(node.hasAttribute(a)){ const av=node.getAttribute(a),k=av.trim(); if(EN[k]!==undefined) node.setAttribute(a,av.replace(k,EN[k])); } });
    node.childNodes.forEach(i18nNode); }
}
function applyLang(){ if(LANG!=="en") return; i18nNode(document.body);
  new MutationObserver(ms=>ms.forEach(m=>m.addedNodes.forEach(i18nNode))).observe(document.body,{childList:true,subtree:true}); }
async function init(){ try{ const s=await (await fetch("/api/settings")).json(); LANG=(s.lang==="en")?"en":"de"; }catch(e){} await load(); applyLang(); }


function esc(s){ return (s||"").replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])); }
function byRel(rel){ return SCRIPTS.find(s=>s.rel===rel); }

async function load(){
  const d = await (await fetch("/api/scripts")).json();
  SCRIPTS = d.scripts; STORE = d.store;
  document.getElementById("baseLabel").textContent = d.base + "   •   " + d.python;
  document.getElementById("count").textContent = SCRIPTS.length + " " + t("Scripte");
  render(); startProcPoll();
}

function itemEl(s){
  const el = document.createElement("div");
  el.className = "item" + (CURRENT===s.rel?" active":"");
  const fav = STORE.favorites.includes(s.rel);
  const star = document.createElement("span");
  star.className = "star"+(fav?" on":""); star.textContent = fav?"★":"☆"; star.title="Favorit";
  star.onclick = (e)=>{ e.stopPropagation(); toggleFav(s.rel); };
  const body = document.createElement("div"); body.className="body";
  const ov=(STORE.descriptions||{})[s.rel];
  const sum=(ov!=null?ov.split("\n")[0]:(s.summary||""));
  body.innerHTML = '<div class="nm">'+esc(s.name)+'</div><div class="sm">'+esc(sum||"keine Beschreibung")+'</div>';
  el.appendChild(star); el.appendChild(body);
  el.onclick = ()=>open(s.rel);
  return el;
}

function section(title, rels, list){
  const have = rels.map(byRel).filter(Boolean);
  if(!have.length) return;
  const g = document.createElement("div"); g.className="grp"; g.textContent=title; list.appendChild(g);
  have.forEach(s=>list.appendChild(itemEl(s)));
}

function render(){
  const q = document.getElementById("q").value.toLowerCase();
  const list = document.getElementById("list"); list.innerHTML = "";
  renderTagbar();
  if(!q && !TAGFILTER){
    section("⭐ Favoriten", STORE.favorites, list);
    section("🕘 Zuletzt genutzt", STORE.recent, list);
  }
  let cur = null;
  SCRIPTS.filter(s => (!TAGFILTER || ((STORE.tags||{})[s.rel]||[]).includes(TAGFILTER)) && (!q || s.name.toLowerCase().includes(q) || (s.summary||"").toLowerCase().includes(q) || ((STORE.descriptions||{})[s.rel]||"").toLowerCase().includes(q) || s.folder.toLowerCase().includes(q)))
    .forEach(s => {
      if(s.folder !== cur){ cur = s.folder;
        const g = document.createElement("div"); g.className="grp";
        g.textContent = s.folder === "." ? "📁 (Hauptordner)" : "📁 " + s.folder; list.appendChild(g);
      }
      list.appendChild(itemEl(s));
    });
}

async function toggleFav(rel){
  STORE = await (await fetch("/api/fav",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({path:rel})})).json();
  render(); if(CURRENT===rel) open(rel);
}

async function open(rel){
  CURRENT = rel; render();
  const m = await (await fetch("/api/meta?path="+encodeURIComponent(rel))).json();
  CURRENT_META = m;
  const main = document.getElementById("main");
  const fav = STORE.favorites.includes(rel);
  let tags = "";
  if(m.has_main) tags += '<span class="tag main">direkt startbar</span>';
  if(m.argparse && m.argparse.length) tags += '<span class="tag args">CLI-Argumente</span>';
  if(m.uses_input) tags += '<span class="tag input">interaktiv (Eingaben)</span>';

  let argRows=""; (m.argparse||[]).forEach(a=>{
    argRows += '<tr><td><code>'+esc(a.names.join(", "))+'</code>'+(a.required?' <span class="tag input">Pflicht</span>':'')+'</td><td>'+esc(a.help||"")+'</td><td>'+(a.default!=null?'<code>'+esc(String(a.default))+'</code>':'')+'</td></tr>';
  });
  let fnRows=""; (m.functions||[]).forEach((f,i)=>{ fnRows += '<tr><td class="fn">'+esc(f.name)+esc(f.signature)+'</td><td id="fd_'+i+'"></td></tr>'; });
  let clsRows=""; (m.classes||[]).forEach(c=>{ clsRows += '<tr><td class="fn">'+esc(c.name)+'</td><td>'+esc((c.methods||[]).join(", "))+'</td></tr>'; });

  main.innerHTML =
    '<div class="detail">'+
      '<h2><span class="star'+(fav?" on":"")+'" title="Favorit" onclick="toggleFav(CURRENT)">'+(fav?"★":"☆")+'</span>'+esc(m.name)+'</h2>'+
      '<div class="path">'+esc(m.rel)+'</div>'+
      '<div class="manage"><button class="small" onclick="renameScript()">✏️ Umbenennen</button><button class="small" onclick="duplicateScript()">⧉ Duplizieren</button><button class="small" onclick="deleteScript()">🗑 Löschen</button></div>'+
      '<div style="margin-bottom:14px">'+tags+'</div>'+
      (m.error?'<div class="card" style="border-color:var(--red)"><div class="desc err">'+esc(m.error)+'</div></div>':'')+
      descCard(m)+
      '<div class="card"><h3>🏷️ Tags</h3><div id="tagbox"></div></div>'+
      '<div class="card"><h3>📦 Benötigte Pakete</h3><div id="imports">lädt…</div></div>'+
      (argRows?'<div class="card"><h3>Nutzung – Kommandozeilen-Argumente</h3><table><tr><th>Option</th><th>Hilfe</th><th>Standard</th></tr>'+argRows+'</table></div>':'')+
      (fnRows?'<div class="card"><h3>Funktionen</h3><table><tr><th>Funktion</th><th>Beschreibung</th></tr>'+fnRows+'</table></div>':'')+
      (clsRows?'<div class="card"><h3>Klassen</h3><table><tr><th>Klasse</th><th>Methoden</th></tr>'+clsRows+'</table></div>':'')+
      '<div class="card"><h3>Starten</h3>'+
        '<div class="runbar">'+
          '<input type="text" id="args" placeholder="Argumente (optional), z.B. --help">'+
          '<button class="small" onclick="savePreset()" title="Aktuelle Argumente als Vorlage speichern">💾 Vorlage</button>'+
          '<button class="run" id="btnRun" onclick="run()">▶ Starten</button>'+
          '<button class="stop" id="btnStop" onclick="stop()" disabled>■ Stoppen</button>'+
          '<span class="status"><span class="dot idle" id="dot"></span><span id="st">bereit</span></span>'+
        '</div>'+
        '<div class="presets" id="presets"></div>'+
        '<div class="console" id="con"></div>'+
        '<div class="logbar"><button class="small" onclick="copyLog()">📋 Log kopieren</button><button class="small" onclick="saveLog()">💾 Log speichern</button></div>'+
        (m.uses_input?'<div class="stdin"><input type="text" id="sin" placeholder="Eingabe an das laufende Script…" onkeydown="if(event.key===\'Enter\')sendin()"><button onclick="sendin()">Senden</button></div>':'')+
        '<div class="codebar"><button class="small" onclick="codeView()">👁 Quellcode</button><button class="small" onclick="codeEdit()">✏️ Code bearbeiten</button><button class="small run" id="btnSave" style="display:none" onclick="codeSave()">💾 Speichern</button><button class="small" id="btnCancel" style="display:none" onclick="codeView()">Abbrechen</button><button class="small" onclick="revealScript()">📂 Ordner öffnen</button><span class="status" id="codemsg"></span></div>'+
      '</div>'+
    '</div>';
  renderPresets(); renderTags(); loadImports(); fillFuncCells();
}

function renderPresets(){
  const box = document.getElementById("presets"); if(!box) return;
  const list = (STORE.presets||{})[CURRENT] || [];
  box.innerHTML = "";
  list.forEach(v=>{
    const row = document.createElement("div"); row.className="preset";
    const code = document.createElement("code"); code.textContent = v || "(ohne Argumente)"; code.title="Übernehmen";
    code.onclick = ()=>{ document.getElementById("args").value = v; };
    const del = document.createElement("span"); del.className="del"; del.textContent="✕"; del.title="Vorlage löschen";
    del.onclick = ()=>delPreset(v);
    row.appendChild(code); row.appendChild(del); box.appendChild(row);
  });
}

async function savePreset(){
  const v = document.getElementById("args").value;
  STORE = await (await fetch("/api/preset",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({path:CURRENT,value:v,action:"add"})})).json();
  renderPresets();
}
async function delPreset(v){
  STORE = await (await fetch("/api/preset",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({path:CURRENT,value:v,action:"del"})})).json();
  renderPresets();
}

function log(line, cls){
  const con = document.getElementById("con"); if(!con) return;
  const d = document.createElement("div"); if(cls) d.className=cls; d.textContent=line;
  con.appendChild(d); con.scrollTop = con.scrollHeight;
}

async function run(){
  if(RUNID) return;
  const con0=document.getElementById("con"); con0.style.height=""; setEdit(false);
  con0.innerHTML = "";
  const args = document.getElementById("args").value;
  const d = await (await fetch("/api/run",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({path:CURRENT,args})})).json();
  if(d.error){ log(d.error,"err"); return; }
  RUNID = d.id; setRunning(true);
  ES = new EventSource("/api/stream?id="+RUNID);
  ES.onmessage = e => log(JSON.parse(e.data));
  ES.addEventListener("done", ()=>{ log(t("— fertig —"),"ok"); cleanup(); refreshStore(); });
  ES.onerror = ()=>cleanup();
}
async function stop(){
  if(!RUNID) return;
  await fetch("/api/stop",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:RUNID})});
  log(t("— gestoppt —"),"err");
}
async function sendin(){
  const inp = document.getElementById("sin"); if(!RUNID||!inp.value) return;
  await fetch("/api/stdin",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id:RUNID,data:inp.value})});
  log("> "+inp.value); inp.value="";
}
function setRunning(on){
  const b=document.getElementById("btnRun"), s=document.getElementById("btnStop"),
        dot=document.getElementById("dot"), st=document.getElementById("st");
  if(b)b.disabled=on; if(s)s.disabled=!on;
  if(dot)dot.className="dot "+(on?"run":"idle"); if(st)st.textContent=on?t("läuft…"):t("bereit");
}
function cleanup(){ if(ES){ES.close();ES=null;} RUNID=null; setRunning(false); }
async function refreshStore(){
  const d = await (await fetch("/api/scripts")).json(); STORE = d.store; render();
}
async function codeView(){
  setEdit(false);
  const con=document.getElementById("con"); con.style.height="";
  const d = await (await fetch("/api/highlight?path="+encodeURIComponent(CURRENT))).json();
  if(d.error){ con.innerHTML=""; log(d.error,"err"); return; }
  let g=""; for(let i=1;i<=d.lines;i++) g+=i+"\n";
  con.innerHTML = '<div class="codewrap"><pre class="gutter">'+g+'</pre><pre class="code">'+d.html+'</pre></div>';
}
async function codeEdit(){
  const con=document.getElementById("con");
  const d = await (await fetch("/api/source?path="+encodeURIComponent(CURRENT))).json();
  if(d.error){ log(d.error,"err"); return; }
  con.style.height="auto";
  con.innerHTML='<div class="etoolbar"><input id="findi" class="etool" placeholder="Suchen"><input id="repli" class="etool" placeholder="Ersetzen"><button class="small" onclick="edFind()">Suchen</button><button class="small" onclick="edReplaceAll()">Alle ersetzen</button><button class="small" onclick="edCheck()">✅ Prüfen</button><span class="status" id="echeck"></span></div><div class="editwrap"><pre class="egutter" id="egutter"></pre><div class="ebox"><pre class="code hl" id="hl"></pre><textarea class="editor" id="editor" spellcheck="false"></textarea></div></div>';
  const ta=document.getElementById("editor"), hl=document.getElementById("hl"), gut=document.getElementById("egutter");
  ta.value=d.source;
  let timer=null;
  function sync(){ hl.scrollTop=ta.scrollTop; hl.scrollLeft=ta.scrollLeft; gut.scrollTop=ta.scrollTop; }
  function gutter(){ const n=ta.value.split("\n").length; let g=""; for(let i=1;i<=n;i++) g+=i+"\n"; gut.textContent=g; }
  async function color(){
    const r=await (await fetch("/api/highlight_text",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({content:ta.value})})).json();
    if(r.html!=null){ hl.innerHTML=r.html+"\n"; sync(); }
  }
  function upd(){ hl.textContent=ta.value+"\n"; gutter(); sync(); clearTimeout(timer); timer=setTimeout(color,140); }
  ta.addEventListener("input",upd);
  ta.addEventListener("scroll",sync);
  ta.addEventListener("keydown",function(e){
    if(e.key==="Tab"){ e.preventDefault();
      const s=this.selectionStart,en=this.selectionEnd;
      this.value=this.value.slice(0,s)+"    "+this.value.slice(en);
      this.selectionStart=this.selectionEnd=s+4; upd(); }
  });
  upd(); color(); setEdit(true); msg(""); ta.focus();
}
async function codeSave(force){
  const ta=document.getElementById("editor"); if(!ta) return;
  const r = await (await fetch("/api/save",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({path:CURRENT,content:ta.value,force:!!force})})).json();
  if(r.error){ msg(t("Fehler: ")+r.error); return; }
  if(r.ok===false && r.syntax_error){
    if(confirm(t("Syntaxfehler in Zeile ")+r.syntax_error.line+": "+r.syntax_error.msg+"\n\n"+t("Trotzdem speichern?"))) return codeSave(true);
    msg(t("nicht gespeichert (Syntaxfehler)")); return;
  }
  const keep=CURRENT; await refreshStore(); await open(keep); await codeView(); msg(t("gespeichert ✓"));
}
function setEdit(on){
  const sv=document.getElementById("btnSave"), cn=document.getElementById("btnCancel");
  if(sv)sv.style.display=on?"":"none"; if(cn)cn.style.display=on?"":"none";
}
function msg(t){ const m=document.getElementById("codemsg"); if(m)m.textContent=t; }
async function revealScript(){
  if(!CURRENT) return;
  await fetch("/api/reveal",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({path:CURRENT})});
}
async function revealBase(){
  await fetch("/api/reveal",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({path:""})});
}

function descCard(m){
  const ov=(STORE.descriptions||{})[m.rel];
  const shown = ov!=null ? ov : m.description;
  const body = shown ? esc(shown) : '<span style="color:var(--muted)">Keine Beschreibung vorhanden.</span>';
  const badge = ov!=null ? ' <span class="tag args">eigene Beschreibung</span>' : '';
  return '<div class="card"><h3>Wofür ist das Script?'+badge+'</h3><div id="descView"><div class="desc">'+body+
    '</div><div class="desc-actions"><button class="small" onclick="editDesc()">✏️ Bearbeiten</button>'+
    (ov!=null?'<button class="small" onclick="resetDesc()">↺ Code-Beschreibung</button>':'')+'</div></div></div>';
}
function editDesc(){
  const ov=(STORE.descriptions||{})[CURRENT];
  const shown = ov!=null ? ov : ((CURRENT_META&&CURRENT_META.description)||"");
  const v=document.getElementById("descView");
  v.innerHTML='<textarea class="desc-edit" id="descTa"></textarea><div class="desc-actions"><button class="small run" onclick="saveDesc()">💾 Speichern</button><button class="small" onclick="open(CURRENT)">Abbrechen</button></div>';
  document.getElementById("descTa").value=shown;
  document.getElementById("descTa").focus();
}
async function saveDesc(){
  const val=document.getElementById("descTa").value;
  STORE=await (await fetch("/api/desc",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({path:CURRENT,value:val})})).json();
  open(CURRENT);
}
async function resetDesc(){
  STORE=await (await fetch("/api/desc",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({path:CURRENT,value:""})})).json();
  open(CURRENT);
}

function showScripts(){
  if(CURRENT) open(CURRENT);
  else document.getElementById("main").innerHTML='<div class="empty">Waehle links ein Script aus.</div>';
}
async function showDashboard(){
  const d = await (await fetch("/api/dashboard")).json();
  try{ d.history = (await (await fetch("/api/history")).json()).history||[]; }catch(e){ d.history=[]; }
  renderDashboard(d);
}
function dlink(s){
  const dt = s.mtime ? new Date(s.mtime*1000).toLocaleDateString("de-DE") : "";
  return '<a onclick="open(\''+s.rel.replace(/\x27/g,"\\\\\x27")+'\')"><span>'+esc(s.name)+
    ' <span class="meta">'+esc(s.folder==="."?"":s.folder)+'</span></span><span class="meta">'+dt+'</span></a>';
}
function renderDashboard(d){
  const max = Math.max(1, ...d.by_folder.map(x=>x[1]));
  let bars=""; d.by_folder.forEach(([f,c])=>{
    bars+='<div class="bar"><span class="bl">'+esc(f==="."?"(Hauptordner)":f)+'</span><span class="bt"><span class="bf" style="width:'+(c/max*100)+'%"></span></span><span class="bn">'+c+'</span></div>';
  });
  const recent = d.recent_modified.map(dlink).join("") || '<span style="color:var(--muted);padding:8px">–</span>';
  const undoc = d.undocumented_list.map(dlink).join("") || '<span style="color:var(--green);padding:8px">Alle Scripte haben eine Beschreibung 🎉</span>';
  const favs = (d.favorites.map(r=>SCRIPTS.find(s=>s.rel===r)).filter(Boolean).map(dlink).join("")) || '<span style="color:var(--muted);padding:8px">noch keine</span>';
  const runs = (d.recent.map(r=>SCRIPTS.find(s=>s.rel===r)).filter(Boolean).map(dlink).join("")) || '<span style="color:var(--muted);padding:8px">noch keine</span>';
  const hist = (d.history||[]).map(h=>{ const col=h.exit===0?"var(--green)":"var(--red)";
    return '<a onclick="'+(h.kind==="script"?("open('"+(h.rel||"").replace(/'/g,"")+"')"):"")+'"><span>'+esc(h.rel||"")+' <span class="meta">'+esc(h.args||"")+'</span></span><span class="meta">'+esc(h.when||"")+' · '+h.dur+'s · <span style="color:'+col+'">Exit '+h.exit+'</span></span></a>';
  }).join("") || '<span style="color:var(--muted);padding:8px">noch keine</span>';
  function tile(v,l,cls){return '<div class="tile '+(cls||"")+'"><div class="v">'+v+'</div><div class="l">'+l+'</div></div>';}
  document.getElementById("main").innerHTML =
    '<div class="dash"><h2>📊 Dashboard</h2>'+
    '<div class="tiles">'+
      tile(d.total,"Scripte","accent")+tile(d.folders,"Ordner")+
      tile(d.with_args,"mit CLI-Argumenten","accent")+tile(d.direct,"direkt startbar","green")+
      tile(d.interactive,"interaktiv","amber")+tile(d.undocumented,"ohne Beschreibung",d.undocumented?"red":"green")+
    '</div>'+
    '<div class="dgrid">'+
      '<div class="card"><h3>Scripte pro Ordner</h3><div class="bars">'+bars+'</div></div>'+
      '<div class="card"><h3>Zuletzt geändert</h3><div class="linklist">'+recent+'</div></div>'+
      '<div class="card"><h3>Ohne Beschreibung – zum Dokumentieren</h3><div class="linklist">'+undoc+'</div></div>'+
      '<div class="card"><h3>⭐ Favoriten</h3><div class="linklist">'+favs+'</div>'+
        '<h3 style="margin-top:14px">🕘 Zuletzt genutzt</h3><div class="linklist">'+runs+'</div></div>'+
      '<div class="card" style="grid-column:1/-1"><h3>🕘 Lauf-Historie (Exit-Code · Dauer)</h3><div class="linklist">'+hist+'</div></div>'+
    '</div></div>';
}

async function reloadList(){ await load(); }
async function doRestart(){
  if(!confirm(t("App neu starten? Die Seite lädt danach automatisch neu."))) return;
  document.getElementById("main").innerHTML='<div class="empty">⟳ Neustart läuft… die Seite verbindet sich automatisch neu.</div>';
  try{ await fetch("/api/restart",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"}); }catch(e){}
  let tries=0;
  const iv=setInterval(async()=>{
    tries++;
    try{ const r=await fetch("/api/scripts",{cache:"no-store"}); if(r&&r.ok){ clearInterval(iv); location.reload(); return; } }catch(e){}
    if(tries>30){ clearInterval(iv); document.getElementById("main").innerHTML='<div class="empty">Neustart – bitte Seite manuell neu laden (F5).</div>'; }
  },700);
}
function startProcPoll(){ if(PROCITV) return; PROCITV=setInterval(updateProcBadge,3000); updateProcBadge(); }
async function updateProcBadge(){
  try{ const d=await (await fetch("/api/running",{cache:"no-store"})).json();
    const b=document.getElementById("procBadge"); if(b) b.textContent=d.running.length?("("+d.running.length+")"):"";
  }catch(e){}
}
function renderTagbar(){
  const bar=document.getElementById("tagbar"); if(!bar) return;
  const all={}; Object.values(STORE.tags||{}).forEach(arr=>arr.forEach(t=>all[t]=(all[t]||0)+1));
  bar.innerHTML=Object.keys(all).sort().map(t=>'<span class="tagchip'+(TAGFILTER===t?' on':'')+'" onclick="toggleTagFilter(\''+t.replace(/\x27/g,"")+'\')">🏷️ '+esc(t)+' '+all[t]+'</span>').join("");
}
function toggleTagFilter(t){ TAGFILTER=(TAGFILTER===t?null:t); render(); }
function renderTags(){
  const box=document.getElementById("tagbox"); if(!box) return;
  const tags=(STORE.tags||{})[CURRENT]||[];
  box.innerHTML=tags.map(t=>'<span class="chip">'+esc(t)+'<span class="x" onclick="removeTag(\''+t.replace(/\x27/g,"")+'\')">✕</span></span>').join("")+'<input class="taginput" id="taginput" placeholder="Tag + Enter" onkeydown="if(event.key===\x27Enter\x27)addTag()">';
}
async function postTags(tags){ return (await fetch("/api/tags",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({path:CURRENT,tags})})).json(); }
async function addTag(){ const i=document.getElementById("taginput"); const v=(i.value||"").trim(); if(!v)return; const cur=((STORE.tags||{})[CURRENT]||[]).slice(); cur.push(v); STORE=await postTags(cur); renderTags(); render(); }
async function removeTag(t){ const cur=((STORE.tags||{})[CURRENT]||[]).filter(x=>x!==t); STORE=await postTags(cur); renderTags(); render(); }

function showGrep(){
  document.getElementById("main").innerHTML='<div class="dash"><h2>🔎 Codesuche</h2><input id="grepq" class="grepinput" placeholder="Text in allen Scripten suchen (min. 2 Zeichen)…" autocomplete="off"><div id="grepres"><span style="color:var(--muted)">Tippe einen Suchbegriff ein.</span></div></div>';
  const gi=document.getElementById("grepq"); gi.focus();
  let t=null; gi.addEventListener("input",()=>{ clearTimeout(t); t=setTimeout(doGrep,250); });
}
async function doGrep(){
  const q=document.getElementById("grepq").value, box=document.getElementById("grepres");
  if(q.trim().length<2){ box.innerHTML='<span style="color:var(--muted)">min. 2 Zeichen</span>'; return; }
  const d=await (await fetch("/api/grep?q="+encodeURIComponent(q))).json();
  if(!d.results.length){ box.innerHTML='<span style="color:var(--muted)">keine Treffer</span>'; return; }
  box.innerHTML=d.results.map(f=>{
    const lines=f.hits.map(h=>'<div class="gl">'+h.line+':  '+esc(h.text)+'</div>').join("");
    return '<div class="grephit"><div class="gh" onclick="open(\''+f.rel.replace(/\x27/g,"")+'\')"><span>'+esc(f.name)+' &nbsp;<span style="color:var(--muted);font-weight:400">'+esc(f.folder==="."?"":f.folder)+'</span></span><span style="color:var(--muted);font-weight:400">'+f.hits.length+' '+t('Treffer')+'</span></div>'+lines+'</div>';
  }).join("");
}

async function showProcs(){
  await renderProcs();
  if(PROCVIEW) clearInterval(PROCVIEW);
  PROCVIEW=setInterval(()=>{ if(document.getElementById("procsview")) renderProcs(); else { clearInterval(PROCVIEW); PROCVIEW=null; } },2000);
}
async function renderProcs(){
  const d=await (await fetch("/api/running",{cache:"no-store"})).json();
  const rows=d.running.map(r=>'<div class="procrow"><span class="dot run"></span><span>'+esc(r.rel||"")+' <span class="pm">'+esc(r.args||"")+'</span></span><span class="pm" style="margin-left:auto">'+r.elapsed+'s</span><button class="small stop" onclick="stopProc(\''+r.id+'\')">■ Stop</button></div>').join("") || '<div class="empty" style="padding:30px">Kein Script läuft gerade.</div>';
  document.getElementById("main").innerHTML='<div class="dash" id="procsview"><h2>⚙️ Laufende Prozesse</h2>'+rows+'</div>';
}
async function stopProc(id){ await fetch("/api/stop",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id})}); renderProcs(); updateProcBadge(); }

async function newScriptDialog(){
  const name=prompt(t("Name des neuen Scripts (z.B. mein_script.py):")); if(!name) return;
  const folder=prompt(t("Unterordner (leer = Hauptordner):"),"")||"";
  const d=await (await fetch("/api/new",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({name,folder,template:"basic"})})).json();
  if(d.error){ alert(t("Fehler: ")+d.error); return; }
  await load(); open(d.rel);
}
async function renameScript(){
  const cur=CURRENT, name=prompt(t("Neuer Dateiname:"), cur.split("/").pop()); if(!name) return;
  const d=await (await fetch("/api/rename",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({path:cur,name})})).json();
  if(d.error){ alert(t("Fehler: ")+d.error); return; }
  await load(); open(d.rel);
}
async function duplicateScript(){
  const d=await (await fetch("/api/duplicate",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({path:CURRENT})})).json();
  if(d.error){ alert(t("Fehler: ")+d.error); return; }
  await load(); open(d.rel);
}
async function deleteScript(){
  if(!confirm(t("Script wirklich löschen?")+"\n"+CURRENT+"\n"+t("Eine Sicherung wird in _backups angelegt."))) return;
  const d=await (await fetch("/api/delete",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({path:CURRENT})})).json();
  if(d.error){ alert(t("Fehler: ")+d.error); return; }
  CURRENT=null; await load(); document.getElementById("main").innerHTML='<div class="empty">Script gelöscht.</div>';
}

async function loadImports(){
  const box=document.getElementById("imports"); if(!box) return;
  const d=await (await fetch("/api/imports?path="+encodeURIComponent(CURRENT))).json();
  if(d.error){ box.innerHTML='<span style="color:var(--muted)">'+esc(d.error)+'</span>'; return; }
  if(!d.modules.length){ box.innerHTML='<span style="color:var(--muted)">Nur Standardbibliothek – nichts zu installieren.</span>'; return; }
  const miss=d.modules.filter(m=>!m.installed);
  box.innerHTML=d.modules.map(m=>'<span class="pill '+(m.installed?"ok":"no")+'" title="'+t('pip-Paket: ')+esc(m.package)+'">'+esc(m.module)+(m.installed?" ✓":" ✗")+'</span>').join("")+
    (miss.length?'<div style="margin-top:10px"><button class="small run" onclick="installMissing(['+miss.map(m=>"\x27"+m.package+"\x27").join(",")+'])">'+t('📦 Fehlende installieren (')+miss.length+')</button></div>':'<div style="margin-top:6px;color:var(--green);font-size:12px">Alle Pakete vorhanden ✓</div>');
}
async function installMissing(pkgs){
  const d=await (await fetch("/api/pipinstall",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({modules:pkgs})})).json();
  if(d.error){ alert(d.error); return; }
  const con=document.getElementById("con"); if(con){ con.style.height=""; con.innerHTML=""; }
  RUNID=d.id; setRunning(true); if(ES)ES.close();
  ES=new EventSource("/api/stream?id="+RUNID);
  ES.onmessage=e=>log(JSON.parse(e.data));
  ES.addEventListener("done",()=>{ log(t("— pip fertig —"),"ok"); cleanup(); loadImports(); });
  ES.onerror=()=>cleanup();
}

function copyLog(){ const c=document.getElementById("con"); if(c&&navigator.clipboard){ navigator.clipboard.writeText(c.innerText); msg(t("Log kopiert")); } }
function saveLog(){ const c=document.getElementById("con"); if(!c)return; const b=new Blob([c.innerText],{type:"text/plain"}); const a=document.createElement("a"); a.href=URL.createObjectURL(b); a.download=((CURRENT||"log").split("/").pop())+".log.txt"; a.click(); }

function edFind(){
  const ta=document.getElementById("editor"), f=document.getElementById("findi").value; if(!ta||!f)return;
  const from=ta.selectionEnd||0; let i=ta.value.indexOf(f,from); if(i<0)i=ta.value.indexOf(f,0);
  if(i>=0){ ta.focus(); ta.setSelectionRange(i,i+f.length);
    const ln=ta.value.slice(0,i).split("\n").length, lh=ta.scrollHeight/(ta.value.split("\n").length||1);
    ta.scrollTop=Math.max(0,(ln-4))*lh; ta.dispatchEvent(new Event("scroll"));
    document.getElementById("echeck").style.color=""; document.getElementById("echeck").textContent="";
  } else { document.getElementById("echeck").textContent=t("nicht gefunden"); }
}
function edReplaceAll(){
  const ta=document.getElementById("editor"), f=document.getElementById("findi").value, r=document.getElementById("repli").value; if(!ta||!f)return;
  const n=ta.value.split(f).length-1; ta.value=ta.value.split(f).join(r); ta.dispatchEvent(new Event("input"));
  const e=document.getElementById("echeck"); e.style.color=""; e.textContent=n+" "+t("ersetzt");
}
async function edCheck(){
  const ta=document.getElementById("editor"); if(!ta)return;
  const d=await (await fetch("/api/check",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({content:ta.value})})).json();
  const e=document.getElementById("echeck");
  if(d.ok){ e.style.color="var(--green)"; e.textContent=t("✓ kein Syntaxfehler"); }
  else { e.style.color="var(--red)"; e.textContent=t("✗ Zeile ")+d.syntax_error.line+": "+d.syntax_error.msg; }
}

function fillFuncCells(){ const fns=(CURRENT_META&&CURRENT_META.functions)||[]; fns.forEach((f,i)=>funcCell(i)); }
function funcCell(i){
  const cell=document.getElementById("fd_"+i); if(!cell)return;
  const f=CURRENT_META.functions[i];
  const ov=((STORE.func_desc||{})[CURRENT]||{})[f.name];
  const txt=ov!=null?ov:(f.doc||"");
  cell.innerHTML=(txt?esc(txt):'<span style="color:var(--muted)">—</span>')+
    (ov!=null?' <span class="tag args" style="font-size:10px;padding:1px 6px">eigen</span>':'')+
    ' <span style="cursor:pointer;color:var(--muted)" title="Beschreibung bearbeiten" onclick="editFunc('+i+')">✏️</span>';
}
function editFunc(i){
  const cell=document.getElementById("fd_"+i), f=CURRENT_META.functions[i];
  const ov=((STORE.func_desc||{})[CURRENT]||{})[f.name];
  const cur=ov!=null?ov:(f.doc||"");
  cell.innerHTML='<input class="taginput" id="fi_'+i+'" style="width:65%"> <button class="small" onclick="saveFunc('+i+')">✓</button> <button class="small" onclick="funcCell('+i+')">✕</button>';
  const inp=document.getElementById("fi_"+i); inp.value=cur; inp.focus();
  inp.onkeydown=e=>{ if(e.key==="Enter")saveFunc(i); };
}
async function saveFunc(i){
  const f=CURRENT_META.functions[i], v=document.getElementById("fi_"+i).value;
  STORE=await (await fetch("/api/funcdesc",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({path:CURRENT,func:f.name,value:v})})).json();
  funcCell(i);
}

async function showSettings(){
  const s=await (await fetch("/api/settings")).json();
  document.getElementById("main").innerHTML=
   '<div class="dash"><h2>🛠 Einstellungen</h2>'+
   '<div class="card"><h3>Scripte-Ordner</h3><input class="grepinput" id="setBase" value="'+esc(s.base_dir)+'">'+
     '<div style="color:var(--muted);font-size:12px">'+t('Standard: ')+esc(s.default_base_dir)+(s.base_valid?'':' · <span style="color:var(--red)">aktueller Pfad existiert nicht!</span>')+'</div>'+
     '<div style="color:var(--muted);font-size:12px;margin-top:4px">Pfadänderung wirkt sofort (Liste wird neu geladen).</div></div>'+
   '<div class="card"><h3>Zusätzlich ausgeschlossene Ordner (kommagetrennt)</h3>'+
     '<input class="grepinput" id="setExcl" value="'+esc((s.exclude_extra||[]).join(", "))+'" placeholder="z.B. archiv, test"></div>'+
   '<div class="card"><h3>Sprache</h3><select id="setLang" class="grepinput"><option value="de">Deutsch</option><option value="en">English</option></select></div>'+
   '<div class="card"><h3>Erweitert (Neustart nötig)</h3><div style="display:flex;gap:12px;flex-wrap:wrap">'+
       '<label style="flex:1;min-width:140px;font-size:12px;color:var(--muted)">Port<br><input class="grepinput" id="setPort" value="'+s.port+'"></label>'+
       '<label style="flex:2;min-width:220px;font-size:12px;color:var(--muted)">Python-Interpreter<br><input class="grepinput" id="setPy" value="'+esc(s.python)+'"></label>'+
     '</div></div>'+
   '<div class="desc-actions"><button class="small run" onclick="saveSettings()">💾 Speichern</button><span class="status" id="setMsg"></span></div></div>';
  document.getElementById("setLang").value=s.lang||"de";
}
async function saveSettings(){
  const newLang=document.getElementById("setLang").value;
  const body={ base_dir:document.getElementById("setBase").value, port:document.getElementById("setPort").value,
               python:document.getElementById("setPy").value, lang:newLang,
               exclude_extra:document.getElementById("setExcl").value.split(",").map(x=>x.trim()).filter(Boolean) };
  const r=await (await fetch("/api/settings",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)})).json();
  const m=document.getElementById("setMsg");
  if(r.error){ m.style.color="var(--red)"; m.textContent=r.error; return; }
  if(newLang!==LANG){ location.reload(); return; }
  m.style.color="var(--green)"; m.textContent=t("gespeichert")+(r.restart_needed?t(" – Port/Python erst nach Neustart aktiv"):"");
  CURRENT=null; await load();
  if(r.restart_needed && confirm(t("Port oder Python geändert. Jetzt neu starten?"))) doRestart();
}

document.getElementById("q").addEventListener("input", render);
init();
</script>
</body>
</html>"""


def main():
    try:
        if os.path.exists(RESTART_FLAG):
            os.remove(RESTART_FLAG)
    except OSError:
        pass
    apply_settings()
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    SRV[0] = srv
    url = "http://%s:%d" % (HOST, PORT)
    print("=" * 60)
    print(" Python Verwaltung laeuft")
    print(" Ordner : %s" % BASE_DIR)
    print(" Python : %s" % PYTHON)
    print(" URL    : %s" % url)
    print(" (zum Beenden: Strg+C)")
    print("=" * 60)
    try:
        import webbrowser
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    except Exception:
        pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nBeendet.")


if __name__ == "__main__":
    main()
