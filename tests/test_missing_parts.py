"""Crossroads of Twilight without one file of its prologue: every chapter fits Audible's to the second, 39 minutes
before chapter 1 don't exist. And parts that are Audible's chapters keep their own starts."""
from pathlib import Path

import pytest

from app.core import m4b
from app.core.m4b import Chapter
from app.core.metadata import edit_book, update_status
from app.core.models import Book, BookType, Metadata, Status
from app.core.online import OnlineLookup
from app.core.parts import gap_note, match_parts, missing_parts


def _list(*rows):
    out, t = [], 0.0
    for title, minutes in rows:
        out.append(Chapter(t, t + minutes * 60, title))
        t += minutes * 60
    return out


CHAPTERS = [("1 Time to Be Gone", 42.0), ("2 Two Captains", 33.3), ("3 A Fan of Colors", 53.9), ("4 The Tale of a Doll", 33.9),
            ("5 The Forging of a Hammer", 49.1), ("6 The Scent of a Dream", 30.6), ("7 Blacksmith's Puzzle", 32.4)]
AUDIBLE = _list(("Opening Credits", 149.1), ("Prologue", 46.2), *CHAPTERS, ("Epilogue", 2.2))
OURS = [m * 60 for m in (37.6, 56.7, 62.3, *(m for _, m in CHAPTERS), 2.2)]


def test_the_missing_piece_of_the_prologue():
    gaps = missing_parts(OURS, AUDIBLE)
    assert [str(g) for g in gaps] == ["about 39 min before “1 Time to Be Gone”"]


def test_a_whole_chapter_and_a_piece_of_one():
    ours = [m * 60 for _, m in CHAPTERS]
    assert [str(g) for g in missing_parts(ours[:3] + ours[4:], _list(*CHAPTERS))] == ["about 34 min - “4 The Tale of a Doll”"]
    short = [*ours[:2], ours[2] - 900, *ours[3:]]
    assert [str(g) for g in missing_parts(short, _list(*CHAPTERS))] == ["about 15 min in “3 A Fan of Colors”"]


def test_credits_and_the_author_interview_are_not_missing():
    ours = [m * 60 for _, m in CHAPTERS]
    full = _list(("Opening Credits", 0.4), ("Epigraph", 4.0), *CHAPTERS, ("A Word with the Author", 6.3), ("End Credits", 0.4))
    assert missing_parts(ours, full) == []
    # 'The Great Hunt': the interview is inside Audible's last chapter
    assert missing_parts([*ours, 2.1 * 60], _list(*CHAPTERS, ("8 After", 8.4))) == []


def test_a_chapter_that_sits_in_another_part_is_not_missing():
    ours = [m * 60 for _, m in CHAPTERS]
    assert missing_parts([ours[0] + ours[3], *ours[1:3], *ours[4:]], _list(*CHAPTERS)) == []


def test_chapters_audible_has_twice_are_not_missing():
    """Ishura 5: 'Chapter 18' and 'Chapter 19', then both again - our file has them once, complete."""
    ours = [m * 60 for _, m in CHAPTERS]
    full = _list(*CHAPTERS, ("Chapter 18: The Eighth Match", 29.2), ("Chapter 19: The Bird", 38.1),
                 ("Chapter 18: The Eighth Match", 40.3), ("To all gathered..", 45.7), ("Chapter 19: The Bird", 15.1))
    assert missing_parts([*ours, 86.0 * 60, 15.1 * 60], full) == []
    assert [str(g) for g in missing_parts([*ours, 15.1 * 60], full)] == [
        "about 86 min - “Chapter 18: The Eighth Match”, “To all gathered..”"]


def test_marks_that_end_before_the_book_are_wrong_not_missing(monkeypatch):
    book = _book(1)
    ours = _list(*CHAPTERS[:5], CHAPTERS[6])  # one chapter forgotten: the list is 30.6 min too short
    total = sum(m for _, m in CHAPTERS) * 60
    monkeypatch.setattr(m4b, "duration", lambda f: total)
    monkeypatch.setattr(m4b, "chapters_in", lambda f: ours)
    monkeypatch.setattr(m4b, "audible_chapters", lambda http, asin: (_list(*CHAPTERS), total))
    lookup = OnlineLookup.__new__(OnlineLookup)
    lookup.chapters_http = None
    lookup.check_missing(book)
    assert book.gap == "its chapter marks look wrong: they end 31 min before the book does"
    assert book.status is Status.READY and book.gap in book.notes


def test_a_preview_of_the_next_book_is_not_missing():
    full = _list(*CHAPTERS, ("The Story Continues in Unbound", 32.0))
    assert missing_parts([m * 60 for _, m in CHAPTERS], full) == []
    full = _list(*CHAPTERS, ("The Story Continues in Unbound", 32.0), ("End Credits", 1.5))
    assert missing_parts([*(m * 60 for _, m in CHAPTERS), 90.0], full) == []


@pytest.mark.parametrize("ours", [
    [300.0] * 60,                                    # 5-minute tracks
    [m * 60 * 1.06 for _, m in CHAPTERS],            # another reader
    [m * 60 for _, m in CHAPTERS[:3]],               # too few to say
])
def test_nothing_is_said_when_the_parts_are_not_audibles_chapters(ours):
    assert match_parts(ours, AUDIBLE) is None and missing_parts(ours, AUDIBLE) == []


def _book(n):
    book = Book(BookType.AUDIO, [Path(f"in/b/{i:02}.mp3") for i in range(n)], Path("in"), folder=Path("in/b"))
    book.meta = Metadata(title="Crossroads of Twilight", authors=["Robert Jordan"], asin="B0036N9G8K")
    book.sources = {"title": "audible", "authors": "audible"}
    update_status(book)
    return book


def test_the_chapters_start_where_the_files_do(monkeypatch):
    """Without the interview the runtimes still agree (0.4 %) - Audible's list used to be stretched over the book."""
    full = _list(("Opening Credits", 0.4), *CHAPTERS, ("Interview with the Author", 1.0))
    lengths = [CHAPTERS[0][1] * 60 + 24, *(m * 60 for _, m in CHAPTERS[1:])]
    book = _book(len(lengths))
    monkeypatch.setattr(m4b, "duration", lambda f: lengths[book.files.index(f)])
    monkeypatch.setattr(m4b, "audible_chapters", lambda http, asin: (full, full[-1].end))
    monkeypatch.setattr(m4b, "read_tags", lambda f: {})
    chapters, source, total = m4b.plan_chapters(book, book.files, object())
    assert source == "files" and [c.start for c in chapters] == [sum(lengths[:i]) for i in range(len(lengths))]
    assert chapters[1].title == "2 Two Captains" and chapters[-1].end == total  # nameless files: Audible's names


def test_named_chapters_keep_their_number(monkeypatch):
    titles = ["Chapter 1: Seeds of Shadow", "Chapter 2: Whirlpools", "Chapter 3: Reflection"]
    monkeypatch.setattr(m4b, "read_tags", lambda f: {"title": titles[int(f.stem)]})
    assert [c.title for c in m4b.chapters_from_files([Path(f"{i}.mp3") for i in range(3)], [1.0] * 3)] == titles


def _checked(monkeypatch, lengths):
    book = _book(len(lengths))
    monkeypatch.setattr(m4b, "duration", lambda f: lengths[book.files.index(f)])
    monkeypatch.setattr(m4b, "audible_chapters", lambda http, asin: (AUDIBLE, AUDIBLE[-1].end))
    lookup = OnlineLookup.__new__(OnlineLookup)
    lookup.chapters_http = None
    lookup.check_missing(book)
    return book


def test_a_big_gap_keeps_the_book_on_check_until_you_looked(monkeypatch):
    book = _checked(monkeypatch, OURS)
    assert book.status is Status.CHECK and any("about 39 min before" in n for n in book.notes)
    edit_book(book, title="Crossroads of Twilight")
    assert book.status is Status.READY and sum("seems to be missing" in n for n in book.notes) == 1


def test_a_small_gap_is_only_a_note_and_a_whole_book_has_none(monkeypatch):
    small = [*OURS[:3], OURS[3] - 240, *OURS[4:]]
    small[2] += 38.7 * 60
    book = _checked(monkeypatch, small)
    assert book.status is Status.READY and "about 4 min" in book.gap
    whole = [*OURS[:2], OURS[2] + 38.7 * 60, *OURS[3:]]
    assert _checked(monkeypatch, whole).gap == "" == gap_note([])


def test_after_the_lookup_an_incomplete_book_is_unticked(monkeypatch):
    """It was ticked as 'ready' after the scan; the lookup found the hole: Sort must not take it."""
    from types import SimpleNamespace as NS
    from app.ui.main_window import MainWindow
    whole, short = _book(2), _book(2)
    said = []
    model = NS(books=[whole, short], done=set(), checked={whole, short}, state=lambda b: b.status.value, refresh=lambda: None)

    def run(books, **_):
        short.gap, short.big_gap = gap_note(missing_parts(OURS, AUDIBLE)), True
        update_status(short)

    me = NS(model=model, lookup=NS(run=run), folders=NS(library_roots=lambda: []), _replan=lambda: None,
            _update_counts=lambda: None, _show_current=lambda: None, _run=lambda fn, done, label: done(fn(NS(cancelled=lambda: False))),
            statusBar=lambda: NS(showMessage=lambda text, ms: said.append(text)))
    MainWindow.lookup_online(me)
    assert model.checked == {whole}
    assert said == ["Incomplete, so unticked: Crossroads of Twilight (about 39 min before “1 Time to Be Gone”)"]
