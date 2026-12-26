"""'The Elenium\\Book 1 - The Diamond Throne' with the tag title 'The Diamond Throne: The Elenium, Book 1': the series
is The Elenium - not 'Book', not 'The Diamond Throne: The Elenium' - and the title carries no number."""
from pathlib import Path

import pytest

from app.core.metadata import read_local, strip_tags
from app.core.models import Book, BookType, Metadata
from app.core.online import apply_candidate
from app.providers import Candidate
from app.readers.names import parse_name


@pytest.mark.parametrize("name, title, series, index", [
    ("Book 1 - The Diamond Throne", "The Diamond Throne", None, 1),
    ("Vol. 2 - The Ruby Knight", "The Ruby Knight", None, 2),
    ("Bok 3 - Emil", "Emil", None, 3),
    ("Book 2 (The Shining Ones)", "The Shining Ones", None, 2),
    ("Mistborn 3 - The Hero of Ages", "The Hero of Ages", "Mistborn", 3),
    ("Book of the New Sun 2 - The Claw", "The Claw", "Book of the New Sun", 2),
])
def test_a_word_that_only_counts_is_no_series(name, title, series, index):
    m = parse_name(name, BookType.AUDIO)
    assert (m.title, m.series, m.series_index) == (title, series, index)


def test_the_folder_above_is_the_series(tmp_path):
    folder = tmp_path / "David Eddings" / "The Elenium" / "Book 1 - The Diamond Throne"
    folder.mkdir(parents=True)
    (folder / "x.mp3").write_bytes(b"audio")
    book = Book(BookType.AUDIO, [folder / "x.mp3"], tmp_path, folder=folder)
    book.meta = Metadata(title="The Diamond Throne: The Elenium, Book 1", authors=["David Eddings"])
    book.sources = {"title": "tags", "authors": "tags"}
    read_local(book)
    assert (book.meta.title, book.meta.series, book.meta.series_index) == ("The Diamond Throne", "The Elenium", 1)


def test_the_shops_title_gets_no_volume_number_from_the_series():
    book = Book(BookType.AUDIO, [Path("x.mp3")], Path("."))
    book.meta = Metadata(title="The Diamond Throne: The Elenium, Book 1", authors=["David Eddings"])
    apply_candidate(book, Candidate(Metadata(title="The Diamond Throne", authors=["David Eddings"], series="The Elenium",
                                             series_index=1.0), "audible", ""))
    assert (book.meta.title, book.meta.series) == ("The Diamond Throne", "The Elenium")


def test_audibles_half_series_name_still_gets_the_whole_one():
    book = Book(BookType.AUDIO, [Path("x.mp3")], Path("."))
    half = "What Do You Mean I'm the Strongest?"
    book.meta = Metadata(title=f"I Parry Everything: {half}, Volume 1", authors=["Nabeshiki"], series=half, series_index=1.0)
    strip_tags(book)
    assert book.meta.series == f"I Parry Everything: {half}"
