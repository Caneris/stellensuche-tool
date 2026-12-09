#!/usr/bin/env python3
"""Lokale Oberfläche für die Jobsuche mit „Neu suchen“-Knopf.

Start:  ./start.sh   (oder: .venv/bin/python app.py)
Der Server lauscht nur auf 127.0.0.1 und ist von aussen nicht erreichbar.

  GET  /             -> ergebnisse.html
  GET  /api/daten    -> Daten der letzten Suche (JSON)
  GET  /api/status   -> {"laeuft": bool, "meldung": str, "fehler": str, "dauer": int}
  POST /api/suche    -> startet jobsuche.py im Hintergrund (nur ein Lauf gleichzeitig)
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent
HTML = BASE / "ergebnisse.html"
UI_JSON = BASE / ".cache" / "oberflaeche.json"
LOG = BASE / "lauf.log"

state_lock = threading.Lock()
state = {"laeuft": False, "meldung": "", "fehler": "", "dauer": 0, "gestartet": 0.0}


def run_search():
    t0 = time.time()
    lines: list[str] = []
    try:
        with LOG.open("w", encoding="utf-8") as log:
            proc = subprocess.Popen([sys.executable, "-u", str(BASE / "jobsuche.py")], cwd=BASE,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
            for line in proc.stdout:
                log.write(line)
                log.flush()
                line = line.strip()
                if line:
                    lines.append(line)
                    with state_lock:
                        state["meldung"] = line.lstrip("→ ").strip()
            rc = proc.wait()
        with state_lock:
            state["fehler"] = "" if rc == 0 else f"jobsuche.py endete mit Code {rc}: {lines[-1] if lines else ''}"
    except Exception as e:  # noqa: BLE001
        with state_lock:
            state["fehler"] = str(e)
    finally:
        with state_lock:
            state["laeuft"] = False
            state["dauer"] = round(time.time() - t0)
            state["meldung"] = "fertig"


class Handler(BaseHTTPRequestHandler):
    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        if path in ("/", "/index.html", "/ergebnisse.html"):
            if HTML.exists():
                self._send(200, HTML.read_bytes(), "text/html; charset=utf-8")
            else:
                self._send(200, "<p>Noch keine Ergebnisse. Bitte einmal <code>python jobsuche.py</code> ausführen.</p>".encode(),
                           "text/html; charset=utf-8")
        elif path == "/api/daten":
            if UI_JSON.exists():
                self._send(200, UI_JSON.read_bytes(), "application/json; charset=utf-8")
            else:
                self._json(404, {"fehler": "noch keine Daten"})
        elif path == "/api/status":
            with state_lock:
                self._json(200, {k: v for k, v in state.items() if k != "gestartet"})
        else:
            self._json(404, {"fehler": "nicht gefunden"})

    def do_POST(self):  # noqa: N802
        if self.path.split("?")[0] != "/api/suche":
            return self._json(404, {"fehler": "nicht gefunden"})
        # Nur Anfragen von der eigenen Seite annehmen (Schutz vor fremden Webseiten im Browser)
        origin = self.headers.get("Origin")
        host = self.headers.get("Host", "")
        if origin and origin not in (f"http://{host}",):
            return self._json(403, {"fehler": "fremde Herkunft"})
        with state_lock:
            if state["laeuft"]:
                return self._json(409, {"fehler": "läuft bereits"})
            state.update(laeuft=True, meldung="Starte …", fehler="", dauer=0, gestartet=time.time())
        threading.Thread(target=run_search, daemon=True).start()
        self._json(202, {"ok": True})

    def log_message(self, fmt, *args):  # ruhige Konsole
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        # Läuft schon (z. B. zweiter Doppelklick): nur Browser öffnen
        print(f"Server läuft bereits auf http://127.0.0.1:{args.port}/")
        if not args.no_browser:
            webbrowser.open(f"http://127.0.0.1:{args.port}/")
        return
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Jobsuche-Oberfläche: {url}  (Beenden mit Strg+C)")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
