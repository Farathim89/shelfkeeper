"""xHE-AAC fix: Windows' own decoder (the WinRT MediaTranscoder, called through ctypes) - no script host.

There is no xHE-AAC sample here (Windows has no xHE encoder to make one), so the Windows path runs on a
plain AAC tone: the same MediaTranscoder call an xHE file goes through.
"""
import ast
import os
import re
import subprocess
import warnings
from pathlib import Path

import pytest
from mutagen.mp4 import MP4

from app.core import m4b
from app.core.xhe import windows_decode_to_aac

ROOT = Path(__file__).resolve().parents[1]
needs_windows_ffmpeg = pytest.mark.skipif(os.name != "nt" or not m4b.ffmpeg(),
                                          reason="needs Windows' decoder and ffmpeg")
SCRIPT_HOSTS = re.compile(r"powershell|pwsh|wscript|cscript|mshta|executionpolicy|cmd\.exe|\.(ps1|vbs|bat|cmd)\b",
                          re.IGNORECASE)


def test_the_app_runs_no_script_hosts():
    """Antivirus programs treat hidden PowerShell / VBScript / batch files as an attack: no code string in
    the app may name one (comments and docstrings about 'the PowerShell sorter' are fine)."""
    found = []
    for f in ROOT.joinpath("app").rglob("*.py"):
        with warnings.catch_warnings():  # cli.py's old "\B" escape warning is not this test's business
            warnings.simplefilter("ignore")
            tree = ast.parse(f.read_text(encoding="utf-8"))
        docs = {id(n.body[0].value) for n in ast.walk(tree)
                if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
        found += [f"{f.name}:{n.lineno}: {n.value[:60]!r}" for n in ast.walk(tree)
                  if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs
                  and SCRIPT_HOSTS.search(n.value)]
    assert not found, found


def _tone(path: Path, seconds: float = 5, chapters: bool = False) -> Path:
    cmd = [m4b.ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}"]
    if chapters:
        meta = path.with_suffix(".txt")
        meta.write_text(m4b.ffmetadata([m4b.Chapter(0, 2, "One"), m4b.Chapter(2, seconds, "Two")], "Tone Book"),
                        encoding="utf-8")
        cmd += ["-i", str(meta), "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1"]
    subprocess.run([*cmd, "-ac", "2", "-c:a", "aac", "-b:a", "96k", str(path)], check=True)
    return path


def _mean_volume(path: Path) -> float:
    out = subprocess.run([m4b.ffmpeg(), "-hide_banner", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stderr
    return float(re.search(r"mean_volume: (-?[\d.]+) dB", out).group(1))


@needs_windows_ffmpeg
def test_windows_converts_to_plain_aac(tmp_path):
    src = _tone(tmp_path / "tone.m4a")
    dst = tmp_path / "out 🧹.m4a"  # a name Windows must get as UTF-16 with a surrogate pair
    windows_decode_to_aac(src, dst, 64, 44100)
    info = MP4(dst).info
    assert info.codec.startswith("mp4a.40.") and info.sample_rate == 44100
    assert abs(info.length - 5) < 0.2
    assert _mean_volume(dst) > -40, "the converted audio is silent"


@needs_windows_ffmpeg
def test_a_cancelled_conversion_leaves_nothing(tmp_path):
    src, dst = _tone(tmp_path / "tone.m4a"), tmp_path / "out.m4a"
    with pytest.raises(OSError, match="cancelled"):
        windows_decode_to_aac(src, dst, 64, cancelled=lambda: True)
    assert not dst.exists()


@pytest.mark.skipif(os.name != "nt", reason="needs Windows' decoder")
def test_a_file_windows_cannot_read_is_refused(tmp_path):
    src, dst = tmp_path / "broken.m4b", tmp_path / "out.m4a"
    src.write_bytes(b"not audio" * 100)
    with pytest.raises(OSError, match="Windows could not convert"):
        windows_decode_to_aac(src, dst, 64)
    assert not dst.exists()
    with pytest.raises(OSError, match="cannot find the file"):
        windows_decode_to_aac(tmp_path / "missing.m4b", dst, 64)


@needs_windows_ffmpeg
def test_the_xhe_branch_keeps_chapters_tags_and_cover(tmp_path, monkeypatch):
    src = _tone(tmp_path / "book.m4b", chapters=True)
    cover = tmp_path / "cover.jpg"
    subprocess.run([m4b.ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "color=red:s=16x16", "-frames:v", "1",
                    str(cover)], check=True)
    m4b.add_cover(src, cover.read_bytes())
    monkeypatch.setattr(m4b, "is_xhe_aac", lambda p: p == src)  # the xHE path, on a plain AAC tone
    out = tmp_path / "book.aac-lc.m4b"
    m4b.reencode_aac(src, out)
    assert m4b.read_chapters(out) == ["One", "Two"]
    tags = MP4(out).tags
    assert tags["©nam"] == ["Tone Book"] and bytes(tags["covr"][0]) == cover.read_bytes()
    assert abs(MP4(out).info.length - 5) < 0.2
    assert sorted(p.name for p in tmp_path.iterdir()) == ["book.aac-lc.m4b", "book.m4b", "book.txt", "cover.jpg"]
