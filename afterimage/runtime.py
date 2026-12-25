"""Process ownership and opt-in measurements. No service discovery or global process control."""
from __future__ import annotations

import ctypes as ct
import os
import subprocess as sp
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .media import HIDDEN


class Busy(RuntimeError):
    pass


@contextmanager
def exclusive(home, name="worker"):
    """OS locks vanish on process exit, including a crash. Never infer ownership from a PID."""
    path = Path(home) / f"{name}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        try:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, BlockingIOError) as exc:
            raise Busy("已有处理进程，或无法锁定资料库") from exc
        yield


def busy(home, name="worker"):
    try:
        with exclusive(home, name):
            return False
    except Busy:
        return True


def _own_child(process):
    """Make a private kill-on-close Windows job for exactly this new child and its children."""
    from ctypes import wintypes as wt

    class Limits(ct.Structure):
        _fields_ = [("process_time", ct.c_int64), ("job_time", ct.c_int64),
                    ("flags", wt.DWORD), ("min", ct.c_size_t), ("max", ct.c_size_t),
                    ("active", wt.DWORD), ("affinity", ct.c_size_t),
                    ("priority", wt.DWORD), ("scheduling", wt.DWORD)]

    class Extended(ct.Structure):
        _fields_ = [("basic", Limits), ("io", ct.c_uint64 * 6), ("memory", ct.c_size_t * 4)]

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wt.HANDLE
    handle = kernel.CreateJobObjectW(None, None)
    if not handle:
        raise ct.WinError(ct.get_last_error())
    job = wt.HANDLE(handle)
    params = Extended()
    params.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not (kernel.SetInformationJobObject(job, 9, ct.byref(params), ct.sizeof(params))
            and kernel.AssignProcessToJobObject(job, wt.HANDLE(int(process._handle)))):
        error = ct.get_last_error()
        kernel.CloseHandle(job)
        raise ct.WinError(error)
    return lambda: kernel.CloseHandle(job)


class Child:
    def __init__(self, argv, cwd=None, *, pipes=False):
        stream = sp.PIPE if pipes else sp.DEVNULL
        self.proc = sp.Popen(argv, cwd=cwd, creationflags=HIDDEN, stdin=stream,
                             stdout=stream, stderr=sp.DEVNULL)
        try:
            self.release = _own_child(self.proc) if os.name == "nt" else lambda: None
        except BaseException:
            if self.proc.poll() is None:
                self.proc.terminate()
            self.proc.wait()
            raise

    def close(self):
        try:
            if self.proc.poll() is None:
                self.proc.terminate()
            try:
                self.proc.wait(timeout=8)
            except sp.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=8)
        finally:
            self.release()


def peak_ram(process=None):
    """Lifetime peak working set. Keep model and worker peaks separate."""
    if os.name != "nt":
        return None
    from ctypes import wintypes as wt
    values = (ct.c_size_t * 10)()
    handle = wt.HANDLE(int(process._handle) if process else -1)
    if ct.windll.psapi.GetProcessMemoryInfo(handle, values, ct.sizeof(values)):
        return round(values[1] / 1048576, 1)
    return None


class Meter:
    """GPU sampling is explicitly requested and reports device totals, including other programs."""
    def __init__(self, gpu=False):
        self.gpu = gpu
        self.peak = self.baseline = None
        self.last = 0.
        self.model_ram = None
        self._lock = threading.Lock()
        self.tick()

    def tick(self, child=None):
        ram = peak_ram(child.proc) if child else None
        sample = False
        with self._lock:
            if ram:
                self.model_ram = max(self.model_ram or 0., ram)
            now = time.monotonic()
            if self.gpu and now - self.last >= .8:
                self.last = now
                sample = True
        if not sample:
            return
        try:
            result = sp.check_output(["nvidia-smi", "--query-gpu=memory.used",
                                      "--format=csv,noheader,nounits"], creationflags=HIDDEN,
                                     stderr=sp.DEVNULL, timeout=3)
            value = sum(map(int, result.splitlines()))
            with self._lock:
                if self.baseline is None:
                    self.baseline = value
                self.peak = max(self.peak or 0, value)
        except (OSError, ValueError, sp.SubprocessError):
            with self._lock:
                self.gpu = False

    def report(self):
        with self._lock:
            return {"worker_peak_mib": peak_ram(), "model_peak_mib": self.model_ram,
                    "device_start_mib": self.baseline, "device_sampled_peak_mib": self.peak}
