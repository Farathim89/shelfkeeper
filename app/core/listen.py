"""Who reads this audiobook? When no shop and no tag says so, listen to how the book opens: 'narrated by Eric
Sandvold', 'this is Cameron Beierle reading...'.

ffmpeg does the listening (its 'whisper' filter, in the full Windows builds from 8.0 on) with a speech model
of 148 MB that is downloaded once, when the option is switched on in Settings. Nothing leaves this PC.

A name is written as it sounds ('Cameron Byerly'), so it is compared with the narrators you already have and
those of the author's other books, then looked up at Audible. A name nobody knows is kept as heard, with a
note that says so.
"""
from __future__ import annotations

import functools
import hashlib
import os
import re
import subprocess
import urllib.request
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable, Iterable

from ..portable import PORTABLE, profile_dir
from .text import fold

SPEECH_DIR = PORTABLE / "speech" if PORTABLE is not None else profile_dir("LOCALAPPDATA") / "speech"
MODEL = "ggml-base.en.bin"  # English only
MODEL_URL = f"https://huggingface.co/ggerganov/whisper.cpp/resolve/main/{MODEL}"
MODEL_SHA256 = "a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002"
MODEL_MB = 148
OPENING = 100  # seconds from the start; when nothing is said there, the same from the end ('This has been...')
ALIKE = 0.78  # 'Cameron Byerly' / 'Cameron Beierle' = 0.81

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)

_WORD = r"(?:[A-Z]\.(?:\s?[A-Z]\.)*|(?:Mc|Mac|O'|D'|De|Le|La|Van|St\.\s)?[A-Z][a-z\u00c0-\u024f]+(?:[-'][A-Z]?[a-z]+)?)"
_NAME = rf"{_WORD}(?:\s(?:(?:de|van|von|der|la|del|di)\s)?{_WORD}){{1,3}}"
_NAMES = rf"(?P<names>{_NAME}(?:(?:,\s(?:and\s)?|\sand\s|\swith\s){_NAME}){{0,5}})"
_SAID = (
    re.compile(rf"\b(?:[Nn]arrated|[Rr]ead|Red|[Pp]erformed|[Nn]arration)[.,]?\s(?:for\syou\s|aloud\s)?by[,:]?\s{_NAMES}"),
    re.compile(rf"\b(?:[Tt]his\sis|I'm|I\sam|[Mm]y\sname\sis)\s{_NAMES},?\s(?:reading|narrating|your\s(?:narrator|reader))\b"),
    re.compile(rf"\b[Yy]our\s(?:narrator|reader)\sis\s{_NAMES}"),
    re.compile(rf"\b[Nn]arrator,?\s{_NAMES}"),
)
_BY_AUTHOR_RE = re.compile(r"(?i)\b(?:narrated|read|performed)\s(?:for\syou\s)?by\sthe\sauthor\b")
_NOT_A_PERSON_RE = re.compile(r"(?i)\b(?:audio|audible|studios?|productions?|books?|inc|press|publishing|publishers?|media|cast|"
                              r"recorded|recording|random|house|company|chapter|part|prologue|copyright|library|series)\b")

# the full stop after a name isn't always heard: 'performed by Matthew Bridges Prolog The Never-Ending...'
_NEXT_SENTENCE_RE = re.compile(r"\s(?:Prolog(?:ue)?|Chapter|Part|Book|Volume|Act|Copyright|Text|The|There(?:'s)?|This|That|It|He|She|"
                               r"They|We|You|In|On|At|When|What|Once|My|His|Her|Produced|Published|Directed)\b.*")


@dataclass
class Heard:
    names: list[str]
    sure: bool  # every name is one that exists (your library, Audible); else spelled by ear
    heard: list[str]  # the names as they sounded
    said: str   # the words it was found in


def model_ready() -> bool:
    return (SPEECH_DIR / MODEL).is_file()


@functools.lru_cache(maxsize=4)
def can_listen(ffmpeg: str | None) -> bool:
    """Has this ffmpeg the speech filter? (gyan.dev's 'full' builds do, the smaller 'essentials' don't.)"""
    if not ffmpeg:
        return False
    try:
        r = subprocess.run([ffmpeg, "-hide_banner", "-h", "filter=whisper"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=30, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return False
    return "queue" in r.stdout


def download_model(on_progress: Callable[[int, int], None] | None = None,
                   cancelled: Callable[[], bool] = lambda: False) -> Path:
    """The speech model from whisper.cpp's page on huggingface.co, checked against its published SHA-256."""
    SPEECH_DIR.mkdir(parents=True, exist_ok=True)
    target, digest = SPEECH_DIR / MODEL, hashlib.sha256()
    partial = target.with_name(MODEL + ".partial")
    try:
        with urllib.request.urlopen(urllib.request.Request(MODEL_URL, headers={"User-Agent": "Shelfkeeper"}),
                                    timeout=60) as r, open(partial, "wb") as out:
            total, done = int(r.headers.get("Content-Length") or 0), 0
            while chunk := r.read(1 << 20):
                if cancelled():
                    raise OSError("cancelled")
                out.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                if on_progress:
                    on_progress(done, total)
        if digest.hexdigest() != MODEL_SHA256:
            raise OSError("the downloaded speech model does not match its published checksum - not installed")
        os.replace(partial, target)
    finally:
        partial.unlink(missing_ok=True)
    return target


def transcribe(ffmpeg: str, audio: Path, seconds: int = OPENING, from_end: bool = False, start: float = 0) -> str:
    """The words spoken in the first seconds of a file (or the last, or from `start` on); '' when it can't be read."""
    where = ["-sseof", f"-{seconds}"] if from_end else [*(["-ss", f"{start:.2f}"] if start else []), "-t", str(seconds)]
    # run inside SPEECH_DIR: a filter option can't hold 'C:\\...' without layers of escaping
    cmd = [ffmpeg, "-v", "error", "-nostdin", *where, "-i", str(Path(audio).absolute()), "-map", "0:a:0", "-af",
           f"aresample=16000,whisper=model={MODEL}:language=en:queue=20:use_gpu=false:destination=-:format=text",
           "-f", "null", "-"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=SPEECH_DIR,
                           timeout=180, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return ""
    return " ".join(r.stdout.split())


def names_said(text: str, authors: Iterable[str] = ()) -> tuple[list[str], str]:
    """(the readers named in a spoken credit, the words around it)."""
    if m := _BY_AUTHOR_RE.search(text):
        return list(authors), m[0]
    for pattern in _SAID:
        for m in pattern.finditer(text):
            names = [n.strip(" ,") for n in re.split(r",\s(?:and\s)?|\sand\s|\swith\s", m["names"])]
            if len(names) > 1 and re.match(r"\s(?:was|is|were|has|had)\b", text[m.end():]):
                names.pop()  # 'Narrated by John Beryl, Hal Tenney was unavailable to continue'
            names = [_NEXT_SENTENCE_RE.sub("", n) for n in names]
            names = [n for n in names if " " in n and not _NOT_A_PERSON_RE.search(n)]
            if names:
                return list(dict.fromkeys(names)), text[max(0, m.start() - 20):m.end() + 10].strip()
    return [], ""


def _alike(a: str, b: str) -> float:
    return SequenceMatcher(None, fold(a).replace(" ", ""), fold(b).replace(" ", "")).ratio()


def sound(name: str) -> str:
    """The consonants, roughly as they sound: 'Aaron Reiman' and 'Erin Rieman' are both 'rnrmn'."""
    s = re.sub(r"[^a-z]", "", fold(name)).replace("ph", "f").replace("ck", "k")
    s = re.sub(r"[aeiouyh]", "", s.translate(str.maketrans("cqzw", "kksv")))
    return re.sub(r"(.)\1+", r"\1", s)


def spelled(name: str, known: Iterable[str]) -> str | None:
    """'Cameron Byerly' -> 'Cameron Beierle', when exactly one known narrator sounds that much like it."""
    known = list(dict.fromkeys(known))
    for k in known:
        if fold(k) == fold(name):
            return k
    same = [k for k in known if len(sound(k)) >= 3 and sound(k) == sound(name) and _alike(name, k) >= 0.6]
    if len(same) == 1:
        return same[0]
    near = sorted(((_alike(name, k), k) for k in known), reverse=True)[:2]
    if not near or near[0][0] < ALIKE or len(near) == 2 and near[0][0] - near[1][0] < 0.05:
        return None
    return near[0][1]


def heard_narrators(ffmpeg: str, files: list[Path], authors: list[str], known: Iterable[str],
                    exists: Callable[[str], str | None] = lambda name: None) -> Heard | None:
    """Listen to the opening, then the ending. known: narrators to compare with; exists(name): the same name as a
    shop spells it, or None."""
    known = list(known)
    for audio, from_end in ((files[0], False), (files[-1], True)):
        names, said = names_said(transcribe(ffmpeg, audio, from_end=from_end), authors)
        if not names:
            continue
        out, sure = [], True
        for n in names:
            words = n.split()  # 'Cliff Kirk Rain': the name may end earlier
            real = next((k for i in range(len(words), 1, -1) for k in known if fold(k) == fold(" ".join(words[:i]))), None) \
                or exists(n) or spelled(n, known)
            sure = sure and real is not None
            out.append(real or n)
        return Heard(list(dict.fromkeys(out)), sure, names, said)
    return None
