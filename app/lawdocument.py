"""Gesetze aus den XML-Dateien von gesetze-im-internet.de (GII) lesen, in SQLite ablegen und wiederfinden."""
import io
import json
import re
import sqlite3
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from .lawmerger.lawtext import Unresolved, order, scope, subsections

DATABASE = Path(__file__).resolve().parent.parent / "data" / "gesetze.sqlite3"
SCHEMA = """
CREATE TABLE IF NOT EXISTS laws (id TEXT PRIMARY KEY, abbreviation TEXT, official TEXT, short TEXT, title TEXT, state TEXT, built TEXT);
CREATE TABLE IF NOT EXISTS norms (id INTEGER PRIMARY KEY, law TEXT REFERENCES laws(id), key TEXT, label TEXT, title TEXT, content TEXT, path TEXT);
CREATE INDEX IF NOT EXISTS norms_by_key ON norms(law, key);
CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(title, content, tokenize = 'trigram');
"""


class Norm(NamedTuple):
    label: str  # '§ 1', 'Art 229 § 6', 'Anlage 1'
    title: str
    content: str  # Absätze und Aufzählungsglieder stehen am Zeilenanfang, so erwartet es lawmerger
    path: list  # Gliederung darüber: ['Buch 1 Allgemeiner Teil', 'Abschnitt 1 Personen']


class Law(NamedTuple):
    id: str  # BJNR-Nummer
    abbreviation: str
    official: str  # amtliche Abkürzung, 'UWG' statt 'UWG 2004'
    short: str
    title: str
    state: str  # 'Zuletzt geändert durch ...'
    built: str  # Datum der GII-Datei
    norms: list


# --- XML lesen

# Redaktionelle Zusätze von GII, kein Gesetzestext
SKIPPED = {"noindex", "kommentar", "FnR", "FnArea"}
SCRIPTS = {"SUP": str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹"), "SUB": str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")}
BREAK = "\v"


def squeeze(text):
    return " ".join(text.split())


def raw(element):
    """Text mit BREAK vor allem, was am Zeilenanfang stehen muss"""
    # <SUP class="Rec"> nummeriert im EStG die Sätze und gehört nicht zum Wortlaut.
    if element.tag in SKIPPED or element.tag == "SUP" and element.get("class") == "Rec":
        return ""
    if element.tag in ("IMG", "FILE"):
        return " [Abbildung] "
    if element.tag == "BR":
        return BREAK
    if element.tag == "row":
        return BREAK + " | ".join(squeeze(raw(cell)) for cell in element)
    text = (element.text or "") + "".join(raw(child) + (child.tail or "") for child in element)
    if element.tag in SCRIPTS:
        return text.translate(SCRIPTS[element.tag])
    if element.tag == "DT":
        return f"{BREAK}{squeeze(text)} "
    if element.tag == "LA":
        # Zeilenumbrüche in einem Glied sind nur Satz, außer vor einer Untergliederung.
        return text if element.find(".//DL") is not None else squeeze(text) + " "
    return f"{BREAK}{text}{BREAK}" if element.tag in ("P", "DL", "table", "Title") else text


def plain(element):
    return "" if element is None else "\n".join(filter(None, map(squeeze, raw(element).split(BREAK))))


def parse_law(data):
    """Liest eine GII-XML-Datei (DTD gii-norm)."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise ValueError(f"kein gültiges XML ({e})") from None
    norms = root.findall("norm")
    if not norms or not squeeze(norms[0].findtext("metadaten/jurabk") or ""):
        raise ValueError("keine Gesetzesdatei von gesetze-im-internet.de")
    head = norms[0].find("metadaten")
    text = lambda tag: squeeze(head.findtext(tag) or "")
    result, divisions = [], []
    for norm in norms[1:]:
        meta = norm.find("metadaten")
        label, title = squeeze(meta.findtext("enbez") or ""), plain(meta.find("titel"))
        unit = meta.find("gliederungseinheit")
        if unit is not None:
            code, name, heading = (squeeze(unit.findtext(tag) or "") for tag in ("gliederungskennzahl", "gliederungsbez", "gliederungstitel"))
            if re.match(r"Art\b", name):
                # Einführungsgesetze führen Artikel als Gliederung, darunter wieder Paragraphen.
                label = f"{name} {label}".strip()
                title = title or heading
            elif not label:
                divisions = [d for d in divisions if len(d[0]) < len(code) and code.startswith(d[0])]
                divisions.append((code, f"{name} {heading}".strip()))
                continue
        if label and label != "Inhaltsübersicht":
            result.append(Norm(re.sub(r"^\(XXXX\)\s*", "", label), squeeze(title), plain(norm.find("textdaten/text/Content")),
                               [name for _, name in divisions]))
    if not result:
        raise ValueError("enthält keine Paragraphen oder Artikel")
    state = "; ".join(squeeze(s.findtext("standkommentar") or "").rstrip(";") for s in head.findall("standangabe"))
    built = re.sub(r"^(\d{4})(\d\d)(\d\d).*", r"\1-\2-\3", root.get("builddate") or norms[0].get("builddate") or "")
    return Law(norms[0].get("doknr") or text("jurabk"), text("jurabk"), text("amtabk"), text("kurzue"), text("langue"), state, built, result)


def unzip(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = [name for name in archive.namelist() if name.lower().endswith(".xml")]
            if len(names) != 1:
                raise ValueError(f"das Archiv enthält {len(names)} XML-Dateien statt einer")
            return archive.read(names[0])
    except zipfile.BadZipFile:
        raise ValueError("kein gültiges ZIP-Archiv") from None


def download(name):
    slug = name.strip().lower().replace(" ", "_")
    if not re.fullmatch(r"[\w.-]+", slug, re.A):
        raise ValueError("weder eine vorhandene Datei noch eine Abkürzung wie „bgb“")
    try:
        with urllib.request.urlopen(f"https://www.gesetze-im-internet.de/{slug}/xml.zip", timeout=60) as response:
            return unzip(response.read())
    except urllib.error.HTTPError as e:
        raise ValueError(f"gibt es auf gesetze-im-internet.de nicht unter „{slug}“ (HTTP {e.code})") from None
    except OSError as e:
        raise ValueError(f"Download fehlgeschlagen ({e})") from None


def load(source):
    """Quelle -> [(Name, Funktion, die das XML liefert)]. Quelle ist eine Datei, ein Ordner oder eine GII-Abkürzung."""
    path = Path(source).expanduser()
    if path.is_dir():
        files = sorted(p for p in path.iterdir() if p.suffix.lower() in (".xml", ".zip"))
        if not files:
            raise ValueError("der Ordner enthält keine XML- oder ZIP-Dateien")
        return [(str(file), lambda file=file: read_file(file)) for file in files]
    if path.is_file():
        return [(str(path), lambda: read_file(path))]
    if path.suffix.lower() in (".xml", ".zip") or "/" in str(source):
        raise ValueError("Datei nicht gefunden")
    return [(str(source), lambda: download(str(source)))]


def read_file(path):
    data = path.read_bytes()
    return unzip(data) if path.suffix.lower() == ".zip" else data


# --- Datenbank

@contextmanager
def connect():
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DATABASE)
    try:
        db.row_factory = sqlite3.Row
        db.executescript(SCHEMA)
        with db:
            yield db
    finally:
        db.close()


def norm_key(label):
    """'§ 1a' -> '§1a', 'Artikel 229 § 6' -> 'art229§6'"""
    return re.sub(r"\s+", "", re.sub(r"\bart(?:ikel\b|\b\.?)", "art", label.lower()))


def store(law):
    """Ersetzt eine schon vorhandene Fassung desselben Gesetzes."""
    with connect() as db:
        db.execute("DELETE FROM search WHERE rowid IN (SELECT id FROM norms WHERE law = ?)", (law.id,))
        db.execute("DELETE FROM norms WHERE law = ?", (law.id,))
        db.execute("INSERT OR REPLACE INTO laws VALUES (?, ?, ?, ?, ?, ?, ?)", law[:-1])
        for n in law.norms:
            row = db.execute("INSERT INTO norms (law, key, label, title, content, path) VALUES (?, ?, ?, ?, ?, ?)",
                             (law.id, norm_key(n.label), n.label, n.title, n.content, json.dumps(n.path, ensure_ascii=False)))
            db.execute("INSERT INTO search (rowid, title, content) VALUES (?, ?, ?)", (row.lastrowid, n.title, n.content))


def laws(db):
    return db.execute("SELECT *, (SELECT count(*) FROM norms WHERE law = laws.id) AS norms FROM laws ORDER BY abbreviation COLLATE NOCASE").fetchall()


def names(law):
    """Alle Schreibweisen, unter denen ein Gesetz gefunden wird"""
    abbreviation = law["abbreviation"]
    result = [abbreviation, law["official"], law["short"], law["title"], re.sub(r"\s+\d{4}$", "", abbreviation)]
    # GII führt das EGBGB als BGBEG.
    result += [f"EG{name[:-2]}" for name in result[:2] if len(name) > 2 and name.endswith("EG")]
    return {re.sub(r"\s+", "", name).lower() for name in result if name}


def find_law(db, name):
    wanted, available = re.sub(r"\s+", "", name).lower(), laws(db)
    hits = [law for law in available if wanted in names(law)]
    exact = [law for law in hits if law["abbreviation"].replace(" ", "").lower() == wanted]
    if len(exact or hits) == 1:
        return (exact or hits)[0]
    if hits:
        raise ValueError(f"„{name}“ ist mehrdeutig: {', '.join(law['abbreviation'] for law in hits)}")
    known = ", ".join(law["abbreviation"] for law in available[:50]) + (" …" if len(available) > 50 else "")
    raise ValueError(f"„{name}“ ist nicht importiert. Vorhanden: {known or 'noch kein Gesetz'}. Import: gesetz-mcp import <Abkürzung>")


def norms_of(db, law):
    return db.execute("SELECT * FROM norms WHERE law = ? ORDER BY id", (law["id"],)).fetchall()


def find_norm(db, law, label):
    key = norm_key(label)
    if hit := db.execute("SELECT * FROM norms WHERE law = ? AND key = ? ORDER BY id", (law["id"], key)).fetchone():
        return hit
    # Weggefallenes steht gesammelt da: „§§ 3 bis 6“
    number = re.fullmatch(r"(§|art)(\d+[a-z]?)", key)
    for norm in norms_of(db, law) if number else ():
        span = re.fullmatch(r"(§|art)§?(\d+[a-z]?)(?:bis|und|u\.)(\d+[a-z]?)", norm["key"])
        if span and span[1] == number[1] and order(span[2]) <= order(number[2]) <= order(span[3]):
            return norm
    raise ValueError(f"{label} gibt es in {law['abbreviation']} nicht")


# --- Fundstellen

NORM = (r"(?:§+\s*\d+[a-z]*|Art(?:ikel\b|\b\.?)\s*\d+[a-z]*(?:\s*§\s*\d+[a-z]*)?"
        r"|(?:Anlage|Anhang)(?:\s+(?:\d+[a-z]*|[IVX]+|EV)\b)?|Präambel|Eingangsformel)")
STEPS = (
    ("Absatz", r"Abs(?:atz\b|\b\.?)"),
    ("Satz", r"(?:Satz\b|S\.)"),
    ("Nummer", r"(?:Nummer\b|Nr\b\.?)"),
    ("Doppelbuchstabe", r"(?:Doppelbuchst(?:abe\b|\b\.?)|DBuchst\b\.?)"),
    ("Buchstabe", r"(?:Buchst(?:abe\b|\b\.?)|lit\b\.?)"),
)


def parse_citation(citation):
    """'§ 5 Abs. 1 lit. a BUrlG' -> ('§ 5', 'Absatz 1 Buchstabe a', 'BUrlG')"""
    norm = re.match(rf"\s*({NORM})", citation, re.I)
    if not norm:
        raise ValueError("Die Fundstelle muss mit §, Art, Anlage oder Anhang beginnen, zum Beispiel „§ 5 Abs. 1 Satz 1 BUrlG“")
    rest, selector = citation[norm.end():], []
    while True:
        for name, pattern in STEPS:
            if step := re.match(rf"[\s,]*{pattern}\s*(\d+[a-z]?|[a-z]{{1,2}})\b\)?", rest, re.I):
                selector.append(f"{name} {step[1].lower()}")
                rest = rest[step.end():]
                break
        else:
            break
    if re.match(r"[\s,]*(?:bis|und|oder|Halbsatz|HS|ff?|Abs|Satz|Nr|\d)\b", rest, re.I):
        raise ValueError("Bitte genau eine Stelle nennen, vom Paragraphen bis höchstens zum Doppelbuchstaben, danach das Gesetz")
    law = re.sub(r"^[\s,]*(?:(?:des|der)\s+)?", "", rest).strip()
    if not law:
        raise ValueError("Das Gesetz fehlt, zum Beispiel „§ 5 BUrlG“")
    return squeeze(norm[1]), " ".join(selector), law


def passage(content, selector):
    """Wortlaut der Stelle; Unresolved, wenn es sie nicht eindeutig gibt"""
    if (absatz := re.match(r"Absatz (\w+)", selector)) and not subsections(content):
        if absatz[1] != "1":
            raise Unresolved(f"Absatz {absatz[1]} gibt es nicht")
        selector = selector[absatz.end():].strip()
    ranges, exact = scope(content, selector)
    if not exact:
        raise Unresolved("diese Untergliederung gibt es dort nicht oder nicht eindeutig")
    return "\n".join(content[a:b] for a, b in ranges)
