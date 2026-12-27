import contextlib
import ctypes
import hashlib
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from dwmt.errors import Infra
from dwmt.messages import t

WINDOWS = os.name == "nt"

if WINDOWS:
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                   wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

    READ_ATTRIBUTES, SHARE_ALL, OPEN_EXISTING, BACKUP_SEMANTICS = 0x80, 7, 3, 0x02000000
    EPOCH = 116444736000000000

    class FileTimes(ctypes.Structure):
        _fields_ = [(name, ctypes.c_int64) for name in ("created", "accessed", "written", "changed")]
        _fields_ += [("attributes", wintypes.DWORD)]
else:
    import fcntl


def home():
    chosen = os.environ.get("DWMT_HOME")
    if chosen:
        return Path(chosen).resolve()
    if WINDOWS:
        return Path.home() / ".dwmt"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "dwmt"

    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "dwmt"


def change_time(path, info):
    if not WINDOWS:
        return info.st_ctime_ns
    handle = kernel.CreateFileW(str(path), READ_ATTRIBUTES, SHARE_ALL, None, OPEN_EXISTING, BACKUP_SEMANTICS, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    times = FileTimes()
    try:
        if not kernel.GetFileInformationByHandleEx(handle, 0, ctypes.byref(times), ctypes.sizeof(times)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)

    return (times.changed - EPOCH) * 100 if times.changed else 0


def process_started(pid):
    if WINDOWS:
        return windows_started(pid)
    if sys.platform.startswith("linux"):
        try:
            text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        except (FileNotFoundError, ProcessLookupError):
            return 0
        fields = text.rsplit(")", 1)[1].split()

        return 0 if fields[0] in ("Z", "X") else int(fields[19])
    result = subprocess.run(["ps", "-o", "stat=,lstart=", "-p", str(pid)], capture_output=True, text=True,
                            env=dict(os.environ, LC_ALL="C"))
    line = result.stdout.strip()
    if not line or line.startswith("Z"):
        return 0

    return int(hashlib.sha256(line.split(None, 1)[1].encode()).hexdigest()[:12], 16)


def started_at(pid):
    if WINDOWS:
        return windows_started(pid) / 10_000_000 - 11644473600
    if sys.platform.startswith("linux"):
        boot = next(line for line in Path("/proc/stat").read_text(encoding="utf-8").splitlines() if line.startswith("btime "))

        return int(boot.split()[1]) + process_started(pid) / os.sysconf("SC_CLK_TCK")
    result = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, check=True,
                            env=dict(os.environ, LC_ALL="C"))

    return time.mktime(time.strptime(result.stdout.strip()))


def windows_started(pid):
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return 0
    try:
        code = wintypes.DWORD()
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel.GetExitCodeProcess(handle, ctypes.byref(code)) or code.value != 259:
            return 0
        if not kernel.GetProcessTimes(handle, *[ctypes.byref(item) for item in times]):
            raise Infra(t("os_error", call="GetProcessTimes", subject=pid, code=ctypes.get_last_error()))
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
    finally:
        kernel.CloseHandle(handle)


def free_mb():
    if WINDOWS:
        return windows_free_mb()
    if sys.platform.startswith("linux"):
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
        raise Infra(t("os_error", call="read", subject="/proc/meminfo", code="no MemAvailable"))
    result = subprocess.run(["vm_stat"], capture_output=True, text=True, check=True)
    page = int(result.stdout.split("page size of ")[1].split()[0])
    pages = 0
    for line in result.stdout.splitlines():
        name, _, value = line.partition(":")
        if name in ("Pages free", "Pages inactive", "Pages speculative", "Pages purgeable"):
            pages += int(value.strip().rstrip("."))

    return pages * page // 1048576


def windows_free_mb():
    class Memory(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("load", wintypes.DWORD)] + [(name, ctypes.c_ulonglong) for name in
                    ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")]

    memory = Memory()
    memory.length = ctypes.sizeof(memory)
    if not kernel.GlobalMemoryStatusEx(ctypes.byref(memory)):
        raise Infra(t("os_error", call="GlobalMemoryStatusEx", subject="", code=ctypes.get_last_error()))

    return memory.available // 1048576


def kill_with_parent(process):
    class Basic(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64), ("flags", wintypes.DWORD),
                    ("min_set", ctypes.c_size_t), ("max_set", ctypes.c_size_t), ("active", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("basic", Basic), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    job = kernel.CreateJobObjectW(None, None)
    limits = Extended()
    limits.basic.flags = 0x2000
    if not job or not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
        raise Infra(t("os_error", call="SetInformationJobObject", subject=process.pid, code=ctypes.get_last_error()))
    if not kernel.AssignProcessToJobObject(job, int(process._handle)) and process.poll() is None:
        raise Infra(t("os_error", call="AssignProcessToJobObject", subject=process.pid, code=ctypes.get_last_error()))

    return job


def spawn(command, cwd, limit, tick, capture=True, env=None):
    pipe = subprocess.PIPE if capture else None
    executable = shutil.which(command[0]) or command[0]
    try:
        process = subprocess.Popen([executable, *command[1:]], cwd=cwd, stdout=pipe, stderr=pipe, env=env,
                                   text=True, encoding="utf-8", errors="replace", start_new_session=not WINDOWS)
    except OSError as error:
        raise Infra(t("spawn_failed", command=command, folder=cwd, error=error))
    job = kill_with_parent(process) if WINDOWS else None

    def stop():
        if WINDOWS:
            kernel.CloseHandle(job)
        else:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)

    remaining = limit
    try:
        while True:
            try:
                out, err = process.communicate(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                tick()
                remaining -= 0.2
                if remaining <= 0:
                    stop()
                    process.communicate()
                    raise Infra(t("spawn_timeout", command=" ".join(command[:4]), limit=limit))
    except BaseException:
        if remaining > 0:
            stop()
        raise
    if WINDOWS:
        kernel.CloseHandle(job)

    return process.returncode, out or "", err or ""


@contextlib.contextmanager
def mutex(path):
    key = hashlib.sha256(str(path).lower().encode()).hexdigest()[:24]
    if not WINDOWS:
        folder = home() / "guards"
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / key).open("w") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            yield
        return
    name = "check-" + key
    handle = kernel.CreateMutexW(None, False, name)
    if not handle:
        raise Infra(t("os_error", call="CreateMutexW", subject=name, code=ctypes.get_last_error()))
    try:
        waited = kernel.WaitForSingleObject(handle, 60000)
        if waited not in (0, 0x80):
            raise Infra(t("os_error", call="WaitForSingleObject", subject=path, code=waited))
        try:
            yield
        finally:
            kernel.ReleaseMutex(handle)
    finally:
        kernel.CloseHandle(handle)
