#!/usr/bin/env python3
"""Jobsuche Primarlehrperson in AG, SO, BS, BL – sortiert nach Distanz zu Basel.

Aufruf:  python jobsuche.py            (alle Quellen)
         python jobsuche.py --nocache  (Detailseiten neu laden)
Ausgabe: ergebnisse.html (filterbare Oberfläche), ergebnisse.csv (Pensum 30–50 %),
         ergebnisse_alle.csv (alle Primar-Stellen, jedes Pensum)
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import math
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / ".cache"
GEO_CACHE = CACHE_DIR / "geo.json"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
BASEL = (47.5596, 7.5886)          # Basel SBB / Zentrum
PENSUM_BAND = (30, 50)
WL_100 = 28                        # ca. 28 Wochenlektionen = 100 % (Primar)
DETAIL_TTL_H = 12

# --------------------------------------------------------------------------- HTTP

class Http:
    """Höflicher Client: max. 1 Request/Sekunde pro Host, Detail-Cache auf Disk."""

    def __init__(self, use_cache: bool = True):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept-Language": "de-CH,de;q=0.9"})
        self.last: dict[str, float] = {}
        self.use_cache = use_cache
        CACHE_DIR.mkdir(exist_ok=True)
        (CACHE_DIR / "pages").mkdir(exist_ok=True)

    def _wait(self, url: str):
        host = url.split("/")[2]
        dt = time.time() - self.last.get(host, 0)
        if dt < 1.0:
            time.sleep(1.0 - dt)
        self.last[host] = time.time()

    def get(self, url: str, cache: bool = False, **kw) -> str:
        key = CACHE_DIR / "pages" / (hashlib.sha1((url + json.dumps(kw.get("params", {}), sort_keys=True)).encode()).hexdigest() + ".html")
        if cache and self.use_cache and key.exists() and time.time() - key.stat().st_mtime < DETAIL_TTL_H * 3600:
            return key.read_text(encoding="utf-8")
        for attempt in range(3):
            self._wait(url)
            try:
                r = self.s.get(url, timeout=30, **kw)
                r.raise_for_status()
                r.encoding = r.encoding if r.encoding and r.encoding.lower() != "iso-8859-1" else "utf-8"
                if cache:
                    key.write_text(r.text, encoding="utf-8")
                return r.text
            except requests.RequestException as e:
                if attempt == 2:
                    raise
                print(f"   ! {e} – neuer Versuch", file=sys.stderr)
                time.sleep(3 * (attempt + 1))
        return ""


def soup(text: str) -> BeautifulSoup:
    return BeautifulSoup(text, "lxml")


def clean_text(node) -> str:
    for t in node(["script", "style", "svg", "noscript"]):
        t.decompose()
    return re.sub(r"\n{2,}", "\n", node.get_text("\n", strip=True))

# --------------------------------------------------------------------------- Geo

class Geo:
    API = "https://api3.geo.admin.ch/rest/services/api/SearchServer"

    def __init__(self, http: Http):
        self.http = http
        self.cache = json.loads(GEO_CACHE.read_text()) if GEO_CACHE.exists() else {}

    def save(self):
        GEO_CACHE.write_text(json.dumps(self.cache, ensure_ascii=False, indent=1))

    def _query(self, text: str, origins: str):
        key = f"{origins}:{text}"
        if key not in self.cache:
            try:
                data = json.loads(self.http.get(self.API, params={
                    "searchText": text, "type": "locations", "origins": origins, "limit": 5}))
                self.cache[key] = [
                    {"label": re.sub("<[^>]+>", "", r["attrs"]["label"]),
                     "detail": r["attrs"].get("detail", ""),
                     "lat": r["attrs"]["lat"], "lon": r["attrs"]["lon"]}
                    for r in data.get("results", [])]
            except Exception as e:  # noqa: BLE001
                print(f"   ! Geocoding {text}: {e}", file=sys.stderr)
                return []
        return self.cache[key]

    def locate(self, ort: str, plz: str = "", kanton: str = ""):
        """Gibt (lat, lon, Bezeichnung) zurück oder None."""
        if plz:
            for r in self._query(plz, "zipcode"):
                if r["label"].startswith(plz):
                    return r["lat"], r["lon"], r["label"]
        if ort:
            name = re.sub(r"\s*\(.*?\)", "", ort).strip()
            res = self._query(name, "gg25")
            kt = kanton.lower()
            for r in res:
                if (not kt or r["detail"].endswith(" " + kt)) and r["label"].split(" (")[0].lower() == name.lower():
                    return r["lat"], r["lon"], r["label"]
            for r in self._query(name, "zipcode"):
                if r["label"].split(" - ", 1)[-1].strip().lower() == name.lower():
                    return r["lat"], r["lon"], r["label"]
        return None

    def locate_any(self, candidates: list[str], plz: str, kanton: str):
        if plz:
            loc = self.locate("", plz, kanton)
            if loc:
                return loc
        for c in candidates:
            c = c.strip()
            if c:
                loc = self.locate(c, "", kanton)
                if loc and km_to_basel(loc[0], loc[1]) < 130:
                    return loc
        return None

    def find_place_in_text(self, text: str, kanton: str):
        """Sucht im Text nach einem Gemeindenamen des Kantons (best effort)."""
        cands = re.findall(r"\b(?:in|für das|für die|Schule|HPSZ|Primarschule|Schulhaus|Standort)\s+([A-ZÄÖÜ][a-zäöüé]+(?:[- ][A-ZÄÖÜ][a-zäöüé]+)?)", text)
        seen = []
        for c in cands:
            if c not in seen and c not in ("Kanton", "Engagement", "Ihre", "Sie"):
                seen.append(c)
        for c in seen[:12]:
            for r in self._query(c, "gg25"):
                if r["detail"].endswith(" " + kanton.lower()) and r["label"].split(" (")[0].lower() == c.lower():
                    return c
        return ""


def km_to_basel(lat: float, lon: float) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (BASEL[0], BASEL[1], lat, lon))
    a = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return round(6371 * 2 * math.asin(math.sqrt(a)), 1)

# --------------------------------------------------------------------------- ÖV-Reisezeit

OEV_CACHE = CACHE_DIR / "oev_v2.json"
OEV_TTL_TAGE = 30
SCHUL_PRAEFIX = r"^(Primarstufe|Primarschule|Kreisschule|Regionalschule|Schule|Schulen|Schulhaus|Gemeindeschule|Primar)\s+"


def km_between(a: tuple, b: tuple) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


def fusszeit_min(km: float) -> int:
    """Grobe Gehzeit: Luftlinie × 1.3 (Umwege), 4.8 km/h."""
    return round(km * 1.3 / 4.8 * 60)


def stichtag() -> date:
    """Nächster Dienstag–Donnerstag ausserhalb der Weihnachtsferien (Fahrplan eines normalen Schultags)."""
    from datetime import timedelta
    d = date.today() + timedelta(days=1)
    while d.weekday() not in (1, 2, 3) or (d.month == 12 and d.day >= 20) or (d.month == 1 and d.day <= 6):
        d += timedelta(days=1)
    return d


class Oev:
    """Reisezeit ab Basel SBB (Fahrt + Fussweg, ohne Wartezeit vor der Abfahrt), Werktag ab 06:00."""
    API = "https://transport.opendata.ch/v1/connections"

    def __init__(self, http: Http, geo: Geo):
        self.http, self.geo = http, geo
        self.cache = json.loads(OEV_CACHE.read_text()) if OEV_CACHE.exists() else {}
        self.tag = stichtag().isoformat()

    def save(self):
        OEV_CACHE.write_text(json.dumps(self.cache, ensure_ascii=False, indent=1))

    def schulhaus_lage(self, schulhaus: str, ort_loc: tuple):
        """Versucht das Schulhaus über swissNAMES3D (geo.admin 'gazetteer') zu finden, max. 4 km von der Ortsmitte."""
        name = re.sub(SCHUL_PRAEFIX, "", (schulhaus or "").strip(), flags=re.I).split(",")[0].strip()
        ort = ort_loc[2].split(" (")[0].split(" - ")[-1]
        if len(name) < 4 or name.lower() in ort.lower():
            return None
        for q in (f"Schulhaus {name} {ort}", f"{name} {ort}"):
            for r in self.geo._query(q, "gazetteer"):
                lab = r["label"].lower()
                if name.lower() in lab and "schul" in lab and km_between((r["lat"], r["lon"]), ort_loc) < 4:
                    return r["lat"], r["lon"], r["label"]
        return None

    def reisezeit(self, job: dict, ort_loc: tuple) -> dict | None:
        key = f'{job["kanton"]}|{job["ort"]}|{job["schulhaus"]}'
        c = self.cache.get(key)
        ttl = OEV_TTL_TAGE if c and c.get("min") is not None else 1
        if c and time.time() - c.get("ts", 0) < ttl * 86400:
            return c
        ziel = self.schulhaus_lage(job["schulhaus"], ort_loc)
        ziel_art = "Schulhaus" if ziel else "Ortsmitte"
        ziel = ziel or ort_loc
        res = {"min": None, "ziel": f"{ziel_art}: {ziel[2]}", "fuss_geschaetzt": False, "ts": time.time()}
        try:
            data = json.loads(self.http.get(self.API, params={
                "from": "Basel SBB", "to": f"{ziel[0]:.6f},{ziel[1]:.6f}",
                "date": self.tag, "time": "06:00", "limit": 6}))
            best = None
            for con in data.get("connections", []):
                m = re.match(r"(\d+)d(\d+):(\d+):(\d+)", con.get("duration") or "")
                if not m:
                    continue
                mins = int(m[1]) * 1440 + int(m[2]) * 60 + int(m[3])
                secs = con.get("sections") or []
                geschaetzt = False
                letzte_fuss = bool(secs and secs[-1].get("walk"))
                co = ((con.get("to") or {}).get("location") or {}).get("coordinate") or {}
                if not letzte_fuss and co.get("x") and co.get("y"):
                    km = km_between((co["x"], co["y"]), ziel)
                    if km > 0.15:
                        mins += fusszeit_min(km)
                        geschaetzt = True
                if best is None or mins < best[0]:
                    best = (mins, geschaetzt, len([x for x in secs if x.get("journey")]))
            if best:
                res.update({"min": best[0], "fuss_geschaetzt": best[1], "umstiege": max(best[2] - 1, 0)})
        except Exception as e:  # noqa: BLE001
            print(f"   ! ÖV {key}: {e}", file=sys.stderr)
        self.cache[key] = res
        return res

# --------------------------------------------------------------------------- Parsing

MONATE = {m: i for i, m in enumerate(
    ["januar", "februar", "märz", "april", "mai", "juni", "juli", "august",
     "september", "oktober", "november", "dezember"], 1)}

RE_PCT_RANGE = re.compile(r"(\d{1,3})\s*%?\s*(?:-|–|—|bis)\s*(\d{1,3})\s*%")
RE_PCT = re.compile(r"(?<![\d.,])(\d{1,3}(?:[.,]\d+)?)\s*(?:%|Prozent|Stellenprozent)")
RE_LEK = re.compile(r"(\d{1,2}(?:[.,]\d)?)\s*(?:(?:-|–|bis)\s*(\d{1,2}(?:[.,]\d)?))?\s*(?:(?:Wochen)?(?:Lektionen|Lekt\.?|WL\b|Lek\b)|L\b)", re.I)


def parse_pensum(*texts: str):
    """(min, max, roh) in %. Prozentangaben haben Vorrang vor Lektionen; der erste Text mit Treffer gewinnt."""
    for t in texts:
        if not t:
            continue
        m = RE_PCT_RANGE.search(t)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if 0 < a <= 100 and 0 < b <= 100:
                return min(a, b), max(a, b), m.group(0)
        m = RE_PCT.search(t)
        if m and 5 <= float(m.group(1).replace(",", ".")) <= 100:
            v = round(float(m.group(1).replace(",", ".")))
            return v, v, m.group(0)
        m = RE_LEK.search(t)
        if m:
            a = float(m.group(1).replace(",", "."))
            b = float(m.group(2).replace(",", ".")) if m.group(2) else a
            if 0 < a <= 32 and 0 < b <= 32:
                return round(min(a, b) / WL_100 * 100), round(max(a, b) / WL_100 * 100), m.group(0)
    return None, None, ""


RE_DATE = re.compile(r"\b(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{2,4})\b")
RE_DATE_LONG = re.compile(r"\b(\d{1,2})\.\s*(" + "|".join(MONATE) + r")\s+(\d{4})", re.I)
RE_SJ = re.compile(r"Schuljahr(?:es)?\s*(20\d\d)\s*/\s*(?:20)?(\d\d)", re.I)
RE_SEM = re.compile(r"(Frühlings|Herbst)semester\s*(20\d\d)", re.I)


def to_iso(d: int, m: int, y: int) -> str:
    if y < 100:
        y += 2000
    try:
        return date(y, m, d).isoformat()
    except ValueError:
        return ""


def parse_start(*texts: str):
    """(iso-Datum oder '', roh). Sucht bevorzugt nach 'per/ab/auf/von …'."""
    ctx = re.compile(r"(?:per|ab|auf|von|Stellenantritt|Arbeitsbeginn|Anstellung ab|Beginn|Eintritt|Start)[:\s]+(?:dem\s+|den\s+|sofort\s+oder\s+)?", re.I)
    for t in texts:
        if not t:
            continue
        if re.search(r"\b(ab sofort|per sofort|nach Vereinbarung)\b", t[:400], re.I) and not RE_DATE.search(t[:200]):
            pass
        for m in ctx.finditer(t):
            tail = t[m.end(): m.end() + 40]
            d = RE_DATE.match(tail) or RE_DATE_LONG.match(tail)
            if d:
                if d.re is RE_DATE_LONG:
                    return to_iso(int(d.group(1)), MONATE[d.group(2).lower()], int(d.group(3))), d.group(0)
                return to_iso(int(d.group(1)), int(d.group(2)), int(d.group(3))), d.group(0)
            sj = RE_SJ.match(tail)
            if sj:
                return f"{sj.group(1)}-08-01", sj.group(0)
            if re.match(r"sofort", tail, re.I):
                return date.today().isoformat(), "sofort"
        sj = RE_SJ.search(t)
        if sj:
            return f"{sj.group(1)}-08-01", sj.group(0)
        sem = RE_SEM.search(t)
        if sem:
            y = int(sem.group(2))
            return (f"{y}-02-01" if sem.group(1).lower().startswith("früh") else f"{y}-08-01"), sem.group(0)
        if re.search(r"\b(ab|per) sofort\b", t, re.I):
            return date.today().isoformat(), "sofort"
        if re.search(r"nach Vereinbarung", t, re.I):
            return "", "nach Vereinbarung"
    return "", ""


FAECHER = [
    ("Englisch", r"\bEnglisch"), ("Französisch", r"\bFranzösisch"), ("Deutsch", r"\bDeutsch(?!land)\b"),
    ("Mathematik", r"\bMathematik|\bMathe\b"), ("NMG", r"\bNMG\b|Natur,? Mensch,? Gesellschaft"),
    ("TTG", r"\bTTG\b|Textiles? (?:und technisches )?Gestalten|Technisches Gestalten|\bTG\b|\bTxG\b|Werken|Handarbeit"),
    ("BG", r"\bBG\b|Bildnerisches Gestalten|Zeichnen"), ("Musik", r"\bMusik(?!schule)|Singen"),
    ("Sport", r"\bSport\b|Bewegung und Sport|\bTurnen|\bSchwimmen|\bBS\b"),
    ("ERG/Religion", r"\bERG\b|Ethik|Religion"), ("Medien & Informatik", r"Medien und Informatik|\bM&I\b|\bMI\b|Informatik"),
    ("DaZ", r"\bDaZ\b|Deutsch als Zweitsprache"), ("Begabtenförderung", r"Begabten|Begabungsförderung"),
]


def parse_faecher(title: str, text: str) -> str:
    """Fächer aus Titel; aus dem Fliesstext nur in Sätzen, die Fach/Unterricht/Lektionen erwähnen."""
    found = []
    sentences = [s for s in re.split(r"(?<=[.!?\n])\s+", text or "")
                 if re.search(r"\bFach|\bFächer|unterricht|Lektionen|Pensum", s, re.I)
                 and not re.search(r"Lehrdiplom|Unterrichtsberechtigung|Diplom|Ausbildung|Abschluss", s, re.I)]
    hay_title = title or ""
    hay_text = " ".join(sentences)[:3000]
    for name, rx in FAECHER:
        if re.search(rx, hay_title) or re.search(rx, hay_text):
            found.append(name)
    return ", ".join(found)


def parse_stufe(*texts: str) -> str:
    for t in texts:
        if not t:
            continue
        m = re.search(r"\b([1-6])\.?\s*(?:[-–/]|bis|und|&)\s*([1-6])\.?\s*(?:Primar)?[Kk]lassen?\b", t)
        if m:
            return f"{m.group(1)}.–{m.group(2)}. Klasse"
        for m in re.finditer(r"\b([1-6])\.\s*(?:Primar)?[Kk]lasse", t):
            if not re.search(r"(bis|–|-|zur|zum)\s*$", t[max(0, m.start() - 8):m.start()]):
                return f"{m.group(1)}. Klasse"
        for k in ("Unterstufe", "Mittelstufe", "Basisstufe", "Eingangsstufe", "Einschulungsklasse",
                  "Kleinklasse", "Zyklus 1", "Zyklus 2"):
            if k.lower() in t.lower():
                return k
    return ""


def parse_rolle(title: str, text: str):
    """(Rolle, Stellvertretung bool)."""
    t = title or ""
    low = t.lower()
    stv = bool(re.search(r"stellvertretung|vertretung|vikariat|\bstv\b|befristet bis|mutterschaft|elternzeit|urlaub", low))
    if not stv:
        stv = bool(re.search(r"\b(Stellvertretung|Mutterschaftsvertretung|Vikariat)\b", (text or "")[:600]))
    if re.search(r"heilpäd|\bshp\b|\bisf\b", low) and not re.search(r"klassenlehr|\bklp\b", low):
        rolle = "Lehrperson"
    elif re.search(r"klassenlehr|\bklp\b|co-klassen|klassenleitung|klassenverantwortung", low):
        rolle = "Klassenlehrperson"
    elif re.search(r"fachlehr|fachlehrkraft|\bflp\b", low) or (
            re.search(r"\b(Englisch|Französisch|TTG|Textil|Werken|Musik|Sport|Turnen|Schwimmen|BG|NMG|Medien|ERG|Religion|DaZ)\b", t)
            and not re.search(r"\b[1-6]\.\s*Klasse", t)):
        rolle = "Fachlehrperson"
    elif re.search(r"klassenlehr|klassenverantwortung|als klassenlehrperson|klassenführung", (text or "").lower()[:1500]):
        rolle = "Klassenlehrperson"
    else:
        rolle = "Lehrperson"
    return rolle, stv


RE_EXCLUDE = re.compile(
    r"kindergarten(?!.{0,40}(primar|[1-6]\. ?klasse))|\bkiga\b|sekundar|\bsek\b|\bsek ?i\b|oberstufe|bezirksschule|realschule|"
    r"gymnas|maturit|kantonsschule|berufsfach|logopä|schulsozialarbeit|sozialarbeit|assistenz|klassenhilfe|"
    r"schulleit|konrektor|rektor|praktik|hauswart|koch|köchin|tagesstruktur|betreuung|sozialpädagog|"
    r"psychomotorik|musikschule|schulsekretariat|sachbearbeit|lernende|lehrstelle|zivildienst|"
    r"heilpädagogische früherziehung|audiopädagog|schulpsycholog|mittagstisch|sprachheil|"
    r"\b(?:stufen|standort|schul|bereichs|gesamt)leitung|\bict\b|supporter|zahnprophylaxe|therapeut|dyskalkulie",
    re.I)
RE_PRIMAR = re.compile(r"primar|[1-6]\.\s*(?:-|–|/|bis)?\s*(?:[1-6]\.)?\s*klasse|unterstufe|mittelstufe|basisstufe|"
                       r"eingangsstufe|einschulungsklasse|zyklus 1|zyklus 2", re.I)
RE_LEHR = re.compile(r"lehrperson|lehrer|lehrkraft|klassenlehr|fachlehr|heilpäd|\bshp\b|\bdaz\b|stellvertretung|"
                     r"vikariat|\bklp\b|unterricht", re.I)


def markierungen(title: str, text: str, extra: str = "") -> list[str]:
    tags = []
    hay = f"{title} {extra}"
    if re.search(r"heilpäd|\bshp\b|\bisf\b|integrative förder|förderlehr", hay, re.I):
        tags.append("SHP")
    if re.search(r"\bdaz\b|deutsch als zweitsprache", hay, re.I):
        tags.append("DaZ")
    if re.search(r"jobsharing|job-sharing|stellenteilung|aufteilung auf (?:2|zwei)|"
                 r"(?:auf|an) (?:2|zwei) (?:personen|lehrpersonen)|teilpensum|teilpensen|tandem|teilzeit möglich|in teilzeit",
                 f"{hay} {text}", re.I):
        tags.append("Jobsharing möglich")
    if re.search(r"sonderschul|hpsz|heilpädagogische[s]? schul|förderklasse|kleinklasse", f"{hay} {text[:800]}", re.I):
        tags.append("Sonderschule/Kleinklasse")
    return tags

# --------------------------------------------------------------------------- Job

def new_job(**kw) -> dict:
    base = dict(kanton="", quelle="", titel="", link="", ort="", plz="", schulhaus="",
                pensum_min=None, pensum_max=None, pensum_roh="", start="", start_roh="",
                rolle="", stellvertretung=False, faecher="", stufe="", hinweise=[],
                befristung="", publiziert="", distanz_km=None, ort_geo="", oev_min=None, oev_info="", text="")
    base.update(kw)
    return base


def finalize(job: dict, text: str):
    """Gemeinsame Heuristiken für Rolle, Fächer, Stufe, Markierungen."""
    title = job["titel"]
    job["rolle"], job["stellvertretung"] = parse_rolle(title, text)
    if job.get("befristung", "").lower().startswith("befristet") and re.search(r"stellvertret|vertretung|vikariat", f"{title} {text[:500]}", re.I):
        job["stellvertretung"] = True
    job["faecher"] = job["faecher"] or parse_faecher(title, text)
    job["stufe"] = job["stufe"] or parse_stufe(title, text[:1500])
    job["hinweise"] = sorted(set(job["hinweise"] + markierungen(title, text, job.get("schulhaus", ""))))
    if job["pensum_min"] is None:
        job["hinweise"].append("Pensum unbekannt")
    job["text"] = text[:4000]
    return job


def is_relevant(title: str, context: str, need_primar: bool = True) -> tuple[bool, str]:
    if RE_EXCLUDE.search(title):
        return False, "ausgeschlossen (Titel)"
    hay = f"{title} {context}"
    if not RE_LEHR.search(hay):
        return False, "keine Lehrstelle"
    if need_primar and not RE_PRIMAR.search(hay):
        return False, "nicht Primar"
    return True, ""

# --------------------------------------------------------------------------- Quellen


def source_ag(http: Http, log: dict) -> list[dict]:
    """Kanton Aargau – talent-soft Stellenportal, Facette Schultyp=Primarschule (+ stufenübergreifend)."""
    B = "https://kantonaargau-career.talent-soft.com"
    facets = {"2377": "Primarschule", "2387": "Diverse Schultypen", "2394": "Stufen- und typenübergreifend"}
    items: dict[str, dict] = {}
    for code, label in facets.items():
        http.s.cookies.clear()
        page_html = http.get(f"{B}/stelle/liste-aller-stellen.aspx?changefacet=1"
                             f"&facet_JobDescription_CustomCodeTableValue1={code}&LCID=1031")
        m = re.search(r"(\d+) Stellenangebote", page_html)
        total = int(m.group(1)) if m else 0
        pages = max(1, math.ceil(total / 10))
        for p in range(1, pages + 1):
            if p > 1:
                page_html = http.get(f"{B}/stelle/liste-aller-stellen.aspx?page={p}&LCID=1031")
            for li in soup(page_html).select("li.ts-offer-list-item"):
                a = li.select_one("a.ts-offer-list-item__title-link")
                if not a:
                    continue
                desc = [x.get_text(" ", strip=True) for x in li.select(".ts-offer-list-item__description li")]
                items.setdefault(urljoin(B, a["href"]), {
                    "title": a.get_text(" ", strip=True), "attr_title": a.get("title", ""),
                    "org": desc[2] if len(desc) > 2 else "", "pub": desc[1] if len(desc) > 1 else "",
                    "facet": label})
        print(f"   AG Facette {label}: {total} Stellen")
    log["gefunden"] = len(items)
    jobs = []
    for url, it in items.items():
        if RE_EXCLUDE.search(it["title"]) or RE_EXCLUDE.search(it["attr_title"].split(" - ")[-1]):
            continue
        try:
            d = soup(http.get(url, cache=True))
        except Exception as e:  # noqa: BLE001
            log.setdefault("fehler", []).append(f"{url}: {e}")
            continue
        content = d.select_one(".ts-offer-page__content-details") or d
        fields = {}
        for h in content.find_all("h3"):
            sib = h.find_next_sibling()
            fields[h.get_text(" ", strip=True)] = sib.get_text(" ", strip=True) if sib else ""
        text = clean_text(content)
        schultyp = fields.get("Schultyp", "")
        funktion = fields.get("Funktion", "")
        if it["facet"] != "Primarschule" and not RE_PRIMAR.search(f"{schultyp} {it['title']} {text[:1500]}"):
            continue
        if RE_EXCLUDE.search(funktion) or (RE_EXCLUDE.search(schultyp) and not RE_PRIMAR.search(schultyp)):
            continue
        ok, _ = is_relevant(it["title"] + " " + funktion, text[:2000], need_primar=False)
        if not ok:
            continue
        arbeitsort = fields.get("Arbeitsort", "")
        m = re.search(r"\b(\d{4})\s+(.+)$", arbeitsort)
        plz, ort = (m.group(1), m.group(2)) if m else ("", fields.get("Einsatzort", arbeitsort))
        pmin, pmax = fields.get("Stellenprozent Minimum", ""), fields.get("Stellenprozent Maximum", "")
        lek = fields.get("Unterrichtspensum in Wochenlektionen (nur Lehrpersonen)", "")
        lek_txt = lek if re.search(r"[A-Za-z]", lek) else (f"{lek} WL" if lek else "")
        lek_p = parse_pensum(lek_txt) if lek_txt else (None, None, "")
        m_l = re.match(r"\s*(\d+(?:[.,]\d)?)\s*(?:-|–|bis)?\s*(\d+(?:[.,]\d)?)?", lek)
        wl_equals_pct = bool(m_l and pmin.isdigit() and float(m_l.group(1).replace(",", ".")) == float(pmin))
        if pmin.isdigit() and pmax.isdigit() and not (wl_equals_pct and lek_p[0] is not None):
            pensum = (int(pmin), int(pmax), (f"{pmin} %" if pmin == pmax else f"{pmin}–{pmax} %") + (f" ({lek_txt})" if lek_txt else ""))
        elif lek_p[0] is not None:
            pensum = lek_p
        else:
            pensum = parse_pensum(f"{lek} Lektionen" if lek else "", it["title"], text)
        start_field = fields.get("Anstellung ab", "")
        dm = RE_DATE.search(start_field)
        start = (to_iso(int(dm.group(1)), int(dm.group(2)), int(dm.group(3))), start_field) if dm else parse_start(it["title"], text)
        job = new_job(kanton="AG", quelle="Kanton AG (talent-soft)", titel=it["title"], link=url,
                      ort=ort, plz=plz, schulhaus=it["org"] or fields.get("Schulstandort", ""),
                      pensum_min=pensum[0], pensum_max=pensum[1], pensum_roh=pensum[2],
                      start=start[0], start_roh=start[1], befristung=fields.get("Befristung", ""),
                      publiziert=it["pub"], hinweise=[] if "Primar" in schultyp else [f"Schultyp: {schultyp}"])
        jobs.append(finalize(job, f"{funktion}\n{text}"))
    return jobs


def _prospective_list(http: Http, cc: str) -> list[dict]:
    """Liste eines prospective.ch Career Centers (alle Stellen in einem Aufruf)."""
    page_html = http.get(f"https://ohws.prospective.ch/public/v1/careercenter/{cc}/",
                         params={"offset": 0, "limit": 500, "lang": "de"})
    return soup(page_html)


def source_bl(http: Http, log: dict) -> list[dict]:
    """Kanton Basel-Landschaft – prospective Career Center 1571 (Detail auf jobs.baselland.ch)."""
    s = _prospective_list(http, "1571")
    links = s.select('a[href*="jobs.baselland.ch/offene-stellen/"]')
    log["gefunden"] = len(links)
    jobs = []
    for a in links:
        title_div = a.select_one(".berufswelt")
        sub = title_div.find("p").get_text(" ", strip=True) if title_div and title_div.find("p") else ""
        if title_div and title_div.find("p"):
            title_div.find("p").extract()
        title = title_div.get_text(" ", strip=True) if title_div else a.get("title", "")
        schulhaus = (a.select_one(".direction") or a).get_text(" ", strip=True)
        ort = (a.select_one(".ort") or a).get_text(" ", strip=True)
        ok, why = is_relevant(title, f"{sub} {schulhaus}")
        if not ok:
            continue
        url = a["href"]
        try:
            d = soup(http.get(url, cache=True))
            text = clean_text(d.select_one("main") or d.body or d)
        except Exception as e:  # noqa: BLE001
            # z.B. Cloudflare-Sperre von jobs.baselland.ch (GitHub Actions): nur Listendaten nutzen
            log.setdefault("fehler", []).append(f"{url}: {e}")
            text = f"{title}\n{sub}\n{schulhaus}\n(Details nicht abrufbar – bitte Inserat öffnen)"
        # Vorteile/„Über uns"-Boilerplate abschneiden
        text_main = re.split(r"Ihre Vorteile bei uns|Mitarbeitende im Zentrum", text)[0]
        pensum = parse_pensum(title, sub, text_main)
        start = parse_start(sub, text_main)
        befr = ""
        m = re.search(r"Befristung[^\n]*", text_main)
        if m:
            befr = m.group(0)
        job = new_job(kanton="BL", quelle="Kanton BL (jobs.baselland.ch)", titel=f"{title}" + (f" – {sub}" if sub else ""),
                      link=url, ort=ort, schulhaus=schulhaus, pensum_min=pensum[0], pensum_max=pensum[1],
                      pensum_roh=pensum[2], start=start[0], start_roh=start[1], befristung=befr)
        jobs.append(finalize(job, text_main))
    return jobs


SO_REGION_ORT = {"Dorneck-Thierstein": "Breitenbach", "Thal-Gäu": "Balsthal", "Olten": "Olten",
                 "Solothurn": "Solothurn", "Grenchen": "Grenchen", "Wasseramt": "Gerlafingen",
                 "Bucheggberg": "Messen", "Lebern": "Grenchen"}


def source_so(http: Http, geo: Geo, log: dict) -> list[dict]:
    """Kanton Solothurn – prospective Career Center 1001566 (ktso.prospective.ch, Detail auf job.so.ch)."""
    s = _prospective_list(http, "1001566")
    links = s.select('a.job[href*="job.so.ch/offene-stellen/"]')
    log["gefunden"] = len(links)
    jobs = []
    for a in links:
        title = (a.select_one(".jobTitle") or a).get_text(" ", strip=True)
        info = {}
        for sp in a.select(".jobInfo span"):
            k = sp.contents[0].strip().rstrip(":") if sp.contents and isinstance(sp.contents[0], str) else ""
            v = sp.find("strong").get_text(" ", strip=True) if sp.find("strong") else ""
            info[k] = v
        if info.get("Arbeitswelt") and "Bildung" not in info["Arbeitswelt"]:
            continue
        ok, _ = is_relevant(title, "", need_primar=False)
        if not ok:
            continue
        url = a["href"]
        try:
            d = soup(http.get(url, cache=True))
        except Exception as e:  # noqa: BLE001
            log.setdefault("fehler", []).append(f"{url}: {e}")
            continue
        text = clean_text(d.body or d)
        if not RE_PRIMAR.search(f"{title} {text}") or re.search(r"kantonsschule|maturit|gymnas", text[:2500], re.I):
            continue
        pensum = parse_pensum(info.get("Pensum", ""), title, text)
        start_raw = info.get("Arbeitsbeginn", "")
        dm = RE_DATE.search(start_raw)
        start = (to_iso(int(dm.group(1)), int(dm.group(2)), int(dm.group(3))), start_raw) if dm else parse_start(text)
        region = info.get("Region", "")
        ort = geo.find_place_in_text(text[:3000], "SO") or SO_REGION_ORT.get(region, region)
        schulhaus = ""
        m = re.search(r"Für (?:das|die|den)\s+([^\n]{3,60}?)\s+suchen wir", text)
        if m:
            schulhaus = m.group(1)
        job = new_job(kanton="SO", quelle="Kanton SO (job.so.ch)", titel=title, link=url, ort=ort,
                      schulhaus=schulhaus or "Kanton Solothurn", pensum_min=pensum[0], pensum_max=pensum[1],
                      pensum_roh=pensum[2], start=start[0], start_roh=start[1],
                      befristung=info.get("Vertrag", ""), publiziert=(a.select_one(".onlineDate") or a).get_text(" ", strip=True).replace("Veröffentlicht", "").strip(),
                      hinweise=[f"Region {region}"] if region and not geo.find_place_in_text(text[:3000], "SO") else [])
        jobs.append(finalize(job, text))
    return jobs


def source_bs(http: Http, log: dict) -> list[dict]:
    """Kanton Basel-Stadt – stellenmarkt.bs.ch (Volksschulen Basel; Riehen/Bettingen haben eigene Portale)."""
    B = "https://stellenmarkt.bs.ch/kbs/"
    first = http.get(B)
    m = re.search(r'class="counter">(\d+)<', first)
    total = int(m.group(1)) if m else 0
    per_page = max(1, len(soup(first).select(".job a[href^='job/details']")))
    last = math.ceil(total / per_page) if total else 1
    # Die Seite N enthält kumulativ alle Stellen von Seite 1..N
    page_html = http.get(B, params={"page": last}) if last > 1 else first
    entries = {}
    for a in soup(page_html).select(".job a[href^='job/details']"):
        t = a.select_one(".jobtitle")
        org = a.select_one(".organization")
        entries.setdefault(urljoin(B, a["href"]), (t.get_text(" ", strip=True) if t else "", org.get_text(" ", strip=True) if org else ""))
    log["gefunden"] = len(entries)
    jobs = []
    for url, (title, org) in entries.items():
        if org and "Erziehung" not in org:
            continue
        ok, _ = is_relevant(title, "", need_primar=False)
        if not ok:
            continue
        try:
            d = soup(http.get(url, cache=True))
        except Exception as e:  # noqa: BLE001
            log.setdefault("fehler", []).append(f"{url}: {e}")
            continue
        text = clean_text(d.body or d)
        text_main = re.split(r"\nVorteile\n|Einblick in unsere Arbeit", text)[0]
        lines = text_main.split("\n")
        orgline = next((l for l in lines if l.startswith("Erziehungsdepartement")), "")
        if not RE_PRIMAR.search(f"{title} {orgline} {text_main}"):
            continue
        if re.search(r"Sekundar|Gymnas|Maturit|Mittelschul", f"{title} {orgline}", re.I):
            continue
        schulhaus = orgline.split(",")[-1].strip() if orgline else ""
        pensum = parse_pensum(title, "\n".join(lines[:6]), text_main)
        start = ("", "")
        idx = lines.index(orgline) if orgline in lines else -1
        if idx >= 0 and idx + 1 < len(lines):
            dm = RE_DATE.fullmatch(lines[idx + 1].strip())
            if dm:
                start = (to_iso(int(dm.group(1)), int(dm.group(2)), int(dm.group(3))), lines[idx + 1].strip())
        if not start[0]:
            start = parse_start(text_main)
        ort = "Basel"
        if re.search(r"Riehen", f"{orgline}"):
            ort = "Riehen"
        elif re.search(r"Bettingen", f"{orgline}"):
            ort = "Bettingen"
        job = new_job(kanton="BS", quelle="Kanton BS (stellenmarkt.bs.ch)", titel=title, link=url, ort=ort,
                      schulhaus=schulhaus, pensum_min=pensum[0], pensum_max=pensum[1], pensum_roh=pensum[2],
                      start=start[0], start_roh=start[1])
        jobs.append(finalize(job, text_main))
    return jobs

# --------------------------------------------------------------------------- Ausgabe

TOL = 2   # Rundungstoleranz (z.B. 8 Lektionen = 28.6 %)


def in_band(j: dict, lo=PENSUM_BAND[0], hi=PENSUM_BAND[1], jobsharing=True) -> bool:
    if j["pensum_min"] is None:
        return True   # unbekannt -> sicherheitshalber anzeigen
    if jobsharing and "Jobsharing möglich" in j["hinweise"]:
        return True
    return j["pensum_max"] >= lo - TOL and j["pensum_min"] <= hi + TOL


def pensum_str(j: dict) -> str:
    if j["pensum_min"] is None:
        return "?"
    return f"{j['pensum_min']} %" if j["pensum_min"] == j["pensum_max"] else f"{j['pensum_min']}–{j['pensum_max']} %"


def rolle_str(j: dict) -> str:
    return j["rolle"] + (" (Stellvertretung)" if j["stellvertretung"] else "")


CSV_COLS = ["distanz_km", "oev_min", "kanton", "ort", "plz", "schulhaus", "titel", "pensum", "pensum_min", "pensum_max",
            "pensum_roh", "start", "start_roh", "rolle", "stellvertretung", "stufe", "faecher", "hinweise",
            "befristung", "publiziert", "quelle", "link"]


def write_csv(path: Path, jobs: list[dict]):
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(CSV_COLS)
        for j in jobs:
            row = dict(j, pensum=pensum_str(j), hinweise=", ".join(j["hinweise"]),
                       stellvertretung="ja" if j["stellvertretung"] else "nein")
            w.writerow([row.get(c, "") if row.get(c) is not None else "" for c in CSV_COLS])


def html_payload(jobs: list[dict], log: dict) -> dict:
    """Daten für die Oberfläche (auch von app.py als /api/daten ausgeliefert)."""
    keys = ("distanz_km", "oev_min", "oev_info", "kanton", "ort", "plz", "schulhaus", "titel", "pensum_min", "pensum_max", "pensum_roh",
            "start", "start_roh", "rolle", "stellvertretung", "stufe", "faecher", "hinweise", "befristung",
            "quelle", "link")
    return {"stand": datetime.now().strftime("%d.%m.%Y %H:%M"),
            "quellen": [[k, v["status"]] for k, v in log.items()],
            "stellen": [{k: j[k] for k in keys} for j in jobs]}


def write_html(path: Path, jobs: list[dict], log: dict):
    payload = json.dumps(html_payload(jobs, log), ensure_ascii=False).replace("</", "<\\/")
    path.write_text(HTML_TEMPLATE.replace("__PAYLOAD__", payload), encoding="utf-8")


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Primarlehrer-Stellen AG · SO · BS · BL</title>
<style>
 :root{--bg:#fafaf8;--fg:#1d1d1f;--mut:#6b6b70;--line:#e3e3e0;--acc:#0b5cad;--chip:#eef3fa}
 *{box-sizing:border-box} body{margin:0;font:15px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--fg)}
 header{padding:20px 24px 8px;display:flex;flex-wrap:wrap;gap:12px 24px;align-items:flex-start;justify-content:space-between}
 h1{font-size:22px;margin:0 0 4px} .mut{color:var(--mut);font-size:13px}
 .runbox{display:flex;flex-direction:column;align-items:flex-end;gap:4px;min-width:260px}
 #run{background:var(--acc);color:#fff;border-color:var(--acc);font-weight:600;padding:8px 16px}
 #run:disabled{opacity:.6;cursor:wait}
 #runstate{font-size:13px;color:var(--mut);max-width:420px;text-align:right}
 .spin{display:inline-block;width:12px;height:12px;border:2px solid #fff;border-right-color:transparent;border-radius:50%;animation:sp 1s linear infinite;vertical-align:-1px;margin-right:6px}
 @keyframes sp{to{transform:rotate(360deg)}}
 .filters{display:flex;flex-wrap:wrap;gap:14px 22px;align-items:flex-end;padding:12px 24px 16px;border-bottom:1px solid var(--line)}
 fieldset{border:0;padding:0;margin:0} legend{display:block;font-size:12px;color:var(--mut);margin-bottom:4px;text-transform:uppercase;letter-spacing:.03em}
 .chk{display:inline-flex;gap:4px;align-items:center;margin-right:10px;font-size:14px}
 input[type=number]{width:64px} input[type=search]{width:220px} input,select{font:inherit;padding:4px 6px;border:1px solid #c9c9c6;border-radius:6px;background:#fff}
 button{font:inherit;padding:5px 10px;border-radius:6px;border:1px solid #c9c9c6;background:#fff;cursor:pointer}
 .count{padding:10px 24px;font-size:14px}
 .wrap{overflow-x:auto;padding:0 12px 24px}
 table{border-collapse:collapse;width:100%;min-width:1100px;background:#fff}
 th,td{padding:8px 10px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
 th{position:sticky;top:0;background:#f3f3f0;font-size:13px;white-space:nowrap;user-select:none}
 th.s{cursor:pointer} th.s:hover{color:var(--acc)} th .ar{color:var(--acc)}
 td.num{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
 tr:hover td{background:#f7f9fc}
 tr.neu td:first-child{box-shadow:inset 3px 0 0 #2a9d58}
 .t{font-weight:600} .sub{color:var(--mut);font-size:13px}
 .chipx{display:inline-block;background:var(--chip);border-radius:10px;padding:1px 8px;font-size:12px;margin:2px 4px 0 0}
 .chipx.new{background:#e3f4ea;color:#1d6b3c}
 .warn{background:#fdf0e0}
 a{color:var(--acc)}
 details{padding:0 24px 24px;font-size:13px;color:var(--mut)}
 .intro{padding:12px 24px 4px;font-size:14px;line-height:1.5;max-width:900px} .intro p{margin:0 0 8px}
</style></head><body>
<header>
 <div><h1>Primarlehrer-Stellen in AG · SO · BS · BL</h1>
 <div class="mut">Zuletzt aktualisiert: <b id="stand"></b> · Distanz = Luftlinie zu Basel · ÖV = reine Reisezeit ab Basel SBB (Fahrt + Fussweg, ohne Wartezeit), Werktag ab 6 Uhr · Lektionen mit 28 WL = 100 % umgerechnet · Pensum-Filter mit 2 %-Punkten Toleranz</div></div>
 <div class="runbox"><button id="run">Neu suchen</button><div id="runstate"></div></div>
</header>
<section class="intro">
 <p>Diese Seite sammelt offene <b>Stellen für Primarlehrpersonen</b> aus den offiziellen Stellenportalen der Kantone
 <b>Aargau</b> (Schulen des Kantons und der Gemeinden), <b>Basel-Landschaft</b> (inkl. Gemeinde-Primarschulen),
 <b>Basel-Stadt</b> (Volksschulen Basel) und <b>Solothurn</b> (nur kantonale Stellen). Sie ist nach Luftlinien-Distanz zu Basel sortiert.
 <span id="autoinfo"></span></p>
 <p>Startdatum, Pensum, Ort, Schulhaus, Fächer und Rolle (Klassen-, Fach- oder Lehrperson, Stellvertretung) werden automatisch aus den Inseraten gelesen
 und können ungenau sein. Prüfe sie vor einer Bewerbung im Inserat (Link in der letzten Spalte). Lektionen sind mit 28 Lektionen = 100 % umgerechnet.
 Standardmässig siehst du Pensen von 30–50 % sowie Stellen mit Jobsharing. Mit den Filtern kannst du das ändern und z. B. SHP-, DaZ- oder Sonderschulstellen ausblenden.</p>
 <p class="mut">Nicht enthalten: Riehen und Bettingen, Gemeindeschulen im Kanton Solothurn sowie Stellen, die nur auf privaten Jobbörsen (jobs.ch, jobup.ch) erscheinen.</p>
</section>
<div class="filters">
 <fieldset><legend>Kanton</legend><span id="fk"></span></fieldset>
 <fieldset><legend>Rolle</legend><span id="fr"></span></fieldset>
 <fieldset><legend>Pensum (Überlappung)</legend>
  <input type="number" id="pmin" value="30" min="0" max="100"> – <input type="number" id="pmax" value="50" min="0" max="100"> %
  <label class="chk"><input type="checkbox" id="punk" checked> unbekannte zeigen</label>
  <label class="chk"><input type="checkbox" id="pjs" checked> Jobsharing-Stellen immer zeigen</label></fieldset>
 <fieldset><legend>Max. Distanz</legend><input type="number" id="dmax" placeholder="km" min="0"> km</fieldset>
 <fieldset><legend>Stellvertretungen</legend><select id="stv"><option value="alle">alle</option><option value="ohne">ausblenden</option><option value="nur">nur diese</option></select></fieldset>
 <fieldset><legend>Ausblenden</legend>
  <label class="chk"><input type="checkbox" id="xshp"> SHP</label>
  <label class="chk"><input type="checkbox" id="xdaz"> DaZ</label>
  <label class="chk"><input type="checkbox" id="xson"> Sonderschule/Kleinklasse</label></fieldset>
 <fieldset><legend>Suche</legend><input type="search" id="q" placeholder="Ort, Fach, Schulhaus …"></fieldset>
 <button id="reset">Zurücksetzen</button>
</div>
<div class="count" id="count"></div>
<div class="wrap"><table><thead><tr id="hd"></tr></thead><tbody id="tb"></tbody></table></div>
<details><summary>Quellen des letzten Laufs</summary><ul id="quellen"></ul></details>
<script>
let PAYLOAD = __PAYLOAD__;
let DATA = PAYLOAD.stellen;
let NEU = new Set();   // Links, die beim letzten Knopf-Lauf neu dazugekommen sind
const SERVER = ['127.0.0.1','localhost'].includes(location.hostname);
const GHPAGES = location.hostname.endsWith('github.io');
const COLS = [
 {k:'distanz_km',l:'Distanz',s:true},
 {k:'oev_min',l:'ÖV ab Basel SBB',s:true},
 {k:'kanton',l:'Kanton',s:true},
 {k:'ort',l:'Ort / Schulhaus',s:true},
 {k:'titel',l:'Stelle',s:false},
 {k:'pensum',l:'Pensum',s:true},
 {k:'start',l:'Start',s:true},
 {k:'rolle',l:'Rolle',s:true},
 {k:'faecher',l:'Fächer / Stufe',s:false},
 {k:'link',l:'Link',s:false},
];
const ROLES = ['Klassenlehrperson','Lehrperson','Fachlehrperson'];
const KANTONE = ['AG','SO','BS','BL'];
const DEFAULTS = {k:KANTONE, r:ROLES, pmin:30, pmax:50, punk:true, pjs:true, dmax:'', stv:'alle', xshp:false, xdaz:false, xson:false, q:'', sortK:'distanz_km', sortDir:1};
const LSKEY = 'jobsuche-filter-v1';
let sortK='distanz_km', sortDir=1;
const $=id=>document.getElementById(id);
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
function chk(container, name, values){ $(container).innerHTML = values.map(v=>`<label class="chk"><input type="checkbox" name="${name}" value="${v}"> ${v}</label>`).join(''); }
chk('fk','k',KANTONE); chk('fr','r',ROLES);
function checked(name){ return [...document.querySelectorAll(`input[name=${name}]:checked`)].map(x=>x.value); }
function fmtDate(iso){ if(!iso) return ''; const [y,m,d]=iso.split('-'); return `${d}.${m}.${y}`; }
function val(j,k){ if(k==='pensum') return j.pensum_min??999; if(k==='distanz_km') return j.distanz_km??9999; if(k==='oev_min') return j.oev_min??9999; if(k==='start') return j.start||'9999'; return (j[k]||'').toString().toLowerCase(); }

function getState(){ return {k:checked('k'), r:checked('r'), pmin:$('pmin').value, pmax:$('pmax').value, punk:$('punk').checked, pjs:$('pjs').checked,
  dmax:$('dmax').value, stv:$('stv').value, xshp:$('xshp').checked, xdaz:$('xdaz').checked, xson:$('xson').checked, q:$('q').value, sortK, sortDir}; }
function setState(s){ s={...DEFAULTS, ...s};
  document.querySelectorAll('input[name=k]').forEach(c=>c.checked=s.k.includes(c.value));
  document.querySelectorAll('input[name=r]').forEach(c=>c.checked=s.r.includes(c.value));
  $('pmin').value=s.pmin; $('pmax').value=s.pmax; $('punk').checked=s.punk; $('pjs').checked=s.pjs; $('dmax').value=s.dmax;
  $('stv').value=s.stv; $('xshp').checked=s.xshp; $('xdaz').checked=s.xdaz; $('xson').checked=s.xson; $('q').value=s.q;
  sortK=s.sortK; sortDir=s.sortDir; }
function save(){ try{ localStorage.setItem(LSKEY, JSON.stringify(getState())); }catch(e){} }
function load(){ try{ return JSON.parse(localStorage.getItem(LSKEY)||'{}'); }catch(e){ return {}; } }

function render(){
  const s=getState(), lo=+s.pmin||0, hi=s.pmax===''?100:+s.pmax, dmax=s.dmax===''?Infinity:+s.dmax, q=s.q.trim().toLowerCase();
  let rows = DATA.filter(j=>{
    const h=j.hinweise||[];
    if(!s.k.includes(j.kanton)) return false;
    if(!s.r.includes(j.rolle)) return false;
    const jsOk = s.pjs && h.includes('Jobsharing möglich');
    if(j.pensum_min==null){ if(!s.punk) return false; } else if(!jsOk && !(j.pensum_max>=lo-2 && j.pensum_min<=hi+2)) return false;
    if(j.distanz_km!=null && j.distanz_km>dmax) return false;
    if(s.stv==='ohne' && j.stellvertretung) return false;
    if(s.stv==='nur' && !j.stellvertretung) return false;
    if(s.xshp && h.includes('SHP')) return false;
    if(s.xdaz && h.includes('DaZ')) return false;
    if(s.xson && h.includes('Sonderschule/Kleinklasse')) return false;
    if(q){ const hay=[j.ort,j.schulhaus,j.titel,j.faecher,j.stufe,j.rolle,h.join(' '),j.kanton].join(' ').toLowerCase(); if(!q.split(/\s+/).every(w=>hay.includes(w))) return false; }
    return true;
  });
  rows.sort((a,b)=>{ const x=val(a,sortK), y=val(b,sortK); return (x<y?-1:x>y?1:(val(a,'distanz_km')-val(b,'distanz_km')))*sortDir; });
  $('hd').innerHTML = COLS.map(c=>`<th class="${c.s?'s':''}" data-k="${c.k}">${c.l}${sortK===c.k?` <span class="ar">${sortDir>0?'▲':'▼'}</span>`:''}</th>`).join('');
  document.querySelectorAll('th.s').forEach(th=>th.onclick=()=>{ const k=th.dataset.k; if(sortK===k) sortDir*=-1; else {sortK=k; sortDir=1;} save(); render(); });
  $('tb').innerHTML = rows.map(j=>{
    const p = j.pensum_min==null?'<span class="chipx warn">?</span>':(j.pensum_min===j.pensum_max?`${j.pensum_min} %`:`${j.pensum_min}–${j.pensum_max} %`);
    const neu = NEU.has(j.link);
    const tags=(neu?'<span class="chipx new">neu</span>':'')+(j.hinweise||[]).map(h=>`<span class="chipx">${esc(h)}</span>`).join('');
    return `<tr class="${neu?'neu':''}">
      <td class="num">${j.distanz_km==null?'?':j.distanz_km.toFixed(1)+' km'}</td>
      <td class="num" title="${esc(j.oev_info)}">${j.oev_min==null?'?':(j.oev_min>=60?Math.floor(j.oev_min/60)+' h '+String(j.oev_min%60).padStart(2,'0'):j.oev_min)+' min'}</td>
      <td>${esc(j.kanton)}</td>
      <td><div class="t">${esc(j.ort)}${j.plz?` <span class="sub">${esc(j.plz)}</span>`:''}</div><div class="sub">${esc(j.schulhaus)}</div></td>
      <td><div>${esc(j.titel)}</div>${tags}</td>
      <td class="num" title="${esc(j.pensum_roh)}">${p}<div class="sub">${esc(j.pensum_roh)}</div></td>
      <td>${fmtDate(j.start)}<div class="sub">${j.start?'':esc(j.start_roh)}</div></td>
      <td>${esc(j.rolle)}${j.stellvertretung?'<div><span class="chipx">Stellvertretung</span></div>':''}</td>
      <td>${esc(j.faecher)}<div class="sub">${esc(j.stufe)}</div></td>
      <td><a href="${esc(j.link)}" target="_blank" rel="noopener">Inserat ↗</a><div class="sub">${esc(j.quelle)}</div></td></tr>`;
  }).join('');
  $('count').textContent = `${rows.length} von ${DATA.length} Primar-Stellen angezeigt`;
}
function showMeta(){
  $('stand').textContent = PAYLOAD.stand;
  $('quellen').innerHTML = PAYLOAD.quellen.map(([k,v])=>`<li><b>${esc(k)}</b>: ${esc(v)}</li>`).join('');
}

// ---- Neu-suchen-Knopf (nur mit lokalem Server, start.sh)
const runBtn=$('run'), runState=$('runstate');
if(GHPAGES){ runBtn.style.display='none'; runState.textContent='Wird automatisch alle 4 Stunden aktualisiert.'; $('autoinfo').textContent='Die Liste wird automatisch alle 4 Stunden aktualisiert.'; }
function busy(on, text){ runBtn.disabled=on; runBtn.innerHTML = on?'<span class="spin"></span>Suche läuft …':'Neu suchen'; runState.textContent=text||''; }
async function loadData(){
  const r = await fetch('/api/daten', {cache:'no-store'}); if(!r.ok) throw new Error('Daten nicht ladbar');
  const old = new Set(DATA.map(j=>j.link));
  PAYLOAD = await r.json(); DATA = PAYLOAD.stellen;
  NEU = new Set(DATA.map(j=>j.link).filter(l=>!old.has(l)));
  showMeta(); render();
  return NEU.size;
}
async function poll(){
  try{
    const st = await (await fetch('/api/status',{cache:'no-store'})).json();
    if(st.laeuft){ busy(true, st.meldung||''); setTimeout(poll, 1500); return; }
    if(st.fehler){ busy(false, 'Fehler: '+st.fehler); return; }
    const n = await loadData();
    busy(false, `Fertig: ${DATA.length} Stellen` + (st.dauer?` in ${st.dauer} s`:'') + (n?`, ${n} neu (grün markiert)`:', keine neuen'));
  }catch(e){ busy(false, 'Verbindung zum Server verloren. Läuft start.sh noch?'); }
}
runBtn.onclick = async ()=>{
  if(!SERVER){ runState.innerHTML='Neu suchen geht nur, wenn die Seite über <b>start.sh</b> geöffnet wurde (oder Doppelklick auf „Jobsuche“).'; return; }
  busy(true,'Starte …');
  try{ const r = await fetch('/api/suche',{method:'POST'}); if(!r.ok && r.status!==409) throw new Error(r.status); poll(); }
  catch(e){ busy(false,'Konnte die Suche nicht starten: '+e.message); }
};

document.querySelectorAll('.filters input, .filters select').forEach(el=>el.addEventListener('input',()=>{ save(); render(); }));
$('reset').onclick=()=>{ setState(DEFAULTS); save(); render(); };
setState(load()); showMeta(); render();
if(SERVER){ fetch('/api/status').then(r=>r.json()).then(st=>{ if(st.laeuft) poll(); else loadData(); }).catch(()=>{}); }
</script></body></html>
"""

# --------------------------------------------------------------------------- Main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--nocache", action="store_true", help="Detailseiten nicht aus dem Cache laden")
    ap.add_argument("--quellen", default="AG,SO,BS,BL", help="Komma-Liste, z.B. AG,BL")
    args = ap.parse_args()

    http = Http(use_cache=not args.nocache)
    geo = Geo(http)
    oev = Oev(http, geo)
    wanted = [q.strip().upper() for q in args.quellen.split(",")]
    sources = {"AG": lambda lg: source_ag(http, lg), "SO": lambda lg: source_so(http, geo, lg),
               "BS": lambda lg: source_bs(http, lg), "BL": lambda lg: source_bl(http, lg)}
    log: dict[str, dict] = {}
    jobs: list[dict] = []
    for k in wanted:
        lg: dict = {}
        print(f"→ {k} …")
        try:
            res = sources[k](lg)
            jobs += res
            lg["status"] = f"ok – {lg.get('gefunden', '?')} Inserate gesichtet, {len(res)} Primar-Lehrstellen"
            if lg.get("fehler"):
                lg["status"] += f", {len(lg['fehler'])} Detailseiten fehlgeschlagen"
        except Exception as e:  # noqa: BLE001
            lg["status"] = f"FEHLER: {e}"
        print(f"   {lg['status']}")
        log[k] = lg
    log["jobs.ch / jobup.ch"] = {"status": "nicht verwendet – Nutzungsbedingungen (Ziff. 7) verbieten Scraper/Bots"}
    log["Job-Room"] = {"status": "nicht verwendet – robots.txt sperrt /job-search/"}

    # Duplikate (gleicher Link) entfernen
    uniq = {}
    for j in jobs:
        uniq.setdefault(j["link"], j)
    jobs = list(uniq.values())

    print("→ Distanzen …")
    for j in jobs:
        cands = [j["ort"]] + re.split(r",|\boder\b|/|\bund\b", j["ort"]) + [
            re.sub(r"^(Primarstufe|Primarschule|Kreisschule|Regionalschule|Schule|Schulen)\s+", "", j["schulhaus"]).split("-")[0]]
        loc = geo.locate_any(cands, j["plz"], j["kanton"])
        if loc:
            j["distanz_km"] = km_to_basel(loc[0], loc[1])
            j["ort_geo"] = loc[2]
            j["_loc"] = loc
        else:
            j["hinweise"].append("Ort nicht gefunden")
    geo.save()

    print(f"→ ÖV-Reisezeiten ab Basel SBB (Stichtag {oev.tag}, ab 06:00) …")
    for j in jobs:
        loc = j.pop("_loc", None)
        if not loc:
            continue
        r = oev.reisezeit(j, loc)
        if r and r.get("min") is not None:
            j["oev_min"] = r["min"]
            j["oev_info"] = r["ziel"] + (" · Fussweg geschätzt" if r.get("fuss_geschaetzt") else "") + \
                (f" · {r['umstiege']}× umsteigen" if r.get("umstiege") else "")
    oev.save()
    geo.save()
    n_ok = sum(j["oev_min"] is not None for j in jobs)
    n_sh = sum(j["oev_info"].startswith("Schulhaus") for j in jobs)
    n_fs = sum("geschätzt" in j["oev_info"] for j in jobs)
    print(f"   ÖV-Zeit für {n_ok}/{len(jobs)} Stellen (Schulhaus gefunden: {n_sh}, Fussweg geschätzt: {n_fs})")
    for j in sorted(jobs, key=lambda x: x["distanz_km"] or 999)[:10] + [x for x in jobs if x["oev_info"].startswith("Schulhaus")]:
        print(f"   {j['ort']} / {j['schulhaus']}: {j['oev_min']} min – {j['oev_info']}")

    jobs.sort(key=lambda j: (j["distanz_km"] if j["distanz_km"] is not None else 9999, j["ort"]))
    band = [j for j in jobs if in_band(j)]
    write_csv(BASE_DIR / "ergebnisse_alle.csv", jobs)
    write_csv(BASE_DIR / "ergebnisse.csv", band)
    write_html(BASE_DIR / "ergebnisse.html", jobs, log)
    ui = CACHE_DIR / "oberflaeche.json.tmp"
    ui.write_text(json.dumps(html_payload(jobs, log), ensure_ascii=False), encoding="utf-8")
    ui.replace(CACHE_DIR / "oberflaeche.json")   # atomar, für app.py
    (BASE_DIR / "ergebnisse.json").write_text(json.dumps({"stand": datetime.now().isoformat(timespec="minutes"),
                                                          "quellen": log, "stellen": jobs}, ensure_ascii=False, indent=1),
                                              encoding="utf-8")
    print(f"\n{len(jobs)} Primar-Stellen gesamt, davon {len(band)} im Band {PENSUM_BAND[0]}–{PENSUM_BAND[1]} % "
          f"(inkl. unbekanntes Pensum).")
    for k in ("AG", "SO", "BS", "BL"):
        print(f"   {k}: {sum(j['kanton'] == k for j in band)} im Band / {sum(j['kanton'] == k for j in jobs)} gesamt")
    print(f"→ {BASE_DIR / 'ergebnisse.html'}")


if __name__ == "__main__":
    main()
