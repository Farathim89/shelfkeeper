"""Compare an audiobook's parts with Audible's own chapter list: the same recording cut at the same places has the
same lengths to the second - so what doesn't fit shows where a piece is missing."""
from __future__ import annotations

import re
from dataclasses import dataclass

MIN_MATCHES = 5
MIN_SHARE = 0.6            # this much of the parts must be Audible's chapters, else it's cut another way
GAP_SECONDS = 180          # less is a pause, a jingle or a mark set a little later
TAIL_SECONDS = 600         # after the last chapter: the author interview many recordings leave out
CHECK_SECONDS = 600        # from here on the book waits for you
_EXTRA_RE = re.compile(r"(?i)\b(?:credits|interview|a word with|copyright|excerpt|preview|sneak peek|teaser|bonus|"
                       r"maps?|epigraph|dedication|acknowledge?ments|about the|story continues|next book|also by)\b")


@dataclass
class Gap:
    seconds: float
    where: str

    def __str__(self) -> str:
        return f"about {round(self.seconds / 60)} min {self.where}"


def match_parts(durations: list[float], chapters: list) -> list[tuple[int, int]] | None:
    """[(part, Audible chapter)] with the same length, in order. None when the parts aren't its chapters
    (5-minute tracks, another recording)."""
    n, k = len(durations), len(chapters)
    if n < MIN_MATCHES or k < MIN_MATCHES:
        return None
    lengths = [c.end - c.start for c in chapters]
    same = lambda a, b: a >= 60 and abs(a - b) <= max(5.0, 0.002 * b)  # noqa: E731
    best = [[0] * (k + 1) for _ in range(n + 1)]
    for i in range(n - 1, -1, -1):
        for j in range(k - 1, -1, -1):
            best[i][j] = max(best[i + 1][j], best[i][j + 1],
                             best[i + 1][j + 1] + 1 if same(durations[i], lengths[j]) else 0)
    if best[0][0] < max(MIN_MATCHES, MIN_SHARE * n):
        return None
    pairs, i, j = [], 0, 0
    while i < n and j < k:
        if same(durations[i], lengths[j]) and best[i][j] == best[i + 1][j + 1] + 1:
            pairs.append((i, j))
            i, j = i + 1, j + 1
        elif best[i + 1][j] >= best[i][j + 1]:
            i += 1
        else:
            j += 1
    return pairs


def missing_parts(durations: list[float], chapters: list) -> list[Gap]:
    """What Audible's recording has and these parts don't, between the chapters that are the same."""
    pairs = match_parts(durations, chapters)
    if not pairs:
        return []
    gaps = []
    titles = [c.title.strip().casefold() for c in chapters]
    twice = {j for j, t in enumerate(titles) if re.match(r"chapter \d+\W+\w", t) and t in titles[j + 1:]}
    ends = [(-1, -1), *pairs, (len(durations), len(chapters))]
    for (i0, j0), (i1, j1) in zip(ends, ends[1:]):
        last = all(_EXTRA_RE.search(c.title) for c in chapters[j1:])  # only 'End Credits' may follow
        theirs = [c for j, c in enumerate(chapters[j0 + 1:j1], j0 + 1)
                  if j not in twice  # Audible's 'Ishura 5' has chapters 18 and 19 two times: the second one counts
                  # 'Opening Credits' of 149 min (with the prologue) is no jingle
                  and not (_EXTRA_RE.search(c.title) and (last or c.end - c.start < 1200))]
        ours = durations[i0 + 1:i1]
        short = sum(c.end - c.start for c in theirs) - sum(ours)
        if short < (TAIL_SECONDS if last else GAP_SECONDS):
            continue
        names = [c.title.strip(' "“”') for c in theirs]
        if not ours:
            where = "- " + ", ".join(f"“{x}”" for x in names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
        elif len(names) == 1:
            where = f"in “{names[0]}”"
        elif last:
            where = f"after “{chapters[j0].title}”"
        else:
            where = f"before “{chapters[j1].title}”"
        gaps.append(Gap(short, where))
    if sum(g.seconds for g in gaps) > chapters[-1].end - sum(durations) + GAP_SECONDS:
        return []  # the whole book is as long as Audible's: a chapter only sits in another part
    return gaps


def marks_note(chapters: list, total: float) -> str:
    """'Konosuba 3': the list lacks one chapter, so it ends 47 min before the book does and every mark after the
    hole is too early."""
    left = total - chapters[-1].end if len(chapters) > 1 else 0
    return f"its chapter marks look wrong: they end {round(left / 60)} min before the book does" if left > GAP_SECONDS else ""


def gap_note(gaps: list[Gap]) -> str:
    return "seems to be missing (compared with Audible's chapters): " + "; ".join(map(str, gaps)) if gaps else ""
