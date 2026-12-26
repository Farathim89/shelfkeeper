"""Folders and options. The defaults are neutral (shareable); the real folders are chosen in
Settings (asked on first run) and saved to %APPDATA%\\Shelfkeeper\\settings.json."""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from .portable import PORTABLE, profile_dir

log = logging.getLogger(__name__)

# portable mode (a Shelfkeeper-data folder next to the exe): everything lives in there
SETTINGS_FILE = PORTABLE / "settings.json" if PORTABLE is not None else profile_dir("APPDATA") / "settings.json"
DEFAULT_BASE = Path.home() / "Shelfkeeper"


@dataclass
class Folders:
    # Neutral defaults for a fresh install (the first-run Settings dialog asks for real folders).
    # Sorted output goes to a staging folder OUTSIDE every library; the user moves books in by hand.
    audio_incoming: Path = DEFAULT_BASE / "Incoming" / "AudioBooks"
    books_incoming: Path | None = DEFAULT_BASE / "Incoming" / "Books"  # optional: one Incoming is enough
    audio_sorted: Path = DEFAULT_BASE / "Sorted" / "AudioBooks"
    books_sorted: Path = DEFAULT_BASE / "Sorted" / "Books"
    review: Path = DEFAULT_BASE / "Sorted" / "Review"
    duplicates: Path = DEFAULT_BASE / "Sorted" / "Duplicates"  # extra copies moved out of Incoming
    auto_move_duplicates: bool = True  # after a sort: extra copies / books the library has leave Incoming
    done: Path = DEFAULT_BASE / "Sorted" / "Done"  # originals of sorted books + their leftover cover/metadata
    move_originals: bool = False  # sorting MOVES the originals out of Incoming (else copies, keeps them)
    keep_done: bool = True  # Move mode keeps old copies + leftovers in Done (off: Recycle Bin, or deleted for good)
    done_days: int = 0  # Done\<day> folders older than this go to the Recycle Bin (0 = keep forever)
    # Online-lookup cache, run history (undo) and the processed list.
    state: Path = PORTABLE / "state" if PORTABLE is not None else profile_dir("LOCALAPPDATA")
    audible_region: str = "us"
    storytel_locale: str = "se"   # Storytel is asked for Swedish-looking books and when Audible finds nothing
    # Extra online sources (like Audiobookshelf's): they only fill gaps - description, cover, year, ISBN.
    use_storytel: bool = True
    use_itunes: bool = True
    use_google_books: bool = True
    use_openlibrary: bool = True
    google_books_key: str = ""    # optional; without it Google often answers "too many requests"
    listen_narrators: bool = False  # no narrator anywhere: listen to the book's opening (core.listen)
    use_mangadex: bool = True     # official volume covers for manga
    abs_url: str = ""             # your Audiobookshelf, e.g. http://localhost:13378/audiobookshelf (Tools > Sort collections)
    abs_api_key: str = ""         # ABS: Settings > API Keys (or Users > your user > API token)
    fandom_wikis: str = ""        # "One Piece = onepiece.fandom.com" lines: volume titles from Fandom wikis
    fandom_auto: bool = False     # also try <series>.fandom.com for series not in the list
    swedish_sorted: Path | None = None  # Swedish audiobooks go here when set (else with the others)
    write_tags: bool = True  # write the corrected metadata into the sorted files
    theme: str = "Gold (dark)"  # colour theme of the window
    to_m4b: bool = False     # sorting turns multi-file audiobooks into one chaptered .m4b
    redo_m4b: bool = False   # sorting remakes books that already are ONE .m4b (see m4b_codec)
    m4b_codec: str = "copy"  # redo_m4b: "copy" = keep the audio, only Audible's chapters; "aac" = re-encode to AAC
    # xHE-AAC -> plain AAC (ABS can't play xHE). Decoded by Windows' own xHE decoder - ffmpeg loses ~24%
    # of the packets (dropouts) - so on other systems the conversion is refused instead.
    fix_xhe_aac: bool = True
    workers: int = 0  # books sorted at once (0 = auto: about one per 3 CPU cores, at most 8)
    play_test: str = "full"  # new/edited audio files are play-tested: "full" (whole file), "quick" (3 spots), "off"
    auto_minutes: int = 0    # watch mode: scan + sort sure books every N minutes (0 = off)
    # AI for the unsure books (core.ai): "off", "ollama" (on this PC) or "claude" (your Anthropic API key)
    ai_mode: str = "off"
    ai_url: str = "http://localhost:11434"   # Ollama
    ai_model: str = "qwen2.5:14b"             # Ollama model
    ai_claude_model: str = "claude-haiku-4-5-20251001"
    ai_api_key: str = ""                      # Anthropic API key (Claude)
    ai_auto_apply: bool = True                # a sure answer is used right away (else it waits for Accept)
    ai_min_confidence: int = 85               # "sure" = at least this many % confident
    split_audio: bool = True        # AudioBooks Sorted\Light Novels, \Audiobooks
    audio_ln_dir: str = "Light Novels"
    audio_dir: str = "Audiobooks"
    split_books: bool = True        # Books Sorted\Manga, \Light Novels, \EBooks, \Comics
    manga_dir: str = "Manga"
    light_novel_dir: str = "Light Novels"
    ebook_dir: str = "EBooks"
    comic_dir: str = "Comics"
    extra_sources: list[Path] = field(default_factory=list)   # scanned besides the two Incoming folders
    # Library folders (e.g. Audiobookshelf's): the app never writes there - sorting, tools, nothing.
    protected: list[Path] = field(default_factory=list)

    def is_protected(self, path: Path) -> bool:
        p = os.path.normcase(str(path))
        for folder in self.protected:
            f = os.path.normcase(str(folder)).rstrip("\\/")
            if p == f or p.startswith(f + os.sep):
                return True
        return False

    @property
    def sorted_root(self) -> Path:
        """The one Sorted folder: AudioBooks\\, Books\\ and Svenska\\ are inside it."""
        return self.audio_sorted.parent

    def set_sorted_root(self, root: Path) -> None:
        self.audio_sorted, self.books_sorted = root / "AudioBooks", root / "Books"
        if self.swedish_sorted is not None:  # Swedish audiobooks apart: inside Sorted too
            self.swedish_sorted = root / "Svenska"

    @property
    def sources(self) -> list[Path]:
        return [p for p in (self.audio_incoming, self.books_incoming, *self.extra_sources) if p]

    @property
    def kind_dirs(self) -> list[str]:
        return [self.manga_dir, self.light_novel_dir, self.ebook_dir, self.comic_dir]

    def library_roots(self) -> list[Path]:
        """Every folder whose sub-folders are author folders (for one spelling per author/series)."""
        roots = [self.audio_sorted, *([self.swedish_sorted] if self.swedish_sorted else [])]
        if self.split_audio:
            roots += [self.audio_sorted / self.audio_ln_dir, self.audio_sorted / self.audio_dir]
        if self.split_books:
            roots += [self.books_sorted / d for d in self.kind_dirs]
        roots.append(self.books_sorted)
        # your libraries too (only READ - their spelling, series and kind folders count): 'Toradora!'
        for lib in self.protected:
            if "podcast" in str(lib).lower() or not Path(lib).is_dir():
                continue
            roots.append(Path(lib))
            try:
                roots += [d for d in Path(lib).iterdir() if d.is_dir() and _kind_dir_name(d.name)]
            except OSError:
                pass
        return roots


def _kind_dir_name(name: str) -> bool:
    """'Audiobooks - Light Novels', 'Manga', 'EBooks'... (a library's kind folder, not an author)."""
    n = name.lower()
    return any(k in n for k in ("light novel", "manga", "comic", "ebook", "audiobook")) or n == "books"


def load_folders(path: Path = SETTINGS_FILE) -> Folders:
    folders = Folders()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return folders
    except ValueError:
        # a damaged file is not a first run: keep it (the next save would overwrite it with defaults)
        broken = path.with_name(f"{path.name}.broken-{time.strftime('%Y%m%d-%H%M%S')}")
        try:
            path.replace(broken)
            log.warning("settings file was damaged - kept as %s, starting from defaults", broken.name)
        except OSError:
            pass
        return folders
    base = path.parent  # a relative path in a settings file is inside that file's own (portable) folder
    for f in fields(Folders):
        if f.name not in data:
            continue
        value, default = data[f.name], getattr(folders, f.name)
        if f.name in ("swedish_sorted", "books_incoming"):  # optional - empty is 'not used', never '.'
            value = _portable_path(value, base) if value else None
        elif isinstance(default, list):
            value = [_portable_path(v, base) for v in value]
        elif isinstance(default, Path):
            value = _portable_path(value, base)
        elif isinstance(default, bool):
            value = bool(value)
        elif isinstance(default, int):
            value = int(value)
        setattr(folders, f.name, value)
    if "done" not in data:  # older settings: next to the Duplicates folder
        folders.done = folders.duplicates.parent / "Done"
    return folders


def _portable_path(value, base: Path | None = None) -> Path:
    """A relative path in portable settings is inside the Shelfkeeper-data folder (it moves with it) - the
    folder of the settings file, also when a script loads that file from elsewhere (never the current folder)."""
    p = Path(value)
    if p.is_absolute():
        return p
    root = base if base is not None else PORTABLE
    return root / p if root is not None else p


def _saved_path(p: Path) -> str:
    """Portable mode: paths inside Shelfkeeper-data are saved relative, so the folder can move (USB, other PC)."""
    if PORTABLE is not None:
        try:
            return str(Path(p).resolve().relative_to(PORTABLE.resolve()))
        except ValueError:
            pass
    return str(p)


def save_folders(folders: Folders, path: Path = SETTINGS_FILE) -> None:
    def plain(v):
        if isinstance(v, list):
            return [_saved_path(x) for x in v]
        return _saved_path(v) if isinstance(v, Path) else v
    data = {k: plain(v) for k, v in asdict(folders).items()}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")  # never a half-written settings file
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
