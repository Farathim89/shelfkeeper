"""xHE-AAC -> plain AAC with Windows' own decoder.

ffmpeg (even 8.x) can't decode all of xHE-AAC: about a quarter of the packets fail ("AAC USAC eSBR ...
not implemented") and the result has dropouts. Windows 10/11 ship Fraunhofer's xHE-AAC decoder in Media
Foundation, so the audio is transcoded by Windows (the WinRT MediaTranscoder) and ffmpeg only copies the
original's chapters and tags back in - no second encode.

The MediaTranscoder is called straight from Python through ctypes (combase.dll, part of Windows): no
script host and no extra process, because antivirus programs treat hidden scripts as an attack.
"""
from __future__ import annotations

import ctypes
import os
import threading
import time
import uuid
from ctypes import POINTER, byref, c_int, c_long, c_ubyte, c_uint, c_ulong, c_void_p, c_wchar_p
from pathlib import Path
from typing import Callable


class _GUID(ctypes.Structure):
    _fields_ = [("data1", c_ulong), ("data2", ctypes.c_ushort), ("data3", ctypes.c_ushort), ("data4", c_ubyte * 8)]

    @classmethod
    def of(cls, text: str) -> _GUID:
        u = uuid.UUID(text)
        return cls(u.time_low, u.time_mid, u.time_hi_version, (c_ubyte * 8)(*u.bytes[8:]))


# interface ids and vtable slots from the Windows SDK headers (0-2 IUnknown, 3-5 IInspectable)
_IID_ASYNC_INFO = _GUID.of("00000036-0000-0000-c000-000000000046")       # IAsyncInfo
_IID_FILE_STATICS = _GUID.of("5984c710-daf2-43c8-8bb4-a4d3eacfd03f")     # IStorageFileStatics
_IID_FOLDER_STATICS = _GUID.of("08f327ff-85d5-48b9-aee9-28511e339f9f")   # IStorageFolderStatics
_IID_PROFILE_STATICS = _GUID.of("197f352c-2ede-4a45-a896-817a4854f8fe")  # IMediaEncodingProfileStatics
_IID_TRANSCODER = _GUID.of("190c99d2-a0aa-4d34-86bc-eed1b12c2f5b")       # IMediaTranscoder
_QUERY, _RELEASE = 0, 2
_GET_FILE_FROM_PATH = 6          # IStorageFileStatics.GetFileFromPathAsync
_GET_FOLDER_FROM_PATH = 6        # IStorageFolderStatics.GetFolderFromPathAsync
_CREATE_FILE = 7                 # IStorageFolder.CreateFileAsync(name, options)
_CREATE_M4A = 6                  # IMediaEncodingProfileStatics.CreateM4a
_PUT_AUDIO, _GET_AUDIO = 6, 7    # IMediaEncodingProfile
_PUT_BITRATE, _PUT_SAMPLE_RATE = 6, 10  # IAudioEncodingProperties
_PREPARE_FILE = 19               # IMediaTranscoder.PrepareFileTranscodeAsync
_CAN_TRANSCODE, _FAILURE_REASON, _TRANSCODE = 6, 7, 8  # IPrepareTranscodeResult
_STATUS, _ERROR_CODE, _CANCEL = 7, 8, 9  # IAsyncInfo
_OP_RESULTS = 8                  # IAsyncOperation<T>.GetResults
_ACTION_RESULTS = 10             # IAsyncActionWithProgress<T>.GetResults
_STARTED, _CANCELED, _ERROR = 0, 2, 3  # AsyncStatus (1 = Completed)
_RO_INIT_MULTITHREADED = 1
_REPLACE_EXISTING = 1            # CreationCollisionOption
_QUALITY_HIGH = 1                # AudioEncodingQuality
_FAILURES = {1: "Unknown", 2: "InvalidProfile", 3: "CodecNotFound"}  # TranscodeFailureReason


class _Cancelled(Exception):
    pass


def _hr(code: int) -> str:
    code &= 0xFFFFFFFF
    text = ctypes.FormatError(code - (1 << 32) if code & 0x80000000 else code)  # FormatError takes a C int
    return f"0x{code:08X} {text.strip()}"


def _combase():
    lib = ctypes.WinDLL("combase")
    for name, restype, argtypes in (
            ("RoInitialize", c_long, [c_int]),
            ("RoUninitialize", None, []),
            ("WindowsCreateString", c_long, [c_wchar_p, c_uint, POINTER(c_void_p)]),
            ("WindowsDeleteString", c_long, [c_void_p]),
            ("RoGetActivationFactory", c_long, [c_void_p, POINTER(_GUID), POINTER(c_void_p)]),
            ("RoActivateInstance", c_long, [c_void_p, POINTER(c_void_p)])):
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = restype, argtypes
    return lib


def _call(obj: c_void_p, slot: int, what: str, argtypes: list, *args) -> None:
    """Call method number `slot` of a COM interface; a failed HRESULT raises OSError."""
    vtable = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    hr = ctypes.WINFUNCTYPE(c_long, c_void_p, *argtypes)(vtable[slot])(obj, *args)
    if hr < 0:
        raise OSError(f"{what} failed ({_hr(hr)})")


def _out(obj: c_void_p, slot: int, what: str, argtypes: list = (), *args) -> c_void_p:
    """Call a method whose last parameter receives an interface pointer, and return that pointer."""
    result = c_void_p()
    _call(obj, slot, what, [*argtypes, POINTER(c_void_p)], *args, byref(result))
    if not result:
        raise OSError(f"{what} gave nothing back")
    return result


def _release(obj: c_void_p) -> None:
    vtable = ctypes.cast(obj, POINTER(POINTER(c_void_p))).contents
    ctypes.WINFUNCTYPE(c_ulong, c_void_p)(vtable[_RELEASE])(obj)


def _wait(op: c_void_p, what: str, stop: threading.Event) -> None:
    """Wait for a WinRT async operation (polls IAsyncInfo; cancels it when `stop` is set)."""
    info = _out(op, _QUERY, what, [POINTER(_GUID)], byref(_IID_ASYNC_INFO))
    try:
        status, asked, delay = c_int(), False, 0.005
        while True:
            _call(info, _STATUS, what, [POINTER(c_int)], byref(status))
            if status.value != _STARTED:
                break
            if stop.is_set() and not asked:
                _call(info, _CANCEL, what, [])
                asked = True
            time.sleep(delay)
            delay = min(delay * 2, 0.25)
        if status.value == _CANCELED:
            raise _Cancelled(f"{what} was cancelled")
        if status.value == _ERROR:
            code = c_long()
            _call(info, _ERROR_CODE, what, [POINTER(c_long)], byref(code))
            raise OSError(f"{what} failed ({_hr(code.value)})")
    finally:
        _release(info)
    if stop.is_set():
        raise _Cancelled(f"{what} was cancelled")


def _transcode(src: Path, dst: Path, bitrate: int, rate: int, stop: threading.Event) -> None:
    """src -> AAC-LC m4a at dst (bitrate in bit/s, rate 0 = Windows' choice). Runs on its own thread."""
    api = _combase()
    hr = api.RoInitialize(_RO_INIT_MULTITHREADED)
    if hr < 0:
        raise OSError(f"Windows Runtime start failed ({_hr(hr)})")
    held: list[c_void_p] = []       # interface pointers, released at the end
    strings: list[c_void_p] = []    # HSTRINGs, deleted at the end

    def keep(ptr: c_void_p) -> c_void_p:
        held.append(ptr)
        return ptr

    def hstring(text: str) -> c_void_p:
        h = c_void_p()
        code = api.WindowsCreateString(text, len(text.encode("utf-16-le")) // 2, byref(h))
        if code < 0:
            raise OSError(f"text for Windows failed ({_hr(code)})")
        strings.append(h)
        return h

    def factory(cls: str, iid: _GUID) -> c_void_p:
        ptr = c_void_p()
        code = api.RoGetActivationFactory(hstring(cls), byref(iid), byref(ptr))
        if code < 0 or not ptr:
            raise OSError(f"{cls} is not available ({_hr(code)})")
        return keep(ptr)

    def result(op: c_void_p, what: str) -> c_void_p:
        keep(op)
        _wait(op, what, stop)
        return keep(_out(op, _OP_RESULTS, what))

    try:
        files = factory("Windows.Storage.StorageFile", _IID_FILE_STATICS)
        folders = factory("Windows.Storage.StorageFolder", _IID_FOLDER_STATICS)
        profiles = factory("Windows.Media.MediaProperties.MediaEncodingProfile", _IID_PROFILE_STATICS)
        what = "opening the audiobook"
        source = result(_out(files, _GET_FILE_FROM_PATH, what, [c_void_p], hstring(str(src))), what)
        what = "opening the target folder"
        folder = result(_out(folders, _GET_FOLDER_FROM_PATH, what, [c_void_p], hstring(str(dst.parent))), what)
        what = "creating the new file"
        target = result(_out(folder, _CREATE_FILE, what, [c_void_p, c_int], hstring(dst.name), _REPLACE_EXISTING),
                        what)
        profile = keep(_out(profiles, _CREATE_M4A, "the AAC profile", [c_int], _QUALITY_HIGH))
        audio = keep(_out(profile, _GET_AUDIO, "the AAC profile"))
        _call(audio, _PUT_BITRATE, "setting the bitrate", [c_uint], bitrate)
        if rate > 0:
            _call(audio, _PUT_SAMPLE_RATE, "setting the sample rate", [c_uint], rate)
        _call(profile, _PUT_AUDIO, "the AAC profile", [c_void_p], audio)
        instance = c_void_p()
        code = api.RoActivateInstance(hstring("Windows.Media.Transcoding.MediaTranscoder"), byref(instance))
        if code < 0 or not instance:
            raise OSError(f"Windows' MediaTranscoder is not available ({_hr(code)})")
        keep(instance)
        transcoder = keep(_out(instance, _QUERY, "the MediaTranscoder", [POINTER(_GUID)], byref(_IID_TRANSCODER)))
        what = "preparing the conversion"
        prepared = result(_out(transcoder, _PREPARE_FILE, what, [c_void_p, c_void_p, c_void_p],
                               source, target, profile), what)
        can = c_ubyte()
        _call(prepared, _CAN_TRANSCODE, what, [POINTER(c_ubyte)], byref(can))
        if not can.value:
            reason = c_int()
            _call(prepared, _FAILURE_REASON, what, [POINTER(c_int)], byref(reason))
            raise OSError(f"Windows can't decode this file: {_FAILURES.get(reason.value, reason.value)}")
        action = keep(_out(prepared, _TRANSCODE, "the conversion"))
        _wait(action, "the conversion", stop)
        _call(action, _ACTION_RESULTS, "the conversion", [])  # the conversion's own error, if it had one
    finally:
        for ptr in reversed(held):
            _release(ptr)
        for h in strings:
            api.WindowsDeleteString(h)
        api.RoUninitialize()


def _remove(path: Path) -> None:
    """Delete a half-made file; Windows may hold it a moment after a cancelled conversion."""
    for _ in range(50):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            time.sleep(0.1)
    path.unlink(missing_ok=True)


def windows_decode_to_aac(src: Path, dst: Path, bitrate_kbps: int, sample_rate: int = 0,
                          cancelled: Callable[[], bool] = lambda: False) -> None:
    """Transcode src (e.g. xHE-AAC) to AAC-LC m4a at dst with Windows' Media Foundation."""
    if os.name != "nt":
        raise OSError("xHE-AAC needs Windows' decoder (Windows 10/11)")
    src, dst = Path(os.path.abspath(src)), Path(os.path.abspath(dst))  # Windows wants full paths
    stop = threading.Event()
    errors: list[BaseException] = []

    def work() -> None:
        try:
            # a thread of its own: its COM apartment is ours, whatever thread asked for the conversion
            _transcode(src, dst, bitrate_kbps * 1000, sample_rate, stop)
        except BaseException as e:  # noqa: BLE001 - handed to the asking thread
            errors.append(e)

    worker = threading.Thread(target=work, name="xhe-aac-decode", daemon=True)
    worker.start()
    while worker.is_alive():
        if not stop.is_set() and cancelled():
            stop.set()
        worker.join(0.5)
    if stop.is_set():
        _remove(dst)
        raise OSError("cancelled")
    if errors or not dst.is_file() or dst.stat().st_size == 0:
        _remove(dst)
        detail = str(errors[0]) if errors else "no audio came out"
        raise OSError(f"Windows could not convert the xHE-AAC audio: {detail[-300:]}")
