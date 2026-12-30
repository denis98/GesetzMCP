"""Tests ohne Internet: python -m unittest"""
import asyncio
import io
import tempfile
import unittest
import urllib.error
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from app import lawdocument, main
from app.lawmerger.lawtext import sentences

FIXTURES = Path(__file__).parent / "fixtures"
BURLG, EGBGB = FIXTURES / "burlg.xml", FIXTURES / "egbgb.xml"


def zipped(*files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for file in files:
            archive.write(file, file.name)
    return buffer.getvalue()


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        patcher = patch.object(lawdocument, "DATABASE", self.folder / "data" / "test.sqlite3")
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_import(self, *sources, config=None):
        self.out, self.err = io.StringIO(), io.StringIO()
        with redirect_stdout(self.out), redirect_stderr(self.err):
            return main.run_import(list(sources), config or self.folder / "gesetze.toml")


class ImportTest(Case):
    def test_file_zip_and_folder(self):
        (self.folder / "burlg.zip").write_bytes(zipped(BURLG))
        for source in (BURLG, self.folder / "burlg.zip", FIXTURES):
            self.assertEqual(self.run_import(str(source)), 0, self.err.getvalue())
        # Mehrfach importiert, aber nur einmal vorhanden
        with lawdocument.connect() as db:
            self.assertEqual([law["norms"] for law in lawdocument.laws(db)], [7, 18])
            self.assertEqual(db.execute("SELECT count(*) FROM search").fetchone()[0], 25)

    def test_config(self):
        (self.folder / "xml").mkdir()
        (self.folder / "xml" / "burlg.xml").write_bytes(BURLG.read_bytes())
        config = self.folder / "gesetze.toml"
        config.write_text('quellen = ["xml/burlg.xml"]', encoding="utf-8")
        self.assertEqual(self.run_import(config=config), 0, self.err.getvalue())
        self.assertIn("BUrlG", main.law_list())
        for broken in ("quellen = 1", "quellen = [", "", "quellen = []"):
            config.write_text(broken, encoding="utf-8")
            with self.assertRaises(SystemExit):
                self.run_import(config=config)

    def test_download(self):
        with patch("urllib.request.urlopen", return_value=io.BytesIO(zipped(BURLG))) as urlopen:
            self.assertEqual(self.run_import("BUrlG"), 0, self.err.getvalue())
        self.assertEqual(urlopen.call_args[0][0], "https://www.gesetze-im-internet.de/burlg/xml.zip")

    def test_one_failure_does_not_stop_the_rest(self):
        (self.folder / "kaputt.xml").write_text("<dokumente>")
        (self.folder / "urteil.xml").write_text("<dokument/>")
        (self.folder / "zwei.zip").write_bytes(zipped(BURLG, EGBGB))
        missing = urllib.error.HTTPError("", 404, "Not Found", {}, None)
        with patch("urllib.request.urlopen", side_effect=missing):
            failed = self.run_import(*(str(self.folder / name) for name in ("kaputt.xml", "urteil.xml", "zwei.zip", "fehlt.xml")),
                                     "gibtsnicht", "../boese", str(BURLG))
        self.assertEqual(failed, 6, self.err.getvalue())
        self.assertIn("BUrlG", main.law_list())


class ToolTest(Case):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.run_import(str(FIXTURES)), 0)

    def test_cite(self):
        for citation, start in (
            ("§ 1 BUrlG", "Jeder Arbeitnehmer hat"),
            ("§ 1 Abs. 1 Satz 1 BUrlG", "Jeder Arbeitnehmer hat"),
            ("§ 5 Abs. 1 lit. b Bundesurlaubsgesetz", "b) wenn er vor erfüllter Wartezeit"),
            ("§ 7 Absatz 3 Satz 2 BUrlG", "Eine Übertragung des Urlaubs"),
            ("Art. 229 § 6 Abs. 1 EGBGB", "(1) Die Vorschriften über die Verjährung"),
            ("Artikel 30 BGBEG", "(weggefallen)"),
        ):
            self.assertTrue(main.law_cite(citation).split("\n")[1].startswith(start), main.law_cite(citation))
        self.assertIn("20.4.2013", main.law_cite("§ 1 BUrlG"))

    def test_cite_never_guesses(self):
        for citation in ("§ 1 Abs. 2 BUrlG", "§ 5 Abs. 1 Nr. 1 BUrlG", "§ 7 Satz 1 BUrlG"):
            self.assertIn("nicht gefunden", main.law_cite(citation))
        for citation in ("§ 99 BUrlG", "§ 1", "§ 1 bis 3 BUrlG", "§ 1 XYZ", "Hallo", "§ 1 Satz 1 Halbsatz 2 BUrlG"):
            with self.assertRaises(ValueError, msg=citation):
                main.law_cite(citation)

    def test_toc(self):
        self.assertIn("\n§ 5 Teilurlaub\n", main.law_toc("BUrlG"))
        self.assertIn("Erster Teil Allgemeine Vorschriften\n  Erstes Kapitel Inkrafttreten\n    Art 1\n", main.law_toc("EGBGB"))
        with patch.object(main, "LONG", 1):
            self.assertIn("Erstes Kapitel Inkrafttreten (Art 1 – ", main.law_toc("EGBGB"))
            self.assertIn("    Art 7a Geschlechtszugehörigkeit", main.law_toc("EGBGB", "inkrafttreten"))

    def test_search(self):
        self.assertTrue(main.law_search("teilurlaub").startswith("§ 5 BUrlG"))
        self.assertIn("Erholungsurlaub", main.law_search("urlaub anspruch", "BUrlG"))
        self.assertIn("Keine Treffer", main.law_search("Verjährung", "BUrlG"))
        self.assertIn("Keine Treffer", main.law_search('Quatsch" OR "'))
        with self.assertRaises(ValueError):
            main.law_search("§ 5")

    def test_merge(self):
        merged = main.law_merge("BUrlG", """Artikel 1
Änderung des Bundesurlaubsgesetzes
Das Bundesurlaubsgesetz wird wie folgt geändert:
1. In § 3 Absatz 1 wird die Angabe „24“ durch die Angabe „30“ ersetzt.
2. § 14 wird aufgehoben.
3. Nach § 15a wird folgender § 15b eingefügt:
„§ 15b
Evaluierung
Dieses Gesetz wird evaluiert.“""")
        self.assertNotIn("Nicht sicher eingearbeitet", merged)
        for expected in ("mindestens 30 Werktage", "§ 14\n(weggefallen)", "§ 15b Evaluierung\nDieses Gesetz wird evaluiert."):
            self.assertIn(expected, merged)
        self.assertNotIn("Teilurlaub", merged)  # nur geänderte Paragraphen
        self.assertIn("24 Werktage", main.law_cite("§ 3 BUrlG"))  # nichts gespeichert

    def test_merge_reports_problems(self):
        self.assertIn("Nicht sicher eingearbeitet", main.law_merge("BUrlG", "§ 99 wird aufgehoben."))
        article = "Artikel {}\nÄnderung\n§ 1 wird aufgehoben.\n"
        with self.assertRaisesRegex(ValueError, "nur den Artikel"):
            main.law_merge("BUrlG", article.format(1) + article.format(2))
        with self.assertRaisesRegex(ValueError, "keine Paragraphen"):
            with patch.object(main, "norms_of", return_value=[]):
                main.law_merge("BUrlG", "§ 1 wird aufgehoben.")

    def test_server_offers_the_tools(self):
        tools = asyncio.run(main.server.list_tools())
        self.assertEqual({tool.name for tool in tools}, {"law_list", "law_toc", "law_cite", "law_search", "law_merge"})


class TextTest(unittest.TestCase):
    def test_sentences(self):
        for expected in (
            ["Es gilt § 3 i. V. m. § 4 des Gesetzes.", "Satz zwei."],
            ["Wer das 67. Lebensjahr vollendet, gilt als alt.", "Satz zwei."],
            ["Es gilt die Regel des 2. Abschnitts.", "Satz zwei."],
            ["Es gilt Satz 2.", "Dies ist neu."],
            # Sätze in einem Aufzählungsglied zählen nicht zum Absatz.
            ["Es gilt:\n1. Eins. Dies ist neu. Und das.\n2. Zwei:\na) A.\nb) B.\nDas gehört zu 2.\n3. Drei.", "Satz zwei:\n1. Wieder eins.", "Satz drei."],
        ):
            text = "\n".join(expected) if "\n" in expected[0] else " ".join(expected)
            self.assertEqual([text[slice(*s)] for s in sentences(text, 0, len(text))], expected)

    def test_editorial_additions_are_no_law(self):
        law = lawdocument.parse_law("""<dokumente builddate="20260102000000"><norm doknr="X"><metadaten><jurabk>XG</jurabk></metadaten></norm>
            <norm><metadaten><enbez>§ 1</enbez></metadaten><textdaten><text><Content><P>(1) <SUP class="Rec">1</SUP>Erster
            <DL><DT>1.</DT><DD><LA>10<SUP>2</SUP> m,</LA></DD></DL>Rest.<FnR ID="1"/></P><noindex>Hinweis</noindex></Content></text></textdaten></norm></dokumente>""")
        self.assertEqual(law.norms[0].content, "(1) Erster\n1. 10² m,\nRest.")
        self.assertEqual(law.built, "2026-01-02")


if __name__ == "__main__":
    unittest.main()
