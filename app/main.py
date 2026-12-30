"""MCP-Server für deutsche Gesetze und Import von gesetze-im-internet.de.

gesetz-mcp                      startet den Server (stdio)
gesetz-mcp import bgb x.xml     importiert Abkürzungen, XML- oder ZIP-Dateien und Ordner
gesetz-mcp import               importiert die Quellen aus gesetze.toml
"""
import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from . import lawdocument
from .lawdocument import connect, find_law, find_norm, norms_of, parse_citation, passage
from .lawmerger.edits import LawSection
from .lawmerger.lawtext import Unresolved, split_articles
from .lawmerger.rules import merge

CONFIG = Path(__file__).resolve().parent.parent / "gesetze.toml"
LONG = 150  # Ab so vielen Normen zeigt law_toc zuerst nur die Gliederung.

server = FastMCP("gesetz-mcp", instructions=(
    "Deutsche Gesetze im Wortlaut von gesetze-im-internet.de. Zitiere Normen nur nach law_cite, nie aus dem Gedächtnis, "
    "und nenne den Stand. law_search findet Normen, law_toc zeigt den Aufbau."))


def state(law):
    return f"Stand: {law['state'] or 'keine Angabe'} (GII-Datei vom {law['built'] or 'unbekannt'})"


@server.tool()
def law_list() -> str:
    """Listet alle importierten Gesetze mit Abkürzung, Titel, Umfang und Stand."""
    with connect() as db:
        rows = [f"{law['abbreviation']}: {law['short'] or law['title']}, {law['norms']} Normen. {state(law)}" for law in lawdocument.laws(db)]
    return "\n".join(rows) or "Noch kein Gesetz importiert. Import: gesetz-mcp import bgb"


@server.tool()
def law_toc(law: str, division: str = "") -> str:
    """Zeigt die Gliederung eines Gesetzes. Bei langen Gesetzen erscheinen zunächst nur Abschnitte mit ihrem Paragraphenbereich.

    law: Abkürzung oder Name, z.B. 'BGB'.
    division: Teil einer Gliederungsüberschrift, z.B. 'Mietvertrag'. Zeigt alle Normen darunter.
    """
    with connect() as db:
        found = find_law(db, law)
        norms = [(norm, json.loads(norm["path"])) for norm in norms_of(db, found)]
    if division:
        norms = [(norm, path) for norm, path in norms if any(division.lower() in name.lower() for name in path)]
        if not norms:
            raise ValueError(f"Keine Gliederungsüberschrift in {found['abbreviation']} enthält „{division}“")
    detailed = bool(division) or len(norms) <= LONG or not any(path for _, path in norms)
    lines, current = [f"{found['abbreviation']}: {found['title']}", state(found), ""], []
    for n, (norm, path) in enumerate(norms):
        same = next((i for i, (a, b) in enumerate(zip(current, path)) if a != b), min(len(current), len(path)))
        for depth in range(same, len(path)):
            inside = [m["label"] for m, other in norms[n:] if other[:depth + 1] == path[:depth + 1]]
            span = "" if detailed else f" ({inside[0]}{f' – {inside[-1]}' if len(inside) > 1 else ''})"
            lines.append("  " * depth + path[depth] + span)
        current = path
        if detailed or not path:
            lines.append("  " * len(path) + f"{norm['label']} {norm['title']}".strip())
    return "\n".join(lines)


@server.tool()
def law_cite(citation: str) -> str:
    """Liefert den exakten Wortlaut einer Fundstelle, vom ganzen Paragraphen bis zum Doppelbuchstaben.

    citation: eine Stelle mit Gesetz, z.B. '§ 5 BUrlG', '§ 5 Abs. 1 Buchst. a BUrlG', '§ 2 Abs. 1 Satz 2 Nr. 3 NachwG', 'Art. 3 Abs. 1 GG', 'Art. 229 § 6 EGBGB'.
    """
    label, selector, name = parse_citation(citation)
    with connect() as db:
        law = find_law(db, name)
        norm = find_norm(db, law, label)
    heading = lambda place: f"{place} {law['abbreviation']}" + (f" – {norm['title']}" if norm["title"] else "")
    content = norm["content"] or "(weggefallen)"
    try:
        text = passage(content, selector) if selector else content
    except Unresolved as e:
        return f"{selector} nicht gefunden: {e}. Hier die ganze Norm:\n\n{heading(norm['label'])}\n{content}\n\n{state(law)}"
    return f"{heading(f'{norm['label']} {selector}'.strip())}\n{text}\n\n{state(law)}"


@server.tool()
def law_search(query: str, law: str = "", limit: int = 10) -> str:
    """Volltextsuche in Überschriften und Wortlaut. Findet auch Wortteile ('urlaub' findet 'Erholungsurlaub'), aber keine Synonyme.

    query: ein oder mehrere Wörter in Grundform. Findet keine Norm alle Wörter, genügt eines.
    law: nur in diesem Gesetz suchen, z.B. 'BGB'.
    limit: höchstens so viele Treffer (1 bis 50).
    """
    # Der Trigramm-Index kennt nichts Kürzeres als drei Zeichen.
    words = [word for word in re.findall(r"\w+", query) if len(word) > 2]
    if not words:
        raise ValueError("Bitte mindestens ein Wort mit drei Buchstaben angeben. Einzelne Paragraphen liefert law_cite.")
    with connect() as db:
        only = find_law(db, law)["id"] if law else None
        for joined in (" AND ", " OR "):
            rows = db.execute(
                "SELECT norms.*, laws.abbreviation FROM search JOIN norms ON norms.id = search.rowid JOIN laws ON laws.id = norms.law "
                "WHERE search MATCH ? AND (? IS NULL OR laws.id = ?) ORDER BY bm25(search, 5, 1) LIMIT ?",
                (joined.join(f'"{word}"' for word in words), only, only, max(1, min(limit, 50)))).fetchall()
            if rows:
                break
    result = []
    for row in rows:
        text = " ".join(row["content"].split())
        hit = re.search("|".join(map(re.escape, words)), text, re.I)
        start = max(0, hit.start() - 100) if hit else 0
        result.append(f"{row['label']} {row['abbreviation']} {row['title']}".strip() +
                      f"\n{'… ' * (start > 0)}{text[start:start + 300]}{' …' * (len(text) > start + 300)}")
    return "\n\n".join(result) or f"Keine Treffer für „{query}“."


def sections_of(db, law):
    """Geltende Paragraphen; Weggefallenes fehlt, damit seine Nummer neu vergeben werden kann."""
    sections = [LawSection(law=law["abbreviation"], identifier=norm["label"], title=norm["title"], content=norm["content"])
                for norm in norms_of(db, law) if re.fullmatch(r"§ \d+[a-z]?", norm["label"]) and norm["content"].strip("- ")]
    if not sections:
        raise ValueError(f"{law['abbreviation']} hat keine Paragraphen. Gesetze mit Artikeln lassen sich nur lesen.")
    return sections


@server.tool()
def law_merge(law: str, amendment: str) -> str:
    """Arbeitet ein Änderungsgesetz nach festen Regeln in ein importiertes Gesetz ein und liefert die geänderten Paragraphen.

    Es wird nichts gespeichert. Was nicht eindeutig ist, bleibt unverändert und steht am Anfang unter 'Nicht sicher eingearbeitet'. Gib diese Hinweise immer weiter.
    law: Abkürzung oder Name des geänderten Gesetzes.
    amendment: Wortlaut des Änderungsgesetzes mit den ursprünglichen Zeilenumbrüchen und „Anführungszeichen“, nur der Artikel zu diesem Gesetz.
    """
    if len(articles := split_articles(amendment)) > 1:
        raise ValueError(f"Bitte nur den Artikel übergeben, der dieses Gesetz ändert. Gefunden: {'; '.join(title for title, _ in articles)}")
    with connect() as db:
        found = find_law(db, law)
        old = sections_of(db, found)
    new, problems = merge(old, amendment)
    before = {s.identifier: s for s in old}
    changed = [s for s in new if s != before.get(s.identifier)]
    if not changed and not problems:
        problems = ["Im Text wurde kein Änderungsbefehl gefunden."]
    parts = [f"{found['abbreviation']}, {state(found)}"]
    if problems:
        parts.append("Nicht sicher eingearbeitet:\n" + "\n".join(f"- {problem}" for problem in problems))
    parts += [f"{s.identifier} {s.title}".strip() + f"\n{s.content}" for s in changed]
    return "\n\n".join(parts if changed else parts + ["Kein Paragraph wurde geändert."])


def run_import(sources, config):
    """Importiert alle Quellen, auch wenn einzelne scheitern. Liefert die Zahl der Fehler."""
    if not sources:
        try:
            settings = tomllib.loads(config.read_text(encoding="utf-8"))
        except FileNotFoundError:
            sys.exit(f"Keine Quelle angegeben und {config} gibt es nicht. Vorlage: gesetze.example.toml")
        except tomllib.TOMLDecodeError as e:
            sys.exit(f"{config} ist kein gültiges TOML: {e}")
        sources = settings.get("quellen")
        if not isinstance(sources, list) or not sources or not all(isinstance(s, str) for s in sources):
            sys.exit(f'{config} braucht eine Liste, zum Beispiel: quellen = ["bgb", "xml/burlg.xml"]')
        # Pfade in der Config gelten relativ zur Config.
        sources = [str(config.parent / s) if (config.parent / Path(s).expanduser()).exists() else s for s in sources]
    failed = 0
    for source in sources:
        try:
            files = lawdocument.load(source)
        except ValueError as e:
            files = [(source, e)]
        for name, read in files:
            try:
                if isinstance(read, ValueError):
                    raise read
                law = lawdocument.parse_law(read())
                lawdocument.store(law)
                print(f"{law.abbreviation}: {len(law.norms)} Normen importiert ({name})")
            except (ValueError, OSError) as e:
                failed += 1
                print(f"Fehler bei {name}: {e}", file=sys.stderr)
    return failed


def main(argv=None):
    parser = argparse.ArgumentParser(prog="gesetz-mcp", description="MCP-Server für deutsche Gesetze. Ohne Befehl startet der Server.")
    command = parser.add_subparsers(dest="command").add_parser("import", help="Gesetze von gesetze-im-internet.de (GII) importieren")
    command.add_argument("sources", nargs="*", metavar="quelle", help="Abkürzung (bgb), XML- oder ZIP-Datei oder Ordner; ohne Angabe gilt die Config")
    command.add_argument("--config", type=Path, default=CONFIG, help="TOML-Datei mit quellen = [...] (Standard: gesetze.toml im Projekt)")
    args = parser.parse_args(argv)
    if args.command == "import":
        sys.exit(1 if run_import(args.sources, args.config) else 0)
    server.run()


if __name__ == "__main__":
    main()
