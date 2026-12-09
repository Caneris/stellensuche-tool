#!/usr/bin/env bash
# Startet die Jobsuche-Oberfläche (lokaler Server auf 127.0.0.1:8765) und öffnet den Browser.
cd "$(dirname "$(readlink -f "$0")")" || exit 1
if [ ! -x .venv/bin/python ]; then
  python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt
fi
[ -f ergebnisse.html ] || .venv/bin/python jobsuche.py
exec .venv/bin/python app.py "$@"
