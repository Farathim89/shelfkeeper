"""An old release with the group's name in the tags ('NYC.HarDCorE', 'no Title'), read by someone else than Audible's
new recordings: the author, series and titles are right, and no wrong narrator is put in."""
from pathlib import Path

from mutagen.id3 import ID3, TALB, TCOM, TIT2, TPE1, TPE2

from app.core import online
from app.core.models import Book, BookType, Metadata
from app.providers import Candidate
from app.readers.audio import read_audiobook


def _mp3(path: Path, **tags) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    t = ID3()
    for frame in (TIT2, TPE1, TPE2, TALB, TCOM):
        if frame.__name__ in tags:
            t.add(frame(encoding=3, text=tags[frame.__name__]))
    t.save(path)
    return path


RIPPER = {"TPE2": "NYC.HarDCorE", "TCOM": "NYC.HarDCorE"}


def test_the_release_group_is_neither_author_nor_narrator(tmp_path):
    root = tmp_path / "David Eddings" / "The Tamuli"
    m = read_audiobook([_mp3(root / "a" / "1.mp3", TIT2="Domes of Fire", TPE1="Eddings, David", **RIPPER)])
    assert (m.authors, m.narrators, m.title) == (["David Eddings"], [], "Domes of Fire")
    m = read_audiobook([_mp3(root / "b" / "1.mp3", TIT2="no Title", TPE1="no Artist", **RIPPER)])
    assert (m.authors, m.narrators, m.title) == ([], [], None)  # the folders say it


def test_an_author_who_is_also_the_composer_stays(tmp_path):
    m = read_audiobook([_mp3(tmp_path / "x" / "1.mp3", TIT2="The Martian", TPE1="R. C. Bray", TPE2="Andy Weir", TCOM="Andy Weir")])
    assert m.authors == ["Andy Weir"]


def test_the_album_of_a_later_file_when_the_first_has_none(tmp_path):
    files = [_mp3(tmp_path / f"{n}.mp3", TIT2="no Title") for n in (1, 2)] + \
        [_mp3(tmp_path / "3.mp3", TALB="Polgara The Sorceress", TPE1="David Eddings")]
    assert read_audiobook(files).title == "Polgara The Sorceress"


def _book(folder: Path, title: str, index: float, theirs_min: float, **kw) -> Book:
    b = Book(BookType.AUDIO, [folder / title / "1.mp3"], folder, folder=folder / title)
    b.meta = Metadata(title=title, authors=["David Eddings"], **kw)
    b.candidates = [Candidate(Metadata(title=title, authors=["David Eddings", "Leigh Eddings"], series="The Belgariad",
                                       series_index=index, narrators=["Brian Wiggins"]), "audible", length=theirs_min * 60)]
    return b


def test_another_recording_still_tells_the_series(tmp_path):
    b = _book(tmp_path, "Castle of Wizardry", 4.0, 784)
    online._series_of_other_edition(b)
    assert (b.meta.series, b.meta.series_index, b.meta.narrators) == ("The Belgariad", 4.0, [])


def test_one_release_has_one_reader(tmp_path, monkeypatch):
    ours = {"Pawn of Prophecy": 627, "Magician's Gambit": 696, "Castle of Wizardry": 857}
    monkeypatch.setattr(online, "book_length", lambda b: ours[b.meta.title] * 60.0)

    def books(pawn_theirs):
        s = {"series": "The Belgariad"}
        pawn = _book(tmp_path, "Pawn of Prophecy", 1.0, pawn_theirs, narrators=["Brian Wiggins"], asin="B0D8XMMWLF", **s)
        pawn.sources = {"narrators": "audible", "asin": "audible"}
        return pawn, [pawn, _book(tmp_path, "Magician's Gambit", 3.0, 666, **s), _book(tmp_path, "Castle of Wizardry", 4.0, 784, **s)]
    pawn, all_books = books(614)  # 2 % off, its neighbours 4 and 9 %
    online._one_reader_per_release(all_books)
    assert pawn.meta.narrators == [] and pawn.meta.asin is None
    pawn, all_books = books(627)  # spot on: it is that recording
    online._one_reader_per_release(all_books)
    assert pawn.meta.narrators == ["Brian Wiggins"] and pawn.meta.asin


def test_parts_of_different_quality_join_at_the_best_one(monkeypatch):
    from app.core import m4b
    rates = {"1.mp3": (11025, 16000), "2.mp3": (22050, 32000), "3.mp3": (11025, 16000)}
    monkeypatch.setattr(m4b, "_info", lambda f, name: rates[f.name][name == "bitrate"])
    files = [Path(n) for n in rates]
    assert m4b._mixed_rate(files) == ["-ar", "22050"] and m4b.pick_bitrate(files) == "32k"
    assert m4b._mixed_rate(files[:1]) == []  # all alike: ffmpeg keeps it
    rates.update({f"{n}.mp3": (44100, 48000) for n in range(1, 20)} | {"20.mp3": (44100, 128000)})
    assert m4b.pick_bitrate([Path(n) for n in rates]) == "48k"  # Polgara: one odd part of 20


def test_chapter_names_from_wrong_or_empty_title_tags(tmp_path):
    from app.core import m4b
    from app.core.m4b import chapters_from_files

    def names(folder, titles, stem="{n:02} of 04"):
        files = [_mp3(tmp_path / folder / f"{stem.format(n=n)}.mp3", TIT2=t) for n, t in enumerate(titles, 1)]
        return [c.title for c in chapters_from_files(files, [60.0] * len(files))]
    counted = ["Chapter 1", "Chapter 2", "Chapter 3", "Chapter 4"]
    assert names("a", ["07 of 11", "01 of 11", "02 of 11", "10 of 11"]) == counted  # numbered wrong
    assert names("b", ["Malloreon 5"] * 4, "{n:02} Malloreon 5") == counted
    assert names("c", ["Domes of Fire"] * 4, "Eddings,_David_-_Domes_of_Fire_-_{n:02}_of_12") == counted
    assert names("f", ["01", "02", "03", "04"], "David Eddings - Belgarath {n:02}#04") == counted
    assert names("d", ["Prologue", "The Inn", "The Road", "Epilogue"]) == ["Prologue", "The Inn", "The Road", "Epilogue"]
    assert m4b._in_order(["Chapter 3", "Chapter 4", "Chapter 7"]) == ["Chapter 3", "Chapter 4", "Chapter 7"]


def test_the_author_of_your_folder_stays_first():
    for apply in (online.apply_fill, online.apply_candidate):
        b = Book(BookType.AUDIO, [Path("x.mp3")], Path("."))
        b.meta = Metadata(title="Polgara the Sorceress", authors=["David Eddings"])
        b.sources = {"title": "tags", "authors": "folder"}
        apply(b, Candidate(Metadata(title="Polgara the Sorceress", authors=["Leigh Eddings", "David Eddings"]), "itunes"))
        assert b.meta.authors == ["David Eddings", "Leigh Eddings"]
