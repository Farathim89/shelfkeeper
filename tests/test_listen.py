"""The narrator from the book's own opening words (core.listen)."""
import hashlib
import io
from pathlib import Path

import pytest

from app.config import Folders
from app.core import listen, m4b
from app.core.models import Book, BookType, Metadata
from app.core.online import OnlineLookup
from app.providers import Candidate


@pytest.mark.parametrize("text, names", [
    ("Domes of Fire. By David Eddings. All Rights Reserved. Narrated by Eric Sandwald. This book", ["Eric Sandwald"]),
    ("in Spokane, Washington, this is Cameron Byerly reading Book One of the Belgariad", ["Cameron Byerly"]),
    ("Book 6 by Moto Nakanishi performed. by Paul Date. Meiji Arc.", ["Paul Date"]),
    ("Cover art by Shirabi. Red by Susie Young, Stephen Fu, and Mary-Anne O'Neil. Chapter 1", ["Susie Young", "Stephen Fu", "Mary-Anne O'Neil"]),
    ("published by Random House Audio, read by Jim Dale with a full cast", ["Jim Dale"]),
    ("read for you by J. Michael Tatum. Prologue", ["J. Michael Tatum"]),
    ("Your narrator is Hal Tenney.", ["Hal Tenney"]),
    ("Prologue read by the author. Chapter 1", ["Neil Gaiman"]),
    ("Performed by Matthew Bridges Prolog The Never-Ending Banquet", ["Matthew Bridges"]),
    ("Performed by Cliff Kirk There's always something", ["Cliff Kirk"]),
    ("Narrated by John Beryl, Hal Tenney was unavailable to continue narration of this series.", ["John Beryl"]),
    # not a credit
    ("a long book, read by candlelight in the old house", []),
    ("Performed by Random House Audio Studios.", []),
    ("He was reading by The Old Oak when Alice came", []),
    ("This is Audible. The King of the Murgos", []),
])
def test_names_said(text, names):
    assert listen.names_said(text, ["Neil Gaiman"])[0] == names


KNOWN = ["Cameron Beierle", "Erin Rieman", "Sura Siu", "Erica Mendez", "Eric Sandvold", "Eric Michael Summerer", "Jim Dale"]


@pytest.mark.parametrize("heard, real", [
    ("Cameron Byerly", "Cameron Beierle"), ("Aaron Reiman", "Erin Rieman"), ("Sara Sue", "Sura Siu"),
    ("Eric Amandas", "Erica Mendez"), ("Eric Sandwald", "Eric Sandvold"), ("jim dale", "Jim Dale"),
    ("John Smith", None), ("Eric Summers", None)])
def test_a_misheard_name_is_the_known_narrator(heard, real):
    assert listen.spelled(heard, KNOWN) == real


def test_two_that_sound_alike_are_not_guessed():
    assert listen.spelled("Erik Marten", ["Eric Martin", "Erica Martin"]) is None


def test_the_ending_is_heard_when_the_opening_says_nothing(monkeypatch):
    asked = []

    def words(ffmpeg, audio, seconds=0, from_end=False):
        asked.append((audio.name, from_end))
        return "This has been X, narrated by Jim Dale." if from_end else "Chapter 1. It was dark."
    monkeypatch.setattr(listen, "transcribe", words)
    h = listen.heard_narrators("ff", [Path("1.mp3"), Path("2.mp3")], [], KNOWN)
    assert (h.names, h.sure, asked) == (["Jim Dale"], True, [("1.mp3", False), ("2.mp3", True)])


def test_a_known_name_ends_where_it_ends(monkeypatch):
    monkeypatch.setattr(listen, "transcribe", lambda *a, **k: "Performed by Jim Dale Rain fell on the town")
    h = listen.heard_narrators("ff", [Path("1.mp3")], [], KNOWN)
    assert h.names == ["Jim Dale"] and h.sure


def test_a_shops_spelling_wins_and_an_unknown_name_is_not_sure(monkeypatch):
    monkeypatch.setattr(listen, "transcribe", lambda *a, **k: "Narrated by Mara Jayde and Sara Sue.")
    h = listen.heard_narrators("ff", [Path("1.mp3")], [], KNOWN, lambda n: "Sara Sue" if n == "Sara Sue" else None)
    assert h.names == ["Mara Jayde", "Sara Sue"] and not h.sure


def _lookup(tmp_path, monkeypatch, said, on=True):
    lk = OnlineLookup(Folders(state=tmp_path, use_storytel=False, listen_narrators=on))
    other = Candidate(Metadata(title="Other", authors=["David Eddings"], narrators=["Cameron Beierle"]), "audible")
    monkeypatch.setattr(lk.audible, "search", lambda **k: [other] if "author" in k else [])
    monkeypatch.setattr(m4b, "ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(listen, "model_ready", lambda: True)
    monkeypatch.setattr(listen, "can_listen", lambda f: True)
    monkeypatch.setattr(listen, "transcribe", lambda *a, **k: said)
    return lk


def _book(**k):
    return Book(type=BookType.AUDIO, source_root=Path("."), files=[Path("a.m4b")], meta=Metadata(title="Pawn", authors=["David Eddings"], **k))


def test_the_lookup_listens_when_no_shop_knows(tmp_path, monkeypatch):
    lk = _lookup(tmp_path, monkeypatch, "this is Cameron Byerly reading Pawn")
    b = _book()
    lk.fill_narrators(b)
    assert b.meta.narrators == ["Cameron Beierle"] and b.sources["narrators"] == "heard"
    assert any("'Cameron Byerly' - taken as Cameron Beierle" in n for n in b.notes)


def test_it_never_listens_when_off_known_or_swedish(tmp_path, monkeypatch):
    b = _book()
    _lookup(tmp_path, monkeypatch, "Narrated by Jim Dale.", on=False).fill_narrators(b)
    assert not b.meta.narrators and any("not listed" in n for n in b.notes)
    lk = _lookup(tmp_path, monkeypatch, "Narrated by Jim Dale.")
    b = _book(narrators=["Hal Tenney"])
    lk.fill_narrators(b)
    assert b.meta.narrators == ["Hal Tenney"]
    b = _book(language="Swedish")
    lk.fill_narrators(b)
    assert not b.meta.narrators


def test_the_setting_is_saved_and_its_model_offered_once(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication, QMessageBox
    from app.ui import dialogs, main_window
    QApplication.instance() or QApplication([])
    folders = Folders(state=tmp_path)
    monkeypatch.setattr(dialogs, "save_folders", lambda f: None)
    dlg = dialogs.SettingsDialog(folders)
    assert not dlg.listen.isChecked()
    dlg.listen.setChecked(True)
    dlg.create.setChecked(False)
    dlg._save()
    assert folders.listen_narrators
    ran, asked = [], []
    win = type("W", (), {"folders": folders, "_run": lambda self, *a: ran.append(a[-1]),
                        "_can_listen": main_window.MainWindow._can_listen})()
    monkeypatch.setattr(main_window.m4b, "ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: asked.append(a[2]) or QMessageBox.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: asked.append(a[2]))
    monkeypatch.setattr(listen, "model_ready", lambda: False)
    monkeypatch.setattr(listen, "can_listen", lambda f: False)
    main_window.MainWindow._speech_ready(win)
    assert "full build" in asked.pop() and not ran
    monkeypatch.setattr(listen, "can_listen", lambda f: True)
    main_window.MainWindow._speech_ready(win)
    assert "148 MB" in asked.pop() and len(ran) == 1
    monkeypatch.setattr(listen, "model_ready", lambda: True)
    main_window.MainWindow._speech_ready(win)
    assert not asked and len(ran) == 1


@pytest.mark.parametrize("good", [True, False])
def test_a_model_with_another_checksum_is_not_kept(tmp_path, monkeypatch, good):
    data = b"model"
    monkeypatch.setattr(listen, "SPEECH_DIR", tmp_path / "speech")
    monkeypatch.setattr(listen, "MODEL_SHA256", hashlib.sha256(data if good else b"x").hexdigest())

    class Answer(io.BytesIO):
        headers = {"Content-Length": "5"}
    monkeypatch.setattr(listen.urllib.request, "urlopen", lambda *a, **k: Answer(data))
    if good:
        assert listen.download_model().read_bytes() == data and listen.model_ready()
    else:
        with pytest.raises(OSError, match="checksum"):
            listen.download_model()
        assert not list((tmp_path / "speech").iterdir())
