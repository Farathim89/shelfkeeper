"""Are the chapter marks of an m4b where the chapters really start - and if not, where are they?

A mark that is right sits on a pause. When too many don't, the book is listened to: at the pauses near where a
chapter should start (its old mark, Audible's list, how far the chapters before it had slipped) a few seconds are
heard, and the pause after which the chapter's own title is read out ('Chapter 12', 'The Doom of Valyria') is the
start. Books that don't read their titles out are left alone.

Uses ffmpeg and the speech model of listen.py: English only, nothing leaves this PC.
"""
from __future__ import annotations

import re
import subprocess
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable

from . import m4b
from .listen import sound, transcribe
from .m4b import Chapter
from .parts import marks_note, match_parts

SAMPLE = 9            # marks looked at for the quick check
ON_PAUSE = 0.6        # fewer of them on a pause than this: worth listening to
CLIP = 7              # seconds heard after a pause
LONGEST = 200         # pauses heard at most when the old marks lead nowhere
HEARD_ENOUGH = 0.6    # of the titles must be heard, else nothing is proposed
MOVED = 2.0           # seconds; a mark closer than this to the real start is fine
RUNTIME_DIFF = 0.03   # Audible's list is of another recording when the lengths differ more

_ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
         "seventeen eighteen nineteen").split()
_TENS = "twenty thirty forty fifty sixty seventy eighty ninety".split()
_NUMBERED_RE = re.compile(r"^(?:.*\bpart\s+\w+\W+)?(?:chapter|ch\.?)\s*0*(\d{1,3})\b", re.I)  # also 'Part 5 Chapter 2'
_BARE_RE = re.compile(r"^0*(\d{1,3})(?:$|\s*[-\u2013\u2014.:]\s*(?=\D)|\s+(?=\D))")  # '1 Time to Be Gone', '07'
_SPELLED_RE = re.compile(r"^chapter\s+([a-z]+(?:[\s-][a-z]+)?)", re.I)
_CREDITS_RE = re.compile(r"(?i)\b(?:credits|epigraph|dedication|copyright|advert\w*|preview|outro|intro)\b")
_NO_WINDOW = m4b._NO_WINDOW  # noqa: SLF001


@dataclass
class Mark:
    title: str
    old: float
    new: float
    heard: bool
    guess: bool = False  # not heard, and its neighbours don't agree where it is


@dataclass
class Found:
    marks: list[Mark] = field(default_factory=list)
    problem: str = ""  # why nothing can be proposed

    @property
    def moved(self) -> list[Mark]:
        return [m for m in self.marks if abs(m.new - m.old) > MOVED]

    @property
    def furthest(self) -> float:
        return max((abs(m.new - m.old) for m in self.marks), default=0.0)

    def chapters(self, total: float) -> list[Chapter]:
        ends = [m.new for m in self.marks[1:]] + [total]
        return [Chapter(m.new, e, m.title) for m, e in zip(self.marks, ends)]


def _words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10 - 2] + (_ONES[n % 10] if n % 10 else "")
    return _ONES[n // 100] + "hundred" + (("and" + _words(n % 100)) if n % 100 else "")


def _roman(n: int) -> str:
    out = ""
    for v, s in ((100, "c"), (90, "xc"), (50, "l"), (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
        while n >= v:
            out, n = out + s, n - v
    return out


def chapter_number(title: str) -> int | None:
    """'Chapter 12: The Oak', 'Chapter Twelve', '12 The Oak' -> 12."""
    if m := _NUMBERED_RE.match(title.strip()) or _BARE_RE.match(title.strip()):
        return int(m[1])
    if m := _SPELLED_RE.match(title.strip()):
        words = m[1].lower().replace("-", " ").split()
        return next((n for w in ("".join(words), words[0]) for n in range(1, 100) if _words(n) == w), None)
    return None


def _plain(s: str) -> str:
    s = unicodedata.normalize("NFKD", s.replace("&", " and "))
    return re.sub(r"[^a-z0-9 ]", "", re.sub(r"[-\u2010-\u2015/]", " ", s).casefold())


def reads_title(title: str, said: str, within: int = 12) -> bool:
    """Do these words begin with the chapter's title? 'Chapter 23: Beyond the Oak' is 'Chapter 23...' or
    'CHAPTER XXIII...' or 'Chapter twenty-three...'; a named chapter may be misheard a little.
    within: a numbered title may come this many words later ('Part Two. The Sword. Chapter ten.')."""
    said_words = _plain(said).split()
    if not said_words:
        return False
    if n := chapter_number(title):
        for i, w in enumerate(said_words[:within]):
            if w != "chapter":
                continue
            rest = said_words[i + 1:i + 5]
            if not rest:
                break
            if rest[0] in (str(n), _roman(n)):
                return True
            spoken = "".join(rest)
            longer = [k for k in range(n + 1, 200) if _words(k).startswith(_words(n))]  # 'twenty' in 'twenty one'
            return spoken.startswith(_words(n)) and not any(spoken.startswith(_words(k)) for k in longer)
        if not (bare := _BARE_RE.match(title.strip())):
            return False
        title = title.strip()[bare.end():] if "".join(said_words[:1]) != bare[1] else title  # '1 Time to Be Gone', '13 Reasons'
    want = _plain(re.sub(r"(?i)^(?:chapter|part \w+)\s*[:\-–—]\s*", "", title)).replace(" ", "")
    heard = "".join(said_words)
    if len(want) < 3:
        return False
    # a name on its own: 'Sansa. Far across...' is a title, 'Sansa felt...', 'Sansa's...' and 'Sansa, she...' are the story
    if len(want) <= 12 and re.match(r"\W*[\w-]+(?:,|['\u2019]s\b|\s+[a-z])", said) and " " not in title.strip():
        return False
    if len(want) <= 12 and len(sound(want)) >= 2 and any(  # 'Jon' is heard as 'John', 'Samwell' as 'Sam will'
            sound("".join(said_words[:k])) == sound(want) for k in (1, 2, 3)):
        return True
    want = want[:40]
    return SequenceMatcher(None, want, heard[:len(want)]).ratio() >= (0.75 if len(want) > 5 else 0.8)


def on_a_pause(ffmpeg: str, audio: Path, at: float) -> bool:
    """Is there quiet right at this mark? (Reads five seconds of the file.)"""
    start = max(0.0, at - 2.5)
    r = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-ss", f"{start:.2f}", "-t", "5", "-i", str(audio), "-vn", "-af",
                        "silencedetect=noise=-36dB:d=0.45", "-f", "null", "-"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", creationflags=_NO_WINDOW)
    begins = [start + float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", r.stderr)]
    ends = [start + float(x) for x in re.findall(r"silence_end: ([\d.]+)", r.stderr)] + [start + 5]
    return any(e - max(b, start) >= 0.8 and b - 0.8 <= at <= e + 0.8 for b, e in zip(begins, ends))


def look_wrong(ffmpeg: str, audio: Path, chapters: list[Chapter], total: float,
               on_pause: Callable[[str, Path, float], bool] = on_a_pause) -> str:
    """'' when the marks look fine, else what is odd. Quick: a few seconds of the file at up to nine marks."""
    if len(chapters) < 2:
        return ""
    if note := marks_note(chapters, total):
        return note
    inner = chapters[1:]
    n = min(SAMPLE, len(inner))
    picked = sorted({round((k + 0.5) * len(inner) / n - 0.5) for k in range(n)})
    good = sum(on_pause(ffmpeg, audio, inner[i].start) for i in picked)
    if n < 3 or good / len(picked) >= ON_PAUSE:
        return ""
    return f"only {good} of {len(picked)} chapter marks are on a pause"


def expected_starts(own: list[Chapter], audible: tuple[list[Chapter], float] | None, total: float) -> list[float | None]:
    """Where Audible's list says each of our chapters starts (None: it doesn't say)."""
    out: list[float | None] = [None] * len(own)
    if not audible or not audible[1] or abs(audible[1] - total) / total > RUNTIME_DIFF:
        return out
    theirs = audible[0]
    if len(theirs) == len(own):
        return [c.start for c in theirs]
    for i, j in match_parts([c.end - c.start for c in own], theirs) or ():
        out[i] = theirs[j].start
    return out


def find_marks(own: list[Chapter], pauses: list[tuple[float, float]], total: float, hear: Callable[[float, int], str],
               audible: tuple[list[Chapter], float] | None = None,
               on_progress: Callable[[int, int], None] = lambda i, n: None,
               cancelled: Callable[[], bool] = lambda: False) -> Found:
    """hear(t, seconds) = the words spoken from t on. The titles stay as they are, only starts move."""
    if len(own) < 3:
        return Found(problem="it has too few chapters to compare")
    theirs = expected_starts(own, audible, total)
    said: dict[float, str] = {}

    def start_of(p: tuple[float, float]) -> float:
        return max(p[0], p[1] - 0.5)  # just before the voice comes back

    def heard_at(p: tuple[float, float], title: str) -> bool:
        t = start_of(p)
        if t not in said:
            said[t] = hear(t, CLIP)
        return reads_title(title, said[t])

    def search(title: str, near: list[float], low: float, high: float, window: float, shortest: float,
               most: int) -> float | None:
        named = chapter_number(title) is None
        shortest = max(shortest, 1.5) if named else shortest  # 'Sansa felt...' after a breath is no chapter
        found = [p for p in pauses if p[1] - p[0] >= shortest and low < start_of(p) < high
                 and (not near or min(abs(start_of(p) - t) for t in near) <= window)]

        def rank(p: tuple[float, float]) -> float:
            away = min((abs(start_of(p) - t) for t in near), default=0.0)
            return min(p[1] - p[0], 5.0) - 3.0 * away / window
        for p in sorted(found, key=rank, reverse=True)[:most]:
            if cancelled():
                return None
            if heard_at(p, title):
                return start_of(p)
        return None

    def walk(known: dict[int, float]) -> dict[int, float]:
        """Chapter by chapter, each near where the slip of the one before it says; known: starts already sure."""
        starts, slip_own, slip_theirs = {0: 0.0, **known}, 0.0, 0.0
        for i, c in enumerate(own[1:], 1):
            on_progress(i, len(own))
            if cancelled():
                break
            if (t := known.get(i)) is None:
                near = [c.start + slip_own] + ([theirs[i] + slip_theirs, theirs[i]] if theirs[i] is not None else [])
                last = max(starts[k] for k in starts if k < i)
                until = min((starts[k] for k in starts if k > i), default=total)
                t = search(c.title, near, last + 1, until, 25, 0.8, 5) or search(c.title, near, last + 1, until, 100, 1.2, 8)
            if t is None:
                continue
            starts[i] = t
            slip_own = t - c.start
            if theirs[i] is not None:
                slip_theirs = t - theirs[i]
        return starts

    titled = [i for i, c in enumerate(own) if i and not _CREDITS_RE.search(c.title)]

    def enough(starts: dict[int, float]) -> bool:
        return bool(titled) and sum(i in starts for i in titled) / len(titled) >= HEARD_ENOUGH

    starts = walk({})
    if not enough(starts) and not cancelled():
        # the marks are too far off to follow: hear what is said after the longest pauses of the whole book
        longest = sorted(pauses, key=lambda p: p[0] - p[1])[:min(LONGEST, max(40, 3 * len(own)))]
        spoken = []
        for k, p in enumerate(sorted(longest), 1):
            if cancelled():
                break
            on_progress(k, len(longest))
            for i in titled:
                if heard_at(p, own[i].title):
                    spoken.append((start_of(p), i))
        if sure := _in_order(spoken):
            starts = walk(sure)
    # a jump in the recording: look between the neighbours that were found
    for i, c in enumerate(own):
        if i in starts or chapter_number(c.title) is None or cancelled():
            continue
        before, after = max(k for k in starts if k < i), min((k for k in starts if k > i), default=None)
        low, high = starts[before] + 1, starts[after] - 1 if after is not None else total
        if (t := search(c.title, [], low, high, 1, 1.5, 25)) is None:
            # 'This is part two of..., read by Greg Abbey. Chapter 13.' in one breath: listen every few seconds
            # around where it should be; the chapter then starts at the last pause before the announcement
            near = [w[i] + starts[k] - w[k] for w in (theirs, [o.start for o in own]) for k in (before, after)
                    if k is not None and w[i] is not None and w[k] is not None]
            tries = sorted({round(x + d) for x in near for d in range(-18, 19, 3) if low < x + d < high})
            for x in tries[:40]:
                if cancelled():
                    break
                if not reads_title(c.title, hear(x, CLIP)):
                    continue
                spoken = x  # go on until it is no longer heard: the title is read out right there
                while spoken < min(x + CLIP, high) and reads_title(c.title, hear(spoken + 1, CLIP)):
                    spoken += 1
                t = max((start_of(p) for p in pauses if low < start_of(p) <= spoken + 1 and (  # not a breath in the story
                    spoken - start_of(p) <= 5 or p[1] - p[0] >= 2 and spoken - start_of(p) <= 40)), default=float(spoken))
                break
        if t is not None:
            starts[i] = t
    if cancelled():
        return Found(problem="cancelled")
    if not enough(starts):
        n = sum(i in starts for i in titled)
        return Found(problem=f"only {n} of its {len(titled)} chapter titles were heard - maybe they aren't read out")
    marks: list[Mark] = []
    for i, c in enumerate(own):
        if i in starts:
            marks.append(Mark(c.title, c.start, round(starts[i], 2), True))
            continue
        low, after = marks[-1].new + 1, min((k for k in starts if k > i), default=None)
        high = (starts[after] if after is not None else total) - 1
        if high <= low:
            return Found(problem=f"there is no room for “{c.title}” between the chapters around it")
        t, guess = _between(i, own, theirs, starts, pauses, start_of, low, high), False
        if t is None:  # in proportion to the old list, on a pause when there is one
            guess = True
            end, start = own[after].start if after is not None else total, own[i - 1].start
            t = low - 1 + (high - low + 2) * (c.start - start) / max(end - start, 1)
            t = _on_pause(min(max(t, low), high), pauses, start_of, low, high) or min(max(t, low), high)
        marks.append(Mark(c.title, c.start, round(t, 2), False, guess))
    if (n := sum(m.guess for m in marks)) > max(2, len(marks) // 10):
        return Found(problem=f"{n} chapters weren't heard, and the ones around them don't agree where they are")
    return Found(marks)


def _on_pause(t: float, pauses: list[tuple[float, float]], start_of: Callable, low: float, high: float) -> float | None:
    near = [p for p in pauses if abs(start_of(p) - t) <= 6 and low <= start_of(p) <= high]
    return start_of(max(near, key=lambda p: min(p[1] - p[0], 4) - abs(start_of(p) - t) / 2)) if near else None


def _in_order(spoken: list[tuple[float, int]]) -> dict[int, float]:
    """The longest run of titles that come in the book's order: {chapter: start}."""
    best: list[list[tuple[float, int]]] = []
    for t, i in sorted(spoken):
        before = max((run for run in best if run[-1][0] < t and run[-1][1] < i), key=len, default=[])
        best.append([*before, (t, i)])
    return {i: t for t, i in max(best, key=len, default=[])}


def _between(i: int, own: list[Chapter], theirs: list[float | None], starts: dict[int, float],
             pauses: list[tuple[float, float]], start_of: Callable, low: float, high: float) -> float | None:
    """A title that isn't read out ('End Credits'): the pause where the chapters before and after it say it is."""
    before = max(k for k in starts if k < i)
    after = min((k for k in starts if k > i), default=None)
    for where in (theirs, [c.start for c in own]):
        if where[i] is None or where[before] is None:
            continue
        slip = starts[before] - where[before]
        if after is not None:
            if where[after] is None:
                continue
            other = starts[after] - where[after]
            if abs(other - slip) > 6:
                continue
            slip = other if where[after] - where[i] < where[i] - where[before] else slip
        t = where[i] + slip
        if low <= t <= high:
            return _on_pause(t, pauses, start_of, low, high) or t
    return None


def listen_to(ffmpeg: str, audio: Path, audible: tuple[list[Chapter], float] | None,
              on_step: Callable[[str], None] = lambda text: None,
              cancelled: Callable[[], bool] = lambda: False) -> Found:
    """Find the real starts of an m4b's chapters (reads the file only)."""
    own, total = m4b.chapters_in(audio), m4b.duration(audio)
    if not own or not total:
        return Found(problem="it has no chapters")
    on_step("looking for the pauses")
    pauses = m4b.detect_silences([audio], cancelled)
    return find_marks(own, pauses, total, lambda t, secs: transcribe(ffmpeg, audio, secs, start=t), audible,
                      lambda i, n: on_step(f"listening for chapter {i} of {n}"), cancelled)
