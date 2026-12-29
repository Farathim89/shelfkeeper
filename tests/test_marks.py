"""Chapter marks: is a mark where its chapter starts, and where does the chapter really start?"""
import json
import subprocess
from pathlib import Path

import pytest
from mutagen.mp4 import MP4, MP4Cover

from app.config import Folders
from app.core import m4b, marks
from app.core.abs_chapters import find_item, tell_abs
from app.core.history import list_runs, undo
from app.core.library import LibraryEditor
from app.core.m4b import Chapter

needs_ffmpeg = pytest.mark.skipif(not m4b.ffmpeg(), reason="needs ffmpeg")


@pytest.mark.parametrize("title, said, same", [
    ("Chapter 20", "Chapter twenty-one. The", False),
    ("Chapter 21: Oak", "Chapter twenty-one. The", True),
    ("Chapter 23", "CHAPTER XXIII It's been", True),
    ("Chapter 2", "Chapter 20 Sparhawk", False),
    ("Chapter 1", "Chapter eleven. It", False),
    ("Chapter 6", "Chapter sixteen", False),
    ("Chapter Ten", "Part 2 Krellos Chapter 10 Lord", True),
    ("Chapter 104", "Chapter one hundred and four", True),
    ("Sansa", "Sansa. Far across", True),
    ("Sansa", "The morning her", False),
    ("Jon", "John. The ground", True),
    ("Arya", "When Arya saw", False),
    ("The Doom of Valyria", "The doom of Valeria. With the", True),
    ("Prologue", "", False),
    ("Sansa", "Sansa felt her cheeks", False),
    ("Sansa", "Sansa's hands", False),
    ("Sansa", "Sansa Far across", True),
    ("1 Time to Be Gone", "Chapter 1. Time to be gone.", True),
    ("2 Two Captains", "Chapter 1. Time to be gone.", False),
    ("13 Reasons", "Thirteen reasons. It", False),
    ("4 The Tale of a Doll", "The tale of a doll. Harid", True),
    ("07", "Chapter seven. It", True),
    ("Falling Ever Deeper Part 6 Chapter 2", "Falling ever deeper. Part 6. Chapter 2. The", True),
    ("Part 5 Chapter 3", "The Hanged Man. Part 5, Chapter 2. Saryana", False),
])
def test_a_title_read_out_is_recognised(title, said, same):
    assert marks.reads_title(title, said) is same


def _book(starts, titles, total):
    return [Chapter(s, e, t) for s, e, t in zip(starts, [*starts[1:], total], titles)]


def _listener(real):
    """hear() for a book whose chapters are read out at these times; anything else is story."""
    def hear(t, seconds):
        return next((f"{title}. It was" for at, title in real if t - 1 <= at <= t + seconds - 2), "and so they went on")
    return hear


def test_marks_that_slipped_are_found_and_right_ones_stay():
    titles = ["Opening Credits", *(f"Chapter {n}" for n in range(1, 9)), "End Credits"]
    real = [0, 30, 1000, 2000, 3000, 4040, 5040, 6040, 7040, 8000]
    old = [0, 30, 1000, 2000, 3000, 4000, 5000, 6000, 7000, 7960]  # 40 s are missing from the list after chapter 4
    pauses = [(t - 2, t + 0.3) for t in real[1:]] + [(t, t + 1.0) for t in range(100, 8000, 90)]
    found = marks.find_marks(_book(old, titles, 8020), pauses, 8020, _listener(list(zip(real[:-1], titles[:-1]))))
    assert not found.problem
    assert [round(m.new) for m in found.marks] == real
    assert [m.title for m in found.moved] == ["Chapter 5", "Chapter 6", "Chapter 7", "Chapter 8", "End Credits"]
    assert not found.marks[-1].heard  # nobody reads 'End Credits' out: the pause its neighbours point to
    assert found.chapters(8020)[-1].end == 8020


def test_a_title_in_one_breath_with_a_part_announcement_starts_before_it():
    titles = [f"Chapter {n}" for n in range(1, 7)]
    real = [0, 1000, 2000, 3040, 4040, 5040]
    pauses = [(t - 2, t + 0.3) for t in real if t != 3040] + [(3008, 3010.5)]  # 'This is part two..., read by... Chapter 4'
    found = marks.find_marks(_book([0, 1000, 2000, 3000, 4000, 5000], titles, 6000), pauses, 6000,
                             _listener(list(zip(real, titles))))
    assert [round(m.new) for m in found.marks] == [0, 1000, 2000, 3010, 4040, 5040]
    pauses[-1] = (3018, 3019)  # only a breath in the story before it: the mark goes where the title is read out
    found = marks.find_marks(_book([0, 1000, 2000, 3000, 4000, 5000], titles, 6000), pauses, 6000,
                             _listener(list(zip(real, titles))))
    assert abs(found.marks[3].new - 3040) <= 2


def test_nothing_is_proposed_when_the_titles_are_not_read_out():
    titles = [f"Chapter {n}" for n in range(1, 9)]
    starts = [n * 1000 for n in range(8)]
    found = marks.find_marks(_book(starts, titles, 8000), [(t - 2, t) for t in starts[1:]], 8000, lambda t, s: "It was dark")
    assert not found.marks and "only 0 of its 7 chapter titles were heard" in found.problem


def test_marks_far_from_every_chapter_are_found_through_the_longest_pauses():
    titles = [f"{n} The Road" for n in range(1, 21)]
    real = [n * 1000 for n in range(20)]
    old = [0, *(n * 600 for n in range(1, 20))]
    pauses = [(t - 2.5, t + 0.3) for t in real[1:]] + [(t, t + 1.4) for t in range(100, 20000, 230)]
    spoken = [(t, f"Chapter {n}. The Road") for n, t in enumerate(real, 1)]
    found = marks.find_marks(_book(old, titles, 20000), pauses, 20000, _listener(spoken))
    assert not found.problem and [round(m.new) for m in found.marks] == real


def test_one_title_nobody_reads_out_is_a_guess_and_the_rest_still_counts():
    titles = ["Opening", "Prologue", *(f"Chapter {n}" for n in range(1, 9))]
    old = [0, 60, 500, 1500, 2500, 3500, 4500, 5500, 6500, 7500]
    real = [0, 60, 900, 1900, 2900, 3900, 4900, 5900, 6900, 7900]
    pauses = [(t - 2.5, t + 0.3) for t in real[1:]]
    spoken = [(t, title) for t, title in zip(real, titles) if title.startswith("Chapter")]
    found = marks.find_marks(_book(old, titles, 8500), pauses, 8500, _listener(spoken))
    assert [round(m.new) for m in found.marks][2:] == real[2:]
    assert [m.title for m in found.marks if m.guess] == ["Prologue"] and 0 < found.marks[1].new < 900


def test_nothing_is_proposed_after_cancel():
    titles = [f"Chapter {n}" for n in range(1, 9)]
    starts = [n * 1000 for n in range(8)]
    found = marks.find_marks(_book(starts, titles, 8000), [], 8000, lambda t, s: "", cancelled=lambda: True)
    assert found.problem == "cancelled" and not found.moved


def test_marks_beside_the_pauses_look_wrong():
    book = _book([n * 600 for n in range(12)], [f"Chapter {n}" for n in range(1, 13)], 7200)
    assert not marks.look_wrong("ffmpeg", Path("x.m4b"), book, 7200, on_pause=lambda f, p, t: True)
    assert "chapter marks are on a pause" in marks.look_wrong("ffmpeg", Path("x.m4b"), book, 7200,
                                                              on_pause=lambda f, p, t: t < 2000)


@pytest.fixture
def book(tmp_path):
    """Four minutes with a pause every minute, tags and a cover; the marks are 20 s late."""
    f = tmp_path / "Author" / "Series" / "Book" / "Book.m4b"
    f.parent.mkdir(parents=True)
    wav = "sine=frequency=300:duration=240,volume=enable='lt(mod(t+2,60),2)':volume=0"
    raw = tmp_path / "raw.m4a"
    subprocess.run([m4b.ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", wav, "-c:a", "aac", "-b:a", "48k", str(raw)], check=True)
    m4b.rechapter(raw, f, _book([0, 80, 140, 200], ["Chapter 1", "Chapter 2", "Chapter 3", "Chapter 4"], 240), "Book", 240)
    t = MP4(f)
    t["\xa9nam"], t["\xa9ART"], t["covr"] = ["Book"], ["Author"], [MP4Cover(b"\xff\xd8\xff picture")]
    t["----:com.apple.iTunes:ASIN"] = [b"B000"]
    t.save()
    return f


@needs_ffmpeg
def test_new_marks_change_nothing_else_and_undo_brings_the_old_ones_back(tmp_path, book, monkeypatch):
    folders = Folders(state=tmp_path / "state")
    before, sound, old = dict(MP4(book).tags), m4b.audio_md5(book), [c.start for c in m4b.chapters_in(book)]
    assert "marks" in marks.look_wrong(m4b.ffmpeg(), book, m4b.chapters_in(book), m4b.duration(book))
    monkeypatch.setattr(marks, "transcribe", lambda ff, f, secs, start: next(
        (f"Chapter {n}" for n in (2, 3, 4) if abs(start - (n - 1) * 60) < 3), "la la"))
    found = marks.listen_to(m4b.ffmpeg(), book, None)
    assert [round(m.new) for m in found.marks] == [0, 60, 120, 180] and len(found.moved) == 3
    with LibraryEditor(folders, "chapters") as ed:
        ed.set_chapters(book, found.chapters(m4b.duration(book)))
    assert [round(c.start) for c in m4b.chapters_in(book)] == [0, 60, 120, 180]
    assert dict(MP4(book).tags) == before and m4b.audio_md5(book) == sound
    assert not marks.look_wrong(m4b.ffmpeg(), book, m4b.chapters_in(book), m4b.duration(book))
    assert [p.name for p in book.parent.iterdir()] == ["Book.m4b"]
    undo(list_runs(folders.state / "history")[0])
    assert [c.start for c in m4b.chapters_in(book)] == old


@needs_ffmpeg
def test_a_protected_file_is_not_touched(tmp_path, book):
    data = book.read_bytes()
    with LibraryEditor(Folders(state=tmp_path / "state", protected=[tmp_path / "Author"]), "chapters") as ed, \
            pytest.raises(PermissionError):
        ed.set_chapters(book, _book([0, 60], ["A", "B"], 240))
    assert book.read_bytes() == data and len(list(book.parent.iterdir())) == 1


class FakeAbs:
    def __init__(self, items):
        self.items, self.posted = items, []

    def libraries(self):
        return [{"id": "l", "mediaType": "book"}, {"id": "p", "mediaType": "podcast"}]

    def library_items(self, library):
        assert library == "l"
        return self.items

    def item(self, item_id):
        return next(i for i in self.items if i["id"] == item_id)

    def set_chapters(self, item_id, chapters):
        self.posted.append(item_id)
        self.item(item_id)["media"]["chapters"] = chapters


def test_audiobookshelf_gets_the_marks_and_the_old_list_is_kept(tmp_path, monkeypatch):
    from app.core import abs_chapters
    monkeypatch.setattr(abs_chapters, "backups_dir", lambda f: tmp_path / "abs-backups")
    old = [{"id": 0, "start": 0, "end": 240, "title": "Old"}]
    abs_ = FakeAbs([{"id": "a", "path": "/audiobooks/Author/Series/Book", "media": {"duration": 240.02, "audioFiles": [1], "chapters": old}},
                    {"id": "b", "path": "/audiobooks/Author/Series/Other", "media": {"duration": 99, "audioFiles": [1], "chapters": old}}])
    new = _book([0, 60], ["One", "Two"], 240)
    was = _book([0], ["Old"], 240)
    root = Path("H:/Library/Author/Series")
    done, problems = tell_abs(Folders(state=tmp_path), abs_, [(root / "Book" / "b.m4b", was, new), (root / "Other" / "o.m4b", was, new),
                                                              (Path("H:/x/Nobody/None/n.m4b"), was, new)])
    assert done == 1 and abs_.posted == ["a"]
    assert abs_.items[0]["media"]["chapters"][-1] == {"id": 1, "start": 60, "end": 240.02, "title": "Two"}
    assert "another version" in problems[0] and "not found" in problems[1]
    saved = json.loads(next((tmp_path / "abs-backups").iterdir()).read_text(encoding="utf-8"))
    assert saved == [{"id": "a", "path": "/audiobooks/Author/Series/Book", "chapters": old}]


def test_a_list_edited_in_audiobookshelf_stays(tmp_path, monkeypatch):
    from app.core import abs_chapters
    monkeypatch.setattr(abs_chapters, "backups_dir", lambda f: tmp_path / "abs-backups")
    own = [{"id": 0, "start": 0, "end": 14, "title": "Intro"}, {"id": 1, "start": 14, "end": 240, "title": "The Hanged Man"}]
    abs_ = FakeAbs([{"id": "a", "path": "/audiobooks/Author/Book", "media": {"duration": 240, "audioFiles": [1], "chapters": own}}])
    done, problems = tell_abs(Folders(state=tmp_path), abs_, [
        (Path("H:/L/Author/Book/b.m4b"), _book([0, 80, 140], ["1", "2", "3"], 240), _book([0, 60, 120], ["1", "2", "3"], 240))])
    assert done == 0 and not abs_.posted and "its own chapter list" in problems[0]


def test_two_books_with_the_same_folder_name_are_not_mixed_up():
    items = [{"id": "a", "path": "/x/Series/Book"}, {"id": "b", "path": "/y/Series/Book"}]
    assert find_item(items, Path("H:/z/Series/Book/f.m4b")) is None
    assert find_item(items, Path("H:/y/Series/Book/f.m4b"))["id"] == "b"


def test_the_result_window_ticks_what_can_be_changed(tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication
    from app.ui.dialogs import ChapterMarksDialog
    QApplication.instance() or QApplication([])
    found = marks.Found([marks.Mark("Chapter 1", 0, 0, True), marks.Mark("Chapter 2", 80, 60, True)])
    mine, locked = tmp_path / "a.m4b", tmp_path / "abs" / "b.m4b"
    dlg = ChapterMarksDialog([(mine, found), (locked, found)], ["c: fine"], lambda p: p == locked, False)
    assert [p for p, _ in dlg.chosen()] == [mine]
    assert dlg.tree.topLevelItem(0).child(1).text(3) == "-0:00:20"
    dlg = ChapterMarksDialog([(mine, found), (locked, found)], [], lambda p: p == locked, True)
    assert len(dlg.chosen()) == 2 and dlg.tell_abs.isChecked()
    dlg.tree.topLevelItem(0).setCheckState(0, Qt.Unchecked)
    assert [p for p, _ in dlg.chosen()] == [locked]
