"""Contain the Workbench selector and the tool processes it launches."""

import ctypes
import os
import signal
import subprocess
import sys
import threading
from ctypes import wintypes

# Popen on Windows does not expose the primary thread for a suspended launch.
# Start a launcher that cannot create descendants until it belongs to our Job.
_WINDOWS_LAUNCHER = """
import subprocess, sys
if sys.stdin.buffer.read(1) == b'1':
    sys.exit(subprocess.call(sys.argv[1:], stdin=subprocess.DEVNULL))
"""


class SelectorProcess:
    def __init__(self):
        self.process: subprocess.Popen | None = None
        self._job: _WindowsJob | None = None
        self._attached = False
        self._lock = threading.Lock()
        self._cancelled = False

    def __enter__(self):
        return self

    def launch(self, command: list[str], **kwargs) -> subprocess.Popen:
        if os.name == "nt":
            self._job = _WindowsJob()
            self.process = subprocess.Popen(
                [sys.executable, "-I", "-S", "-c", _WINDOWS_LAUNCHER, *command], stdin=subprocess.PIPE, **kwargs,
            )
            self._job.attach(self.process.pid)
            self._attached = True
            with self.process.stdin as ready:
                ready.write("1")
            self.process.stdin = None
        else:
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, start_new_session=True, **kwargs)
        return self.process

    def cancel(self) -> None:
        """Signal just this launch; safe under the Workbench lock, with no wait."""
        with self._lock:
            if self._cancelled:
                return
            if self._job is not None:
                self._job.close()  # Kill every member of the private Windows Job.
                if self.process is not None and not self._attached:
                    self.process.kill()  # A launcher that did not receive permission to start.
            elif self.process is not None:
                try:
                    os.killpg(self.process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            self._cancelled = True

    def __exit__(self, *_exc):
        try:
            self.cancel()
        finally:
            if self.process is not None:
                # Owners always close pipes and reap outside the Workbench lock.
                with self.process:
                    pass


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("per_process_user_time", ctypes.c_int64), ("per_job_user_time", ctypes.c_int64),
        ("flags", wintypes.DWORD), ("min_working_set", ctypes.c_size_t), ("max_working_set", ctypes.c_size_t),
        ("active_processes", wintypes.DWORD), ("affinity", ctypes.c_size_t),
        ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD),
    ]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("basic", _BasicLimits), ("io_counters", ctypes.c_uint64 * 6),
        ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
        ("peak_process_memory", ctypes.c_size_t), ("peak_job_memory", ctypes.c_size_t),
    ]


class _WindowsJob:
    """An unnamed Job, without breakaway or a handle inherited by the child."""

    def __init__(self):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)

        def bind(name, result, *args):
            fn = getattr(kernel, name)
            fn.argtypes, fn.restype = args, result
            return fn

        handle, dword, boolean, pointer = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, ctypes.c_void_p
        self._close = bind("CloseHandle", boolean, handle)
        self._open_process = bind("OpenProcess", handle, dword, boolean, dword)
        self._assign = bind("AssignProcessToJobObject", boolean, handle, handle)
        create = bind("CreateJobObjectW", handle, pointer, wintypes.LPCWSTR)
        set_information = bind("SetInformationJobObject", boolean, handle, ctypes.c_int, pointer, dword)
        self._handle = create(None, None)
        if not self._handle:
            raise ctypes.WinError(ctypes.get_last_error())
        limits = _ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not set_information(self._handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.get_last_error()
            self.close()
            raise ctypes.WinError(error)

    def attach(self, pid: int) -> None:
        process = self._open_process(0x0100 | 0x0001, False, pid)  # PROCESS_SET_QUOTA | PROCESS_TERMINATE
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if not self._assign(self._handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            self._close(process)

    def close(self) -> None:
        if self._handle:
            if not self._close(self._handle):
                raise ctypes.WinError(ctypes.get_last_error())
            self._handle = None
