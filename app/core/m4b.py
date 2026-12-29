"""MP3 (or any audio) -> one chaptered .m4b with ffmpeg, and better chapter names.

Chapter names, best first:
1. Audible's real chapter list (Audnexus, by ASIN) when its total length matches the files
2. the files themselves: track titles / file names with the shared prefix ("Carl's Doomsday
   Scenario (01)") and track numbers stripped, else "Chapter N"
A single .m4b that already exists can get Audible chapters by remuxing (no re-encoding).
"""
from __future__ import annotations

import logging
import collections
import threading
import os
import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import mutagen
from mutagen.mp4 import MP4, MP4Cover

from ..providers.http import Http
from .tools import find_tool
from ..readers.audio import read_tags
from .models import Book
from .parts import match_parts
from .text import natural_key

log = logging.getLogger(__name__)
AUDNEXUS = "https://api.audnex.us/books/{asin}/chapters"
MATCH_TOLERANCE = 0.015  # Audible's runtime may differ this much from the files (1.5 %)
_NUMBER_ONLY_RE = re.compile(r"^\W*(?:chapter|track|part|kapitel|ch\.?)?\W*(\d+)(?:\s*(?:of|#|/)\s*\d+)?\W*$", re.I)  # '01#19'
_LEADING_TRACK_RE = re.compile(r"^\s*(?:track\s*)?\d{1,4}\s*(?:[-–—._:)]\s*|\s+(?=\D))", re.I)
_BRACKET_NUMBER_RE = re.compile(r"\s*[\(\[]\s*\d{1,4}\s*(?:of\s*\d+)?\s*[\)\]]\s*$", re.I)


@dataclass
class Chapter:
    start: float  # seconds
    end: float
    title: str


def ffmpeg() -> str | None:
    return find_tool("ffmpeg")


# -- durations ---------------------------------------------------------------
def duration(path: Path) -> float:
    try:
        f = mutagen.File(path)
        if f is not None and f.info and f.info.length:
            return float(f.info.length)
    except Exception:  # noqa: BLE001
        pass
    probe = find_tool("ffprobe")
    if probe:
        out = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, creationflags=_NO_WINDOW)
        try:
            return float(out.stdout.strip())
        except ValueError:
            pass
    return 0.0


# -- chapter names -----------------------------------------------------------
_EPISODE_RE = re.compile(r"(?i)\bS\d+\s*E(\d+)\b")


def episode_chapters(files: list[Path], durations: list[float]) -> list[Chapter] | None:
    """A season in pieces ('DDC S02E01 - 001.mp3', 'DDC S02E01 - 007Closing Credits.mp3', 'DDC S02E02 - ...'):
    one chapter per episode, where its first file starts. None unless every file names an episode."""
    episodes = [_EPISODE_RE.search(f.stem) for f in files]
    if not all(episodes) or len({int(e.group(1)) for e in episodes}) < 2:
        return None
    chapters, t = [], 0.0
    for e, d in zip(episodes, durations):
        n = int(e.group(1))
        if not chapters or chapters[-1].title != f"Episode {n}":
            chapters.append(Chapter(t, t + d, f"Episode {n}"))
        else:
            chapters[-1].end = t + d
        t += d
    return chapters


_NAMED_CHAPTER_RE = re.compile(r"^Chapter \d+: \S.*[^\W\d]")


def chapters_from_files(files: list[Path], durations: list[float]) -> list[Chapter]:
    if episodes := episode_chapters(files, durations):
        return episodes
    names = []
    for f in files:
        title = read_tags(f).get("title")
        names.append(title if title and not _NUMBER_ONLY_RE.match(title) else f.stem)
    if len(files) > 1 and len(set(names)) == 1:
        names = [f.stem for f in files]  # every part is called 'Malloreon 1' or 'Domes of Fire': the book, no chapter
    if not all(_NAMED_CHAPTER_RE.match(n) for n in names):  # 'Chapter 1: Seeds of Shadow' is a fine name
        names = _in_order(tidy_chapter_names(names))
    chapters, t = [], 0.0
    for name, d in zip(names, durations):
        chapters.append(Chapter(t, t + d, name))
        t += d
    return chapters


def _in_order(names: list[str]) -> list[str]:
    """'Chapter 7, 1, 2 ... 6, 10' - the parts are in the files' order, their title tags were numbered wrong; or
    'Chapter 1' on every part: counted anew."""
    numbers = [re.fullmatch(r"Chapter (\d+)", n) for n in names]
    if not all(numbers) or all(int(a[1]) < int(b[1]) for a, b in zip(numbers, numbers[1:])):
        return names
    return [f"Chapter {i}" for i in range(1, len(names) + 1)]


def tidy_chapter_names(names: list[str]) -> list[str]:
    """Drop what every name shares (book title, author...), track numbers; empty -> 'Chapter N'."""
    words = [n.replace("_", " ").split() for n in names]
    if len(words) > 1:
        k = len(os.path.commonprefix(words))                       # shared leading words
        j = len(os.path.commonprefix([w[::-1] for w in words]))    # shared trailing words
        while k + j and any(len(w) <= k + j for w in words):       # never cut a whole name away
            if j:
                j -= 1
            else:
                k -= 1
        words = [w[k:len(w) - j] for w in words]
    cleaned = [" ".join(w) for w in words]
    out = []
    for i, n in enumerate(cleaned, 1):
        n = _BRACKET_NUMBER_RE.sub("", n)
        n = _LEADING_TRACK_RE.sub("", n).strip(" -–—_.:")
        m = _NUMBER_ONLY_RE.match(n) if n else None
        if not n or m:
            n = f"Chapter {int(m.group(1)) if m else i}"
        out.append(n)
    return out


def audible_chapters(http: Http, asin: str) -> tuple[list[Chapter], float] | None:
    """Audible's own chapter list and runtime (seconds), unscaled."""
    try:
        data = http.get_json(AUDNEXUS.format(asin=asin), {"region": "us"})
    except OSError as e:
        log.info("no Audible chapters for %s: %s", asin, e)
        return None
    items = data.get("chapters") or []
    runtime = (data.get("runtimeLengthMs") or 0) / 1000
    if not items or not runtime:
        return None
    chapters = []
    for i, c in enumerate(items, 1):
        start = c.get("startOffsetMs", 0) / 1000
        chapters.append(Chapter(start, start + c.get("lengthMs", 0) / 1000, (c.get("title") or "").strip() or f"Chapter {i}"))
    return chapters, runtime


def _scaled(chapters: list[Chapter], runtime: float, total: float) -> list[Chapter]:
    k = total / runtime
    out = [Chapter(c.start * k, c.end * k, c.title) for c in chapters]
    out[-1].end = total
    return out


def chapters_in(path: Path) -> list[Chapter]:
    """The chapters already inside an m4b (ffprobe), [] when none or no ffprobe."""
    probe = find_tool("ffprobe")
    if not probe:
        return []
    out = subprocess.run([probe, "-v", "error", "-show_chapters", "-of", "json", str(path)],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW)
    try:
        found = json.loads(out.stdout or "{}").get("chapters") or []
    except ValueError:
        return []
    return [Chapter(float(c.get("start_time") or 0), float(c.get("end_time") or 0),
                    ((c.get("tags") or {}).get("title") or "").strip()) for c in found]


_GENERIC_CHAPTER_RE = re.compile(r"(?i)^(?:(?:chapter|ch\.?|kapitel|track|part|del|disc|cd|file)\s*)?[\divxlc]+\.?$|^$")
SAME_CHAPTER_SECONDS = 5.0


def chapters_are_good(existing: list[Chapter], audible: list[Chapter] | None = None) -> bool:
    """Keep the book's own chapters (M4B -> M4B skips the file) when they have real names
    ('Prologue', 'The Bound Demon' - not 'Chapter 3' / 'Track 01'), or when they are Audible's anyway
    (same count, every start within a few seconds)."""
    if len(existing) < 2:
        return False
    if audible and len(audible) == len(existing) and all(
            abs(a.start - b.start) <= SAME_CHAPTER_SECONDS for a, b in zip(existing, audible)):
        return True
    named = sum(1 for c in existing if not _GENERIC_CHAPTER_RE.match(c.title))
    return named >= 0.8 * len(existing)


_PICTURE_DECODER_RE = re.compile(r"^\[(?:mjpeg|png|bmp|gif|webp|jpeg2000|tiff|jpegls)\s@")
PLAY_SECONDS = 20  # quick play test: this much audio at the start, middle and end


def _hms(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}"


def play_test(path: Path, expected: float | None = None, full: bool = False,
              cancelled: Callable[[], bool] = lambda: False) -> str:
    """'' when the file plays, else what is wrong. Checks there is an audio stream, that its length
    matches `expected` (1 %, at least 2 s), and decodes it: 20 s at the start, middle and end - or all
    of it with full=True. Without ffmpeg/ffprobe nothing can be checked ('')."""
    exe, probe = ffmpeg(), find_tool("ffprobe")
    if not exe or not probe:
        return ""
    out = subprocess.run([probe, "-v", "error", "-select_streams", "a:0", "-show_entries",
                          "stream=codec_name:format=duration", "-of", "json", str(path)],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW)
    try:
        data = json.loads(out.stdout or "{}")
    except ValueError:
        data = {}
    if not data.get("streams"):
        return "no audio stream" + (f" ({out.stderr.strip().splitlines()[0][:120]})" if out.stderr.strip() else "")
    length = float((data.get("format") or {}).get("duration") or 0)
    if length <= 0:
        return "the file has no length"
    if expected and abs(length - expected) > max(2.0, expected * 0.01):
        return f"it is {_hms(length)} long instead of {_hms(expected)}"
    if full:
        # the whole file, in parts played at the same time (one CPU core each) - each must play to its end
        parts = max(1, min(PLAY_PARTS, int(length // 300) or 1))
        size = length / parts
        spots = [(i * size, size if i < parts - 1 else None) for i in range(parts)]
    else:
        spots = [(s, PLAY_SECONDS) for s in sorted({0.0, max(0.0, length / 2 - PLAY_SECONDS / 2),
                                                    max(0.0, length - PLAY_SECONDS - 1)})]
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415
    with ThreadPoolExecutor(max_workers=len(spots)) as pool:
        for problem in pool.map(lambda sp: _play_part(exe, path, length, *sp, cancelled), spots):
            if problem:
                return problem
    return ""


def damaged_packets(path: Path, cancelled: Callable[[], bool] = lambda: False) -> int:
    """How many damaged audio packets the WHOLE file has (the play test stops at the first bad part)."""
    exe, probe = ffmpeg(), find_tool("ffprobe")
    if not exe or not probe:
        return 0
    out = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=_NO_WINDOW)
    try:
        length = float(out.stdout.strip() or 0)
    except ValueError:
        length = 0.0
    parts =max(1, min(PLAY_PARTS, int(length // 300) or 1))
    size = length / parts if length else 0.0

    def count(i: int) -> int:
        if cancelled():
            return 0
        cmd = [exe, "-hide_banner", "-nostdin", "-v", "error"]
        cmd += ["-ss", f"{i * size:.2f}"] if i else []
        cmd += ["-i", str(path)] + (["-t", f"{size:.2f}"] if i < parts - 1 and size else [])
        cmd += ["-map", "0:a:0", "-f", "null", "-"]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           creationflags=_NO_WINDOW)
        return sum("Error submitting packet" in ln for ln in r.stderr.splitlines())
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415
    with ThreadPoolExecutor(max_workers=parts) as pool:
        return sum(pool.map(count, range(parts)))


PLAY_PARTS = 8  # a full play test plays this many parts of the file at the same time
MAX_BAD_PACKETS = 5  # this many damaged packets in a file that plays to the end still pass ...
BAD_PACKETS_PER_MINUTE = 1  # ... or this many per minute of audio (56 in 8 h: two or three short clicks)


def _play_part(exe: str, path: Path, length: float, start: float, seconds: float | None,
               cancelled: Callable[[], bool]) -> str:
    """'' when this part of the file plays to its end, else what is wrong."""
    for _ in (1,):
        if cancelled():
            return ""
        whole = start == 0 and seconds is None
        cmd = [exe, "-hide_banner", "-nostdin", "-v", "error"]
        cmd += [] if start == 0 else ["-ss", f"{start:.2f}"]
        cmd += ["-i", str(path)] + ([] if seconds is None else ["-t", f"{seconds:.2f}"])
        cmd += ["-map", "0:a:0", "-f", "null", "-progress", "pipe:1", "-nostats", "-"]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           creationflags=_NO_WINDOW)
        # only the AUDIO counts: a broken cover picture inside ('[mjpeg @ ...] dqt: invalid precision')
        # is reported too, but plays fine in every player
        # ... nor a chapter list pointing at a missing track ('Referenced QT chapter track not found')
        err = "\n".join(ln for ln in r.stderr.splitlines()
                        if ln.strip() and not _PICTURE_DECODER_RE.match(ln.strip())
                        and "Referenced QT chapter track not found" not in ln).strip()
        where = "" if whole else f" at {_hms(start)}"
        # a few damaged packets in a long download ('invalid band type' twice in 5 h): a click, not a broken
        # file - it still plays to the end (checked below), and every player skips them too
        packets = sum("Error submitting packet" in ln for ln in err.splitlines())
        minutes = ((length - start) if seconds is None else min(seconds, length - start)) / 60
        if r.returncode == 0 and 0 < packets <= max(MAX_BAD_PACKETS, minutes * BAD_PACKETS_PER_MINUTE):
            err = ""
        elif r.returncode == 0 and packets:
            return f"{packets} damaged audio packets{where} (a damaged download: clicks or skips - get it again)"
        if r.returncode != 0 or err:
            return f"decode error{where}: {err.splitlines()[0][:150] if err else 'ffmpeg failed'}"
        # a cut-off file decodes 'fine' - just nothing past its end: the audio itself must be there
        played = max((int(v) for k, v in (ln.split("=", 1) for ln in r.stdout.splitlines() if "=" in ln)
                      if k == "out_time_us" and v.strip().lstrip("-").isdigit()), default=0) / 1e6
        want = length - start if seconds is None else min(seconds, length - start)
        if played < want * 0.95 - 1:
            return f"audio stops early{where}: {_hms(played)} played of {_hms(want)}"
    return ""


def chapters_from_audible(http: Http, asin: str, total: float) -> list[Chapter] | None:
    """Audible's chapter list, stretched to our exact length, if the runtimes agree."""
    found = audible_chapters(http, asin)
    if not found or not total:
        return None
    chapters, runtime = found
    if abs(runtime - total) / total > MATCH_TOLERANCE:
        return None
    return _scaled(chapters, runtime, total)


# -- chapter breaks from silences ----------------------------------------------
SILENCE_MAX_DIFF = 0.25     # Audible runtime may differ this much (another recording) for silence snapping
SILENCE_MIN = 0.8           # seconds of quiet that count as a pause
SILENCE_NOISE = "-35dB"
_SILENCE_RE = re.compile(r"silence_(start|end): (-?[\d.]+)")


def detect_silences(files: list[Path], cancelled: Callable[[], bool] = lambda: False) -> list[tuple[float, float]]:
    """[(start, end)] of every pause in the joined audio (decodes it once, no output file)."""
    exe = ffmpeg()
    if not exe:
        return []
    with tempfile.TemporaryDirectory() as td:
        listing = Path(td) / "files.txt"
        listing.write_text("".join("file '{}'\n".format(str(f).replace("'", "'\\''")) for f in files), encoding="utf-8")
        cmd = [exe, "-hide_banner", "-nostdin", "-f", "concat", "-safe", "0", "-i", str(listing), "-vn",
               "-af", f"silencedetect=noise={SILENCE_NOISE}:d={SILENCE_MIN}", "-f", "null", "-"]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace", creationflags=_NO_WINDOW)
        silences, start = [], None
        for line in proc.stderr:
            if cancelled():
                proc.kill()
                return []
            for kind, value in _SILENCE_RE.findall(line):
                if kind == "start":
                    start = max(0.0, float(value))
                elif start is not None:
                    silences.append((start, float(value)))
                    start = None
        proc.wait()
    return silences


def snap_to_silences(chapters: list[Chapter], silences: list[tuple[float, float]], total: float,
                     window: float = 0.03, joins: list[float] = ()) -> list[Chapter] | None:
    """Move each chapter start (except the first) to the best pause near it.

    Best = long and close: pause length * (1 - distance / window), x1.5 when the pause is at a
    file join (rips are often split at chapters). Gives up (None) when more than a fifth of the
    chapters have no pause nearby."""
    win = max(30.0, total * window)

    def score(p: tuple[float, float], target: float) -> float:
        mid = (p[0] + p[1]) / 2
        s = (p[1] - p[0]) * (1 - abs(mid - target) / win)
        return s * 1.5 if any(p[0] - 1 <= j <= p[1] + 1 for j in joins) else s

    starts, misses, last = [0.0], 0, 0.0
    for c in chapters[1:]:
        near = [(s, e) for s, e in silences if abs((s + e) / 2 - c.start) <= win and (s + e) / 2 > last + 5]
        if near:
            s, e = max(near, key=lambda p: score(p, c.start))
            t = max(s, e - 0.5)  # start just before the voice comes back
        else:
            misses += 1
            t = max(c.start, last + 5)
        starts.append(t)
        last = t
    if misses > max(1, len(chapters) // 5):
        return None
    out = [Chapter(st, starts[i + 1] if i + 1 < len(starts) else total, c.title)
           for i, (st, c) in enumerate(zip(starts, chapters))]
    return out


def plan_chapters(book: Book, files: list[Path], http: Http | None,
                  cancelled: Callable[[], bool] = lambda: False) -> tuple[list[Chapter], str, float]:
    """(chapters, 'audible' / 'audible+silence' / 'files', total seconds)."""
    durations = [duration(f) for f in files]
    total = sum(durations)
    if http and book.meta.asin and total and (found := audible_chapters(http, book.meta.asin)):
        chapters, runtime = found
        if pairs := match_parts(durations, chapters):
            # the parts are the chapters: they start exactly where the files do. Audible's list stretched over a
            # recording without its author interview would be minutes off at the end
            own = chapters_from_files(files, durations)
            for i, j in pairs:
                if _GENERIC_CHAPTER_RE.match(own[i].title) and not _GENERIC_CHAPTER_RE.match(chapters[j].title):
                    own[i].title = chapters[j].title
            return own, "files", total
        diff = abs(runtime - total) / total
        if diff <= MATCH_TOLERANCE:
            return _scaled(chapters, runtime, total), "audible", total
        if diff <= SILENCE_MAX_DIFF and len(chapters) > 1 and ffmpeg():
            # another recording: Audible's titles, breaks moved to the real pauses in this one
            joins = [sum(durations[:i]) for i in range(1, len(durations))]
            snapped = snap_to_silences(_scaled(chapters, runtime, total), detect_silences(files, cancelled), total,
                                       joins=joins)
            if snapped:
                return snapped, "audible+silence", total
    return chapters_from_files(files, durations), "files", total


# -- ffmpeg ----------------------------------------------------------------
# no console window, and below-normal priority: sorting uses the PC's spare power, the PC stays smooth
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)


def _ffmeta_escape(s: str) -> str:
    return re.sub(r"([=;#\\\n])", r"\\\1", s)


def ffmetadata(chapters: list[Chapter], title: str | None) -> str:
    lines = [";FFMETADATA1"]
    if title:
        lines.append(f"title={_ffmeta_escape(title)}")
    for c in chapters:
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(c.start * 1000)}", f"END={int(c.end * 1000)}",
                  f"title={_ffmeta_escape(c.title)}"]
    return "\n".join(lines) + "\n"


def _info(path: Path, name: str) -> int:
    try:
        return int(getattr(mutagen.File(path).info, name, 0) or 0)
    except Exception:  # noqa: BLE001 - a file mutagen can't read
        return 0


def _mixed_rate(files: list[Path]) -> list[str]:
    """ffmpeg takes the first file's sample rate for the whole book: a 11 kHz first part would cut the 22 kHz
    ones down to its level. The parts differ: the highest one (never above 48 kHz, AAC's usual top)."""
    rates = {r for f in files if (r := _info(f, "sample_rate"))}
    return ["-ar", str(min(max(rates), 48000))] if len(rates) > 1 else []


def pick_bitrate(files: list[Path]) -> str:
    """The source's bitrate (AAC sounds at least as good as mp3 at the same rate), 32k..128k. Parts of different
    quality (16 and 32 kbps in one book): the better ones', when they are a quarter of the book or more - one
    128 kbps part among 48s would only make the file twice as big."""
    rates = sorted(_info(f, "bitrate") for f in files)
    kbps = rates[len(rates) * 3 // 4] // 1000 if rates else 0
    if not kbps:
        return "64k"
    return f"{next((s for s in (32, 48, 64, 96, 128) if kbps <= s + 4), 128)}k"


Progress = Callable[[float], None]  # 0..1


def convert(files: list[Path], out: Path, chapters: list[Chapter], title: str | None, total: float,
            on_progress: Progress | None = None, cancelled: Callable[[], bool] = lambda: False) -> None:
    """Encode `files` (in order) into `out` (.m4b) with chapters. Writes out.partial, then renames."""
    _run_ffmpeg(files, out, chapters, title, total, encode=True, on_progress=on_progress, cancelled=cancelled)


def rechapter(m4b: Path, out: Path, chapters: list[Chapter], title: str | None, total: float,
              cancelled: Callable[[], bool] = lambda: False) -> None:
    """Copy an m4b with new chapters - no re-encoding."""
    _run_ffmpeg([m4b], out, chapters, title, total, encode=False, cancelled=cancelled)


def audio_md5(path: Path, cancelled: Callable[[], bool] = lambda: False) -> str:
    """A checksum of the sound alone (the packets, not decoded): the same before and after new chapters or tags."""
    proc = subprocess.Popen([ffmpeg() or "ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0", "-c", "copy",
                             "-f", "md5", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                            creationflags=_NO_WINDOW)
    while True:
        try:
            out, _ = proc.communicate(timeout=0.5)
            break
        except subprocess.TimeoutExpired:
            if cancelled():
                proc.kill()
                proc.communicate()
                raise OSError("cancelled") from None
    if proc.returncode or not out.startswith("MD5="):
        raise OSError(f"can't read the audio of {path.name}")
    return out.strip()


def new_chapters(src: Path, out: Path, chapters: list[Chapter], cancelled: Callable[[], bool] = lambda: False) -> None:
    """A copy of an m4b with other chapters, everything else the same - checked: the sound, every tag, the cover
    and the chapters. An OSError (and no file) when anything differs."""
    total = duration(src)
    old = MP4(src)
    tags = dict(old.tags or {})
    try:
        rechapter(src, out, chapters, str((tags.get("\xa9nam") or [src.stem])[0]), total, cancelled)
        new = MP4(out)
        if new.tags is None:
            new.add_tags()
        new.tags.clear()
        new.tags.update(tags)
        new.save()
        got = chapters_in(out)
        if len(got) != len(chapters) or any(
                g.title != c.title.strip() or abs(g.start - c.start) > 0.1 for g, c in zip(got, chapters)):
            raise OSError("the chapters didn't get into the file as they should")
        if dict(MP4(out).tags or {}) != tags:
            raise OSError("the tags or the cover changed")
        if audio_md5(out, cancelled) != audio_md5(src, cancelled):
            raise OSError("the audio changed")
    except BaseException:
        out.unlink(missing_ok=True)
        raise


def encode_m4b(m4b: Path, out: Path, chapters: list[Chapter], title: str | None, total: float,
               on_progress: Progress | None = None, cancelled: Callable[[], bool] = lambda: False) -> None:
    """Re-encode an m4b to AAC (same bitrate, 32k..128k) with new chapters."""
    _run_ffmpeg([m4b], out, chapters, title, total, encode=True, on_progress=on_progress, cancelled=cancelled)


def _drain(stream) -> tuple[collections.deque, threading.Thread]:
    """Read ffmpeg's stderr while it runs (keeping the last lines for the error message): a pipe nobody reads
    fills up on a damaged file, and then ffmpeg - and Cancel - hang."""
    tail: collections.deque = collections.deque(maxlen=200)
    t = threading.Thread(target=lambda: tail.extend(stream), daemon=True)
    t.start()
    return tail, t


def _tail_text(tail: collections.deque, reader: threading.Thread) -> str:
    reader.join(timeout=2)
    return "".join(tail)[-500:]


def _run_ffmpeg(files, out, chapters, title, total, encode, on_progress=None, cancelled=lambda: False) -> None:
    exe = ffmpeg()
    if not exe:
        raise OSError("ffmpeg was not found - install it (winget install Gyan.FFmpeg) and restart")
    if out.exists():
        raise FileExistsError(f"already exists: {out}")
    tmp_out = out.with_name(out.name + ".partial")
    with tempfile.TemporaryDirectory() as td:
        listing = Path(td) / "files.txt"
        listing.write_text("".join("file '{}'\n".format(str(f).replace("'", "'\\''")) for f in files), encoding="utf-8")
        meta = Path(td) / "meta.txt"
        meta.write_text(ffmetadata(chapters, title), encoding="utf-8")
        cmd = [exe, "-hide_banner", "-nostdin", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
               "-i", str(meta), "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1"]
        # AAC 'fast' coder: ~2.4x faster than the default, no audible difference for speech at these bitrates
        cmd += ["-c:a", "aac", "-aac_coder", "fast", "-b:a", pick_bitrate(files), *_mixed_rate(files)] if encode \
            else ["-c", "copy"]
        cmd += ["-movflags", "+faststart", "-f", "mp4", "-progress", "pipe:1", "-loglevel", "error", str(tmp_out)]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                encoding="utf-8", errors="replace", creationflags=_NO_WINDOW)
        errors, reader = _drain(proc.stderr)
        try:
            for line in proc.stdout:
                if cancelled():
                    proc.kill()
                    break
                if line.startswith("out_time_us=") and on_progress and total:
                    try:
                        on_progress(min(1.0, int(line.split("=", 1)[1]) / 1e6 / total))
                    except ValueError:
                        pass
            proc.wait()
            if cancelled():
                raise OSError("cancelled")
            if proc.returncode != 0:
                raise OSError(f"ffmpeg failed: {_tail_text(errors, reader)}")
        except BaseException:
            proc.kill()
            tmp_out.unlink(missing_ok=True)
            raise
    os.rename(tmp_out, out)


def add_cover(m4b: Path, image: bytes) -> None:
    f = MP4(m4b)
    if f.tags is None:
        f.add_tags()
    fmt = MP4Cover.FORMAT_PNG if image[:4] == b"\x89PNG" else MP4Cover.FORMAT_JPEG
    f.tags["covr"] = [MP4Cover(image, imageformat=fmt)]
    f.save()


def embed_cover_if_bigger(path: Path, image: bytes) -> bool:
    """Put the cover into an .m4b/.m4a too (players that ignore cover.jpg), when it is bigger than the
    art already inside. True when the file was changed."""
    from .covers import image_size  # noqa: PLC0415
    if path.suffix.lower() not in (".m4b", ".m4a"):
        return False
    new = image_size(image)
    if not new:
        return False
    try:
        tags = MP4(path).tags
        old = bytes(tags["covr"][0]) if tags is not None and tags.get("covr") else None
    except Exception:  # noqa: BLE001 - not a readable MP4: leave it alone
        return False
    if old is not None and (image_size(old) or (0, 0))[0] >= new[0]:
        return False
    add_cover(path, image)
    return True


def read_chapters(m4b: Path) -> list[str]:
    """Chapter titles of an m4b (for checks and the GUI)."""
    probe = find_tool("ffprobe")
    if not probe:
        return []
    out = subprocess.run([probe, "-v", "error", "-show_chapters", "-of", "csv=p=0:nk=1", str(m4b)],
                         capture_output=True, text=True, encoding="utf-8", creationflags=_NO_WINDOW)
    return [line.rsplit(",", 1)[-1] for line in out.stdout.splitlines() if line.strip()]


def make_m4b(book: Book, out_dir: Path, http: Http | None, on_progress: Progress | None = None,
             cancelled: Callable[[], bool] = lambda: False) -> tuple[Path, str]:
    """Stand-alone conversion (no sorting): '<out_dir>/<Title>.m4b' with chapters, tags and cover.

    Returns (m4b path, 'audible' / 'files')."""
    from .covers import extract_cover  # noqa: PLC0415 - avoid an import cycle at load time
    from .planner import clean_name  # noqa: PLC0415
    from .sidecars import download  # noqa: PLC0415
    from .tagger import write_tags  # noqa: PLC0415

    files = audio_files_in_order(book)
    chapters, source, total = plan_chapters(book, files, http)
    out = Path(out_dir) / f"{clean_name(book.meta.title or files[0].stem)}.m4b"
    out.parent.mkdir(parents=True, exist_ok=True)
    convert(files, out, chapters, book.meta.title, total, on_progress=on_progress, cancelled=cancelled)
    write_tags(out, book, whole_book=True)
    cover = extract_cover(book)
    image = cover[0] if cover else None
    if image is None and book.meta.cover_url:
        try:
            image = download(book.meta.cover_url)
        except OSError:
            pass
    if image:
        add_cover(out, image)
    return out, source


# -- xHE-AAC (Audible's newer codec) -------------------------------------------
# Audiobookshelf's bundled ffmpeg 5.1 cannot decode xHE-AAC ("Audio object type 42 is not
# implemented"), so such files never show up in ABS. Re-encoding to plain AAC fixes that.

def is_xhe_aac(path: Path) -> bool:
    probe = find_tool("ffprobe")
    if not probe or path.suffix.lower() not in (".m4b", ".m4a", ".mp4", ".aac"):
        return False
    out = subprocess.run([probe, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=profile",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, creationflags=_NO_WINDOW)
    return any(k in out.stdout.lower() for k in ("xhe", "usac"))


def _probe_kbps(path: Path) -> int:
    """The audio bitrate in kbit/s; ffprobe first (mutagen reads 0 for xHE-AAC), then mutagen."""
    probe = find_tool("ffprobe")
    if probe:
        out = subprocess.run([probe, "-v", "error", "-select_streams", "a:0", "-show_entries",
                              "stream=bit_rate:format=bit_rate", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, creationflags=_NO_WINDOW)
        for value in out.stdout.replace(",", "\n").split():
            if value.isdigit() and int(value) > 0:
                return int(value) // 1000
    try:
        return (mutagen.File(path).info.bitrate or 0) // 1000
    except Exception:  # noqa: BLE001
        return 0


def _probe_rate(path: Path) -> int:
    probe = find_tool("ffprobe")
    if not probe:
        return 0
    out = subprocess.run([probe, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=sample_rate",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, creationflags=_NO_WINDOW)
    return int(out.stdout.strip()) if out.stdout.strip().isdigit() else 0


def reencode_aac(src: Path, out: Path, cancelled: Callable[[], bool] = lambda: False) -> None:
    """Plain AAC copy of src (chapters, tags and cover kept) written to out (must not exist)."""
    exe = ffmpeg()
    if not exe:
        raise OSError("ffmpeg was not found - install it (winget install Gyan.FFmpeg) and restart")
    if out.exists():
        raise FileExistsError(f"already exists: {out}")
    kbps = max(64, min(128, _probe_kbps(src) or 96))
    tmp = out.with_name(out.name + ".partial")
    audio = out.with_name(out.name + ".audio.m4a")
    if is_xhe_aac(src):
        # ffmpeg loses ~24% of xHE-AAC packets (dropouts): Windows decodes, ffmpeg only copies chapters/tags
        from .xhe import windows_decode_to_aac  # noqa: PLC0415
        windows_decode_to_aac(src, audio, kbps, _probe_rate(src), cancelled)
        cmd = [exe, "-hide_banner", "-nostdin", "-y", "-v", "error", "-i", str(audio), "-i", str(src),
               "-map", "0:a:0", "-c", "copy", "-map_metadata", "1", "-map_chapters", "1",
               "-movflags", "+faststart", "-f", "mp4", str(tmp)]
    else:
        cmd = [exe, "-hide_banner", "-nostdin", "-y", "-v", "error", "-i", str(src), "-map", "0:a:0",
               "-map_metadata", "0", "-map_chapters", "0", "-c:a", "aac", "-aac_coder", "fast", "-b:a", f"{kbps}k",
               "-movflags", "+faststart", "-f", "mp4", str(tmp)]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", creationflags=_NO_WINDOW)
    errors, reader = _drain(proc.stderr)
    while proc.poll() is None:
        if cancelled():
            proc.kill()
            proc.wait()
            tmp.unlink(missing_ok=True)
            audio.unlink(missing_ok=True)  # the decoded audio too
            raise OSError("cancelled")
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass
    audio.unlink(missing_ok=True)
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise OSError(f"ffmpeg failed: {_tail_text(errors, reader)}")
    try:
        cover = MP4(src).tags.get("covr") if MP4(src).tags else None
        if cover:
            add_cover(tmp, bytes(cover[0]))
    except Exception:  # noqa: BLE001 - the cover is nice to have
        pass
    os.rename(tmp, out)


def audio_files_in_order(book: Book) -> list[Path]:
    files = sorted(book.files, key=lambda f: natural_key(str(f.relative_to(book.folder) if book.folder else f.name)))
    return reading_order(files)


_OWN_NUMBER_RE = re.compile(r"^\W*(\d{1,4})(?!\d)")
_CHAPTER_NUMBER_RE = re.compile(r"(?i)\b(?:chapter|kapitel)[\s_]*0*(\d{1,3})(?!\d)")
_FRONT_RE = re.compile(r"(?i)\b(?:prologue?|opening credits|foreword|preface|introduction|dedication|epigraph|"
                       r"förord|inledning)\b")
_BACK_RE = re.compile(r"(?i)\b(?:epilogue?|afterword|end credits|closing credits|acknowledge?ments|appendix|glossary|"
                      r"about the author|efterord)\b")


def reading_order(files: list[Path]) -> list[Path]:
    """'Chapter 01 ... Chapter 41, Prologue' sorts the prologue last, and '03 Chapter 11' (numbered wrong) lands
    after chapter 2. When every name says which chapter it is and none is missing, that's the order; names that
    count themselves without a gap or a double keep theirs, and so does everything else."""
    if len(files) < 3 or len({f.parent for f in files}) > 1:
        return files
    names = [f.stem.replace("_", " ") for f in files]
    own = [_OWN_NUMBER_RE.match(n) for n in names]
    if all(own) and len({int(m.group(1)) for m in own}) == len(files):
        return files
    keys = []
    for n in names:
        if m := _CHAPTER_NUMBER_RE.search(n):
            keys.append((1, int(m.group(1))))
        elif _FRONT_RE.search(n):
            keys.append((0, 0))
        elif _BACK_RE.search(n):
            keys.append((2, 0))
        else:
            return files  # 'Interlude', 'Part Two': where it belongs, only the names' order can say
    numbers = sorted(k[1] for k in keys if k[0] == 1)
    if len(numbers) < 2 or numbers != list(range(numbers[0], numbers[0] + len(numbers))) or numbers[0] > 1:
        return files
    return [f for _, _, f in sorted(zip(keys, range(len(files)), files), key=lambda x: x[:2])]
