"""Reliable process shutdown helpers (Windows).

yt-dlp downloads HLS/DASH fragments with a ``ThreadPoolExecutor``.  CPython
joins those worker threads during interpreter shutdown, so a slow or stalled
fragment request can keep ``UniversalDL.exe`` alive in the background for up to
``socket_timeout`` (30 s) or longer after the window has already closed.
``hard_exit`` ends the process immediately once state has been saved instead of
waiting for abandoned network threads.

``contain_child_processes`` places the app in a Windows Job Object with
``KILL_ON_JOB_CLOSE`` so helper processes that are still running at exit (for
example an ffmpeg merge) are terminated by Windows with the app.
"""

from __future__ import annotations

import ctypes
import os
import sys

_JOB_HANDLE = None
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000


class _JobBasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JobExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobBasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def hard_exit(code: int = 0) -> None:
    """End the process now without waiting for non-daemon worker threads.

    Call this only after configuration, queue and history have been saved.
    Flushes console streams when they exist and returns never.
    """
    try:
        if sys.stdout is not None:
            sys.stdout.flush()
        if sys.stderr is not None:
            sys.stderr.flush()
    except Exception:
        pass
    os._exit(int(code) & 0xFF)


def contain_child_processes() -> bool:
    """Tie helper processes to this process's lifetime (Windows only).

    Returns True when the Job Object was applied.  Failure is harmless: the
    app keeps working without containment.
    """
    global _JOB_HANDLE
    if os.name != "nt":
        return False
    if _JOB_HANDLE:
        return True
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.SetInformationJobObject.restype = ctypes.c_int
        kernel32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        kernel32.AssignProcessToJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        kernel32.CloseHandle.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return False
        info = _JobExtendedLimitInformation()
        info.BasicLimitInformation.LimitFlags = (
            _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        configured = kernel32.SetInformationJobObject(
            ctypes.c_void_p(job),
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        assigned = configured and kernel32.AssignProcessToJobObject(
            ctypes.c_void_p(job), kernel32.GetCurrentProcess()
        )
        if assigned:
            _JOB_HANDLE = job
            return True
        kernel32.CloseHandle(ctypes.c_void_p(job))
    except Exception:
        pass
    return False
