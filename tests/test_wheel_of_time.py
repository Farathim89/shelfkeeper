"""A whole series whose album tags count ('01 - The Eye of the World', 'Book Seven: A Crown of Swords'), with the
prologue sorted after the last chapter and one file numbered wrong."""
from pathlib import Path

import pytest

from app.core import online
from app.core.m4b import reading_order
from app.core.metadata import read_local
from app.core.models import Book, BookType, Metadata
from app.core.online import apply_candidate
from app.providers import Candidate
from app.providers.match import rank
from app.readers.names import number_off_title


@pytest.mark.parametrize("title, folder, expected", [
    ("01 - The Eye of the World", None, ("The Eye of the World", 1)),
    ("Book 2 - The Great Hunt", None, ("The Great Hunt", 2)),
    ("Book Seven: A Crown of Swords", None, ("A Crown of Swords", 7)),
    ("10 - Crossroads of Twilight", ("Crossroads of Twilight", 10), ("Crossroads of Twilight", 10)),
    ("10 - Crossroads of Twilight", None, None),
    ("1984 - The Year", None, None),
    ("11/22/63", None, None),
    ("2001: A Space Odyssey", None, None),
    ("7th Time Loop", None, None),
    ("Book 3", None, None),
    ("The Path of Daggers", None, None),
])
def test_the_number_in_front_of_the_title(title, folder, expected):
    name = Metadata(title=folder[0], series_index=float(folder[1])) if folder else None
    assert number_off_title(title, name) == expected


def test_a_counting_album_tag_gives_title_and_number(tmp_path):
    folder = tmp_path / "Wheel of Time" / "02 - The Great Hunt"
    folder.mkdir(parents=True)
    files = [folder / f"{i:02}.mp3" for i in (1, 2)]
    for f in files:
        f.write_bytes(b"audio")
    book = Book(BookType.AUDIO, files, tmp_path, folder=folder)
    book.meta = Metadata(title="Book 2 - The Great Hunt", authors=["Robert Jordan"])
    book.sources = {"title": "tags", "authors": "tags"}
    read_local(book)
    assert (book.meta.title, book.meta.series_index) == ("The Great Hunt", 2)


def _cand(title, index, readers, length=0.0, asin=""):
    return Candidate(Metadata(title=title, authors=["Robert Jordan"], series="The Wheel of Time", series_index=index,
                              narrators=readers, asin=asin), "audible", "", length=length)


def test_a_missing_article_is_the_same_book_and_ours_stays():
    book = Book(BookType.AUDIO, [Path("x.mp3")], Path("."))
    book.meta = Metadata(title="The Path of Daggers", authors=["Robert Jordan"], series_index=8.0)
    best = rank(book, [_cand("Path of Daggers", 8.0, ["Michael Kramer"])])[0]
    assert best.confident
    apply_candidate(book, best)
    assert book.meta.title == "The Path of Daggers"
    book.meta = Metadata(title="The Stand", authors=["Robert Jordan"])
    assert not rank(book, [_cand("Stand", None, [])])[0].confident


KRAMER, PIKE = ["Michael Kramer", "Kate Reading"], ["Rosamund Pike"]


def _volumes(count=3):
    vols = []
    for i in range(1, count + 1):
        b = Book(BookType.AUDIO, [Path(f"in/wot/{i}/x.mp3")], Path("in"), folder=Path(f"in/wot/{i}"))
        c = _cand(f"Title {i}", float(i), KRAMER, asin=f"K{i}")
        c.confident = True
        b.candidates = [c]
        apply_candidate(b, c)
        vols.append(b)
    return vols


def test_same_length_twice_takes_the_reader_of_the_other_volumes():
    vols = _volumes()
    pike, kramer = _cand("The Shadow Rising", 4.0, PIKE, asin="P4"), _cand("The Shadow Rising", 4.0, KRAMER, asin="K4")
    pike.confident = kramer.confident = True
    b = Book(BookType.AUDIO, [Path("in/wot/4/x.mp3")], Path("in"), folder=Path("in/wot/4"))
    b.candidates = [pike, kramer]
    apply_candidate(b, pike)
    online._reader_of_the_neighbours([*vols, b])
    assert (b.meta.narrators, b.meta.asin) == (KRAMER, "K4")


def test_another_reader_without_a_rival_recording_stays():
    vols = _volumes()
    pike = _cand("The Shadow Rising", 4.0, PIKE, asin="P4")
    pike.confident = True
    b = Book(BookType.AUDIO, [Path("in/wot/4/x.mp3")], Path("in"), folder=Path("in/wot/4"))
    b.candidates = [pike]
    apply_candidate(b, pike)
    online._reader_of_the_neighbours([*vols, b])
    assert b.meta.narrators == PIKE


def _order(*names):
    return [f.stem for f in reading_order([Path("book") / f"{n}.mp3" for n in names])]


def test_the_prologue_comes_first_and_the_epilogue_last():
    assert _order("Chapter 01 - High", "Chapter 02 - Butcher", "Epilogue - Old", "Prologue - L (Part 1)", "Prologue - L (Part 2)") \
        == ["Prologue - L (Part 1)", "Prologue - L (Part 2)", "Chapter 01 - High", "Chapter 02 - Butcher", "Epilogue - Old"]


def test_a_chapter_numbered_wrong_goes_where_it_belongs():
    names = ["01 Prologue_ F", "02 Chapter 1_ W", "03 Chapter 2_ S", "03 Chapter 4_ T", "04 Chapter 3_ N"]
    assert _order(*names) == [names[0], names[1], names[2], names[4], names[3]]


@pytest.mark.parametrize("names", [
    ("01 Chapter 7", "02 Chapter 1", "03 Chapter 2"),                    # the files count themselves: they decide
    ("Chapter 01", "Chapter 02", "Interlude 1", "Prologue"),             # an interlude: no telling where
    ("Chapter 01", "Chapter 03", "Prologue"),                            # one is missing
    ("Chapter 01 a", "Chapter 01 b", "Chapter 02", "Prologue"),          # two books in one?
    ("Part 1", "Part 2", "Part 3"),
])
def test_anything_unsure_keeps_its_order(names):
    assert _order(*names) == list(names)
