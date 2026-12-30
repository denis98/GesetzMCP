"""Arbeitet einzelne Änderungsbefehle in einen Paragraphen ein (aus graph.py des LawMergers)."""
import re
from typing import Literal

from pydantic import BaseModel, Field

from .lawtext import (
    ENUM, Unresolved, find, insert, is_unit, numbering_ok, order, paragraph_key, quote, renumber, replace, scope,
    sentences, split_heading, subsections,
)


class Instruction(BaseModel):
    law: str = Field(description="Name des betroffenen Gesetzes")
    paragraph: str = Field(description="Nur der betroffene Paragraph, ohne Absatz. Beispiel: '§ 1'")
    selector: str = Field(default="", description="Stelle im Paragraphen, z.B. 'Absatz 1 Satz 2', 'nach Absatz 1 Satz 1', 'am Ende von Absatz 3'. Leer, wenn der ganze Paragraph gemeint ist.")
    operation: Literal["change", "drop", "insert"]
    oldvalue: str = Field(default="", description="Wörter, die ersetzt oder gestrichen werden oder nach denen eingefügt wird. Leer, wenn die ganze Stelle neu gefasst oder aufgehoben wird.")
    newvalue: str = Field(default="", description="Neuer Text im vollen Wortlaut")
    each: bool = Field(default=False, description="true nur, wenn das Änderungsgesetz hier 'jeweils' sagt")
    title: str = Field(default="", description="Neue Überschrift des Paragraphen, nur wenn das Änderungsgesetz sie nennt")


OPERATIONS = {"change": "Ändern", "drop": "Streichen", "insert": "Einfügen"}


class LawSection(BaseModel):
    law: str = Field(description="Name des Gesetzes")
    identifier: str = Field(description="Paragraph, z.B. '§ 1'")
    title: str = Field(default="", description="Überschrift des Paragraphen")
    content: str = Field(description="Inhalt des Paragraphen")
    above: str = Field(default="", description="Gliederungsüberschrift davor, z.B. 'Abschnitt 2'")


def no_model(*args):
    raise Unresolved("Die Stelle ist ohne Sprachmodell nicht eindeutig")


def target_spans(content: str, inst: Instruction, locate=no_model):
    """Stellen, die ersetzt oder gestrichen werden oder hinter denen eingefügt wird."""
    ranges, exact = scope(content, inst.selector)
    start, end = ranges[0][0], ranges[-1][1]
    if exact and re.fullmatch("[.,;:]", inst.oldvalue) and re.search(r"\bEnde\b", inst.selector):
        if content[end - 1] != inst.oldvalue:
            raise Unresolved(f"„{inst.oldvalue}“ steht nicht am Ende dieser Stelle")
        return [(end - 1, end)]
    if inst.oldvalue:
        if not inst.selector and len(subsections(content)) > 1:
            raise Unresolved("Der Absatz ist nicht angegeben")
        hits = [(a + x, a + y) for a, b in ranges for x, y in find(content[a:b], inst.oldvalue)]
        if not hits:
            raise Unresolved(f"„{inst.oldvalue}“ steht nicht an dieser Stelle")
        if len(hits) == 1 or exact and inst.each:
            return hits

        def inside(spans, before):
            result = []
            for a, b in spans:
                hits = find(content[a:b], inst.oldvalue)
                if len(hits) != 1:
                    raise Unresolved(f"„{inst.oldvalue}“ kommt im Ausschnitt {len(hits)}-mal vor: {content[a:b][:80]}")
                result.append((a + hits[0][0], a + hits[0][1]))
            if len(set(result)) > 1 and not inst.each:
                raise Unresolved(f"„{inst.oldvalue}“ kommt hier mehrfach vor, gemeint ist nur eine Stelle")
            return result

        return locate(content, inst, start, end, f"„{inst.oldvalue}“ ist an dieser Stelle gemeint. Gib für jedes gemeinte Vorkommen einen eigenen kurzen Ausschnitt an, der „{inst.oldvalue}“ genau einmal enthält.", inside)

    if exact:
        return ranges

    def whole(spans, before):
        if len(spans) != 1 or not is_unit(content, *spans[0]):
            raise Unresolved("Der Ausschnitt muss genau die vollständige Stelle sein")
        return spans

    return locate(content, inst, start, end, "Gib genau diese Stelle vollständig als einen Ausschnitt an.", whole)


def change(content: str, inst: Instruction, locate=no_model) -> str:
    if not inst.oldvalue and not inst.newvalue:
        if inst.title:
            return content
        raise Unresolved("Der neue Text fehlt")
    if not inst.oldvalue and not inst.selector:
        # Ein Paragraph mit nur einem gezählten Absatz kommt nicht vor, da fehlt im Befehl „Absatz 1“.
        if len(subsections(content)) > 1 and len(subsections(inst.newvalue)) == 1:
            raise Unresolved("Neu gefasst ist nur ein Absatz, der Befehl nennt aber den ganzen Paragraphen")
        return inst.newvalue
    if re.fullmatch(ENUM, inst.oldvalue) and re.fullmatch(ENUM, inst.newvalue):
        # Die Nummer im Selector ist hier die bisherige, gesucht wird nur im Absatz.
        absatz = re.match(r"Absatz\s+\d+[a-z]?", inst.selector) if not inst.oldvalue.startswith("(") else None
        (span,), _ = scope(content, absatz[0] if absatz else "")
        return renumber(content, *span, inst.oldvalue, inst.newvalue)
    spans, new = target_spans(content, inst, locate), inst.newvalue
    label = re.match(rf"{ENUM}\s", content[spans[0][0]:])
    if not inst.oldvalue and label and not re.match(ENUM, new):
        new = label[0] + new
    return replace(content, spans, new)


def drop(content: str, inst: Instruction, locate=no_model) -> str:
    if not inst.oldvalue:
        if not inst.selector:
            return "(weggefallen)"
        absatz = re.fullmatch(r"Absatz\s+(\d+[a-z]?)", inst.selector)
        if absatz:
            return replace(content, target_spans(content, inst, locate), f"({absatz[1]}) (weggefallen)")
    return replace(content, target_spans(content, inst, locate), "")


def insert_text(content: str, inst: Instruction, locate=no_model) -> str:
    new = inst.newvalue
    if not new:
        raise Unresolved("Der einzufügende Text fehlt")
    if re.fullmatch(r"\(\d+[a-z]?\)", new):
        return f"{new} {content}"
    number = re.match(r"\((\d+[a-z]?)\)\s", new)
    if number:
        parts = subsections(content)
        after = re.search(r"\bnach Absatz\s+(\d+[a-z]?)$", inst.selector)
        previous = [end for key, _, end in parts if after and key == after[1]][:1] or \
                   [end for key, _, end in parts if order(key) < order(number[1])]
        return insert(content, max(previous) if previous else 0 if parts else len(content), new)
    if inst.oldvalue:
        for _, end in sorted(target_spans(content, inst, locate), reverse=True):
            content = insert(content, end, new)
        return content
    in_front = re.match(r"vor\s", inst.selector, re.I)
    ranges, exact = scope(content, inst.selector[in_front.end():] if in_front else inst.selector)
    if exact and in_front:
        return insert(content, ranges[0][0], new)
    if exact and re.search(r"\bnach\b.*(?:Nummer|[Bb]uchstabe)\s+\w+$", inst.selector):
        if not re.match(rf"{ENUM}\s", new):
            raise Unresolved("Die Nummer fehlt im neuen Text")
        return insert(content, ranges[0][1], new)
    if exact:
        if not re.search(r"\bSatz|\bEnde\b", inst.selector):
            raise Unresolved("Die genaue Einfügestelle fehlt")
        last = sentences(content, *ranges[-1])[-1]
        return insert(content, last[1], new, after_list="\n" in content[slice(*last)])

    def position(spans, before):
        if len(spans) != 1:
            raise Unresolved("Es muss genau ein Ausschnitt sein")
        return insert(content, spans[0][0] if before else spans[0][1], new)

    return locate(content, inst, ranges[0][0], ranges[-1][1], f"Dort wird „{new}“ eingefügt. Gib als einen Ausschnitt die letzten fünf bis zehn Wörter unmittelbar vor der Einfügestelle an, samt Satzzeichen.", position)


def process(state: dict, edit) -> dict:
    """Arbeitet die nächste Änderung ein. Was nicht eindeutig geht, bleibt unverändert und kommt in problems."""
    inst, *rest = state.get("instructions")
    sections, problems = list(state.get("sections")), list(state.get("problems") or [])
    name = f"{OPERATIONS[inst.operation]} {inst.paragraph} {inst.selector}".strip()

    # Manche Modelle übernehmen die Anführungszeichen um das Zitat.
    texts = {field: re.sub(r"^„(.*)“[.,]?$", r"\1", getattr(inst, field).strip(), flags=re.S)
             for field in ("newvalue", "oldvalue", "title", "selector")}
    # Manche schreiben „§ 16 Absatz 1“ ins Feld für den Paragraphen, dann gehört der Absatz zur Stelle.
    absatz = re.match(r"\s*§\s*\d+[a-z]?\s+(Absatz\s+\d+[a-z]?.*)", inst.paragraph)
    if absatz and "Absatz" not in texts["selector"]:
        texts["selector"] = f"{absatz[1].strip()} {texts['selector']}".strip()
    if inst.operation == "insert":
        # "nach Satz 1" mit "Satz 1" als oldvalue meint die Stelle, nicht die Wörter. Zitierte Wörter stehen in Anführungszeichen.
        quoted = f"„{texts['oldvalue']}“" in state.get("amendments")
        if texts["oldvalue"] in texts["selector"] and (not quoted or re.match(r"(?:nach|vor)\s", texts["selector"], re.I)):
            texts["oldvalue"] = ""
        # „Nach § 1 wird folgender § 1a eingefügt“: Es zählt der Paragraph, der den neuen Text überschreibt.
        heading = re.match(r"§\s*\d+[a-z]?(?=\s*\n)", texts["newvalue"]) or re.match(r"§\s*\d+[a-z]?\b", texts["title"])
        if heading:
            inst = inst.model_copy(update={"paragraph": heading[0]})
            texts["selector"] = texts["oldvalue"] = ""
    key = paragraph_key(inst.paragraph)
    if not texts["selector"] and not texts["oldvalue"]:
        texts["title"], texts["newvalue"] = split_heading(key, texts["title"], texts["newvalue"])
    for field in ("newvalue", "title"):
        # Nummern wie "(1)" oder "3." und Satzzeichen ("durch ein Komma") ergeben sich aus dem Befehl, nicht aus einem Zitat.
        if texts[field] and not re.fullmatch(rf"{ENUM}|[.,;:]", texts[field]):
            wording = quote(state.get("amendments"), texts[field])
            if not wording:
                problems.append(f"Bitte prüfen, {name}: Der neue Text steht so nicht wörtlich im Änderungsgesetz.")
            # Zitate im Zitat stehen im Änderungsgesetz in halben Anführungszeichen.
            texts[field] = re.sub("‚([^‚‘]*)‘", r"„\1“", wording or texts[field])
    texts["oldvalue"] = re.sub("‚([^‚‘]*)‘", r"„\1“", texts["oldvalue"])
    inst = inst.model_copy(update=texts)

    index = next((i for i, s in enumerate(sections) if paragraph_key(s.identifier) == key), None)
    try:
        if index is not None:
            section = sections[index]
            repealed = inst.operation == "drop" and not inst.selector and not inst.oldvalue
            sections[index] = section.model_copy(update={
                "content": edit(section.content, inst),
                "title": "" if repealed else inst.title or section.title,
            })
        elif inst.operation == "insert" and re.fullmatch(r"\d+[a-z]?", key) and not inst.selector and inst.newvalue:
            index = sum(order(paragraph_key(s.identifier)) < order(key) for s in sections)
            sections.insert(index, LawSection(law=sections[0].law, identifier=f"§ {key}", title=inst.title, content=inst.newvalue))
        else:
            raise Unresolved("Den Paragraphen gibt es im Gesetzestext nicht")
    except Unresolved as e:
        problems.append(f"Nicht eingearbeitet, {name}: {e}")
    if not rest:
        problems += [f"Bitte prüfen, {s.identifier}: Die Absätze sind nicht fortlaufend nummeriert, vermutlich fehlt eine Änderung."
                     for s in sections if not numbering_ok(s.content)]
    return {"sections": sections, "instructions": rest, "problems": problems}


EDITS = {"change": change, "drop": drop, "insert": insert_text}
