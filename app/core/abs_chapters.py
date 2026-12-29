"""New chapter marks for books Audiobookshelf already knows: it keeps its own list and never reads a changed one from
the file, so it has to be told. The old lists are saved first, next to the progress backups."""
from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Callable

from ..config import Folders
from ..providers.abs import AbsClient
from .abs_progress import backups_dir
from .m4b import Chapter

log = logging.getLogger(__name__)


def _parts(path: str | Path) -> list[str]:
    return [p.casefold() for p in str(path).replace("\\", "/").split("/") if p]


def find_item(items: list[dict], audio: Path) -> dict | None:
    """The library item of this file. Audiobookshelf may see the folder under another path (Docker: /audiobooks/...),
    so the longest shared end of the path decides - author and title folder at least, and only one book."""
    folder = _parts(audio.parent)
    best, most = [], 1
    for it in items:
        theirs, n = _parts(it.get("path") or ""), 0
        while n < min(len(theirs), len(folder)) and theirs[-1 - n] == folder[-1 - n]:
            n += 1
        if n > most:
            best, most = [it], n
        elif n == most and n > 1:
            best.append(it)
    return best[0] if len(best) == 1 else None


def _same_list(theirs: list[dict], old: list[Chapter]) -> bool:
    return not theirs or len(theirs) == len(old) and all(abs((t.get("start") or 0) - c.start) <= 1 for t, c in zip(theirs, old))


def tell_abs(folders: Folders, client: AbsClient, books: list[tuple[Path, list[Chapter], list[Chapter]]],
             on_progress: Callable[[int, int, str], None] = lambda i, n, t: None) -> tuple[int, list[str]]:
    """books: (file, its old chapters, the new ones). -> (books updated, [what didn't work]). Only the chapters change,
    and only where Audiobookshelf has the file's old list: one that was edited there is somebody's work."""
    done, problems, saved = 0, [], []
    items = [it for lib in client.libraries() if lib.get("mediaType") == "book" for it in client.library_items(lib["id"])]
    backup = backups_dir(folders) / f"abs-chapters-{datetime.now():%Y%m%d-%H%M%S}.json"
    for i, (audio, old, chapters) in enumerate(books, 1):
        on_progress(i, len(books), audio.stem)
        found = find_item(items, audio)
        if not found:
            problems.append(f"{audio.stem}: not found in Audiobookshelf")
            continue
        media = client.item(found["id"]).get("media") or {}
        length = media.get("duration") or 0
        if len(media.get("audioFiles") or ()) != 1 or abs(length - chapters[-1].end) > 2:
            problems.append(f"{audio.stem}: Audiobookshelf has another version of it - its chapters stay")
            continue
        if not _same_list(media.get("chapters") or [], old):
            problems.append(f"{audio.stem}: Audiobookshelf has its own chapter list, not the file's - it stays")
            continue
        saved.append({"id": found["id"], "path": found.get("path"), "chapters": media.get("chapters") or []})
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_text(json.dumps(saved, ensure_ascii=False, indent=1), encoding="utf-8")
        ends = [round(c.end, 3) for c in chapters[:-1]] + [length]
        want = [{"id": k, "start": round(c.start, 3), "end": e, "title": c.title} for k, (c, e) in enumerate(zip(chapters, ends))]
        client.set_chapters(found["id"], want)
        now = (client.item(found["id"]).get("media") or {}).get("chapters") or []
        if [(c.get("title"), round(c.get("start") or 0, 1)) for c in now] != [(c["title"], round(c["start"], 1)) for c in want]:
            problems.append(f"{audio.stem}: Audiobookshelf didn't take the new chapters")
            continue
        done += 1
        log.info("%s: %d chapters in Audiobookshelf", audio.stem, len(want))
    return done, problems
