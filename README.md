# GesetzMCP
MCP-Server to integrate German laws in LLM-Workflows.

Der Server gibt Sprachmodellen den exakten Wortlaut deutscher Gesetze, statt sie aus dem Gedächtnis zitieren zu lassen. Quelle sind die
XML-Dateien von [gesetze-im-internet.de](https://www.gesetze-im-internet.de) (GII). Er selbst braucht kein Sprachmodell und keinen API-Key.

## Tools

| Tool | Zweck |
| --- | --- |
| `law_list` | Importierte Gesetze mit Stand |
| `law_toc` | Gliederung eines Gesetzes, bei langen Gesetzen abschnittsweise |
| `law_cite` | Wortlaut einer Fundstelle bis zum Doppelbuchstaben: `§ 5 Abs. 1 Buchst. a BUrlG` |
| `law_search` | Volltextsuche, auch nach Wortteilen |
| `law_merge` | Arbeitet ein Änderungsgesetz ein und meldet, was nicht eindeutig ist. Speichert nichts |

## Einrichten

Braucht Python 3.12 und [uv](https://docs.astral.sh/uv/).

```bash
uv run gesetz-mcp import bgb burlg
```

In Claude Desktop (`claude_desktop_config.json`) oder einem anderen MCP-Client:

```json
{
  "mcpServers": {
    "gesetze": {
      "command": "uv",
      "args": ["--directory", "/pfad/zu/GesetzMCP", "run", "gesetz-mcp"]
    }
  }
}
```

## Gesetze importieren

Eine Quelle ist eine Abkürzung wie in der Adresse `gesetze-im-internet.de/<abkürzung>/`, eine XML- oder ZIP-Datei von GII oder ein Ordner damit.

```bash
uv run gesetz-mcp import bgb ~/Downloads/xml.zip xml/
```

Oder die Quellen in `gesetze.toml` eintragen (Vorlage: `gesetze.example.toml`) und ohne Angabe importieren:

```bash
uv run gesetz-mcp import
```

Ein erneuter Import ersetzt die vorhandene Fassung. Die Datenbank liegt in `data/gesetze.sqlite3`.

## Grenzen

- Die Fassung ist so aktuell wie der letzte Import. Jede Antwort nennt den Stand.
- Sätze sind im XML nicht ausgezeichnet, `law_cite` zählt sie nach Regeln. Am EStG, das seine Sätze nummeriert, stimmt die Zahl in 664 von 674
  geprüften Absätzen. Abweichungen gibt es vor allem bei Tabellen und mehreren Sätzen im letzten Aufzählungsglied.
- `law_merge` kann nur Gesetze mit Paragraphen, nicht Grundgesetz und EGBGB.
- Bilder und PDF-Anlagen erscheinen als `[Abbildung]`.

## Entwickeln

```bash
uv run python -m unittest
```

`app/lawmerger/` stammt aus [LawMerger](https://github.com/denis98/LawMerger), ohne die Teile mit Sprachmodell.
