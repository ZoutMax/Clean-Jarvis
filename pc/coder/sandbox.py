"""Runs one command of the Coder in a Windows sandbox. Python stdlib only (ctypes), Windows 10 or later.

Two layers, both enforced by Windows itself:
  * its own standard local user (made by setup.ps1), so nothing runs as the service (LocalSystem);
  * an AppContainer per space: a process in it reaches only what names its container: its own space folder, plus Windows and
    Program Files (read). A standard user alone would not do: folders and drives often let every signed-in user read or write.
    Network: the internet only. The home network and this PC's own ports (127.0.0.1) are closed for it.
A job object ends every process of the command together, and limits memory, processor share and the number of processes.
Everything fails closed: when a layer cannot be made, the command does not run."""
import ctypes
import os
import shutil
import threading
import time
from ctypes import wintypes as w

advapi = ctypes.WinDLL("advapi32", use_last_error=True)
kernelbase = ctypes.WinDLL("kernelbase", use_last_error=True)
kernel = ctypes.WinDLL("kernel32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
userenv = ctypes.WinDLL("userenv", use_last_error=True)

INTERNET_CLIENT = "S-1-15-3-1"


class SandboxError(Exception):
    """The sandbox could not be made; nothing ran."""


class _Attr(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", w.DWORD)]


class _Caps(ctypes.Structure):
    _fields_ = [("AppContainerSid", ctypes.c_void_p), ("Capabilities", ctypes.POINTER(_Attr)), ("CapabilityCount", w.DWORD), ("Reserved", w.DWORD)]


class _Startup(ctypes.Structure):
    _fields_ = [("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR), ("lpTitle", w.LPWSTR), ("dwX", w.DWORD), ("dwY", w.DWORD),
                ("dwXSize", w.DWORD), ("dwYSize", w.DWORD), ("dwXCountChars", w.DWORD), ("dwYCountChars", w.DWORD), ("dwFillAttribute", w.DWORD),
                ("dwFlags", w.DWORD), ("wShowWindow", w.WORD), ("cbReserved2", w.WORD), ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", w.HANDLE), ("hStdOutput", w.HANDLE), ("hStdError", w.HANDLE), ("lpAttributeList", ctypes.c_void_p)]


class _Proc(ctypes.Structure):
    _fields_ = [("hProcess", w.HANDLE), ("hThread", w.HANDLE), ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD)]


class _Profile(ctypes.Structure):
    _fields_ = [("dwSize", w.DWORD), ("dwFlags", w.DWORD), ("lpUserName", w.LPWSTR), ("lpProfilePath", w.LPWSTR), ("lpDefaultPath", w.LPWSTR),
                ("lpServerName", w.LPWSTR), ("lpPolicyPath", w.LPWSTR), ("hProfile", w.HANDLE)]


class _Security(ctypes.Structure):
    _fields_ = [("nLength", w.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", w.BOOL)]


class _Basic(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", w.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t), ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]


class _Extended(ctypes.Structure):
    _fields_ = [("Basic", _Basic), ("Io", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class _Cpu(ctypes.Structure):
    _fields_ = [("ControlFlags", w.DWORD), ("CpuRate", w.DWORD)]


H, P, B = w.HANDLE, ctypes.c_void_p, w.BOOL
for lib, name, res, args in (
        (kernel, "CloseHandle", B, [H]), (kernel, "CreatePipe", B, [P, P, P, w.DWORD]), (kernel, "SetHandleInformation", B, [H, w.DWORD, w.DWORD]),
        (kernel, "CreateJobObjectW", H, [P, w.LPCWSTR]), (kernel, "SetInformationJobObject", B, [H, ctypes.c_int, P, w.DWORD]),
        (kernel, "TerminateJobObject", B, [H, w.UINT]), (kernel, "WaitForSingleObject", w.DWORD, [H, w.DWORD]),
        (kernel, "GetExitCodeProcess", B, [H, P]), (kernel, "ReadFile", B, [H, P, w.DWORD, P, P]), (kernel, "WriteFile", B, [H, P, w.DWORD, P, P]),
        (kernel, "InitializeProcThreadAttributeList", B, [P, w.DWORD, w.DWORD, P]), (kernel, "LocalFree", P, [P]),
        (kernel, "UpdateProcThreadAttribute", B, [P, w.DWORD, ctypes.c_size_t, P, ctypes.c_size_t, P, P]),
        (kernel, "DeleteProcThreadAttributeList", None, [P]),
        (kernel, "GetCurrentProcess", H, []), (advapi, "OpenProcessToken", B, [H, w.DWORD, P]),
        (kernelbase, "CreateAppContainerToken", B, [H, P, P]),
        (advapi, "CreateProcessAsUserW", B, [H, w.LPCWSTR, w.LPWSTR, P, P, B, w.DWORD, P, w.LPCWSTR, P, P]),
        (advapi, "LogonUserW", B, [w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, w.DWORD, w.DWORD, P]),
        (advapi, "DuplicateTokenEx", B, [H, w.DWORD, P, ctypes.c_int, ctypes.c_int, P]),
        (advapi, "ConvertSidToStringSidW", B, [P, P]), (advapi, "ConvertStringSidToSidW", B, [w.LPCWSTR, P]), (advapi, "FreeSid", P, [P]),
        (advapi, "ConvertStringSecurityDescriptorToSecurityDescriptorW", B, [w.LPCWSTR, w.DWORD, P, P]),
        (user32, "CreateWindowStationW", H, [w.LPCWSTR, w.DWORD, w.DWORD, P]), (user32, "GetProcessWindowStation", H, []),
        (user32, "SetProcessWindowStation", B, [H]), (user32, "CreateDesktopW", H, [w.LPCWSTR, P, P, w.DWORD, w.DWORD, P]),
        (userenv, "LoadUserProfileW", B, [H, P]),
        (userenv, "DeriveAppContainerSidFromAppContainerName", ctypes.c_long, [w.LPCWSTR, P])):
    fn = getattr(lib, name)
    fn.restype, fn.argtypes = res, args


def _need(ok, what):
    if not ok:
        raise SandboxError("%s failed (Windows error %d)" % (what, ctypes.get_last_error()))


def container_sid(name: str) -> str:
    """The SID of the container with this name, always the same for the same name (nothing is registered)."""
    sid, text = ctypes.c_void_p(), w.LPWSTR()
    if userenv.DeriveAppContainerSidFromAppContainerName(name, ctypes.byref(sid)) != 0:
        raise SandboxError("no container SID")
    try:
        _need(advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)), "ConvertSidToStringSid")
        out = text.value
        kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
        return out
    finally:
        advapi.FreeSid(sid)


def logon(user: str, password: str):
    """A primary token of the Coder's own local user."""
    tok, prim = w.HANDLE(), w.HANDLE()
    _need(advapi.LogonUserW(user, ".", password, 3, 0, ctypes.byref(tok)), "LogonUser")
    try:
        _need(advapi.DuplicateTokenEx(tok, 0x02000000, None, 2, 1, ctypes.byref(prim)), "DuplicateTokenEx")
    finally:
        kernel.CloseHandle(tok)
    return prim


def load_profile(token, user: str):
    """Loads the user's own Windows profile (made the first time) and returns its handle. Without it the user's registry is the shared
    default one, which a container cannot read, and PowerShell does not start. The profile's folder stays closed for the container."""
    info = _Profile(dwSize=ctypes.sizeof(_Profile), dwFlags=1, lpUserName=user)   # 1: no messages on a screen
    _need(userenv.LoadUserProfileW(token, ctypes.byref(info)), "LoadUserProfile")
    return info.hProfile


_desk = {}
_desk_lock = threading.Lock()


def _desktop() -> str:
    """An invisible desktop of the Coder's own, made once: many programs do not start without one, and they must not get the
    desktop of the person who is signed in."""
    with _desk_lock:
        if not _desk:
            sd = ctypes.c_void_p()
            _need(advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW("D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;WD)(A;;GA;;;AC)S:(ML;;NW;;;LW)", 1,
                                                                              ctypes.byref(sd), None), "desktop rights")
            sa = _Security(ctypes.sizeof(_Security), sd, False)
            name, old = "JarvisCoder%d" % os.getpid(), user32.GetProcessWindowStation()
            station = user32.CreateWindowStationW(name, 0, 0x10000000, ctypes.byref(sa))
            _need(station, "window station")
            try:
                _need(user32.SetProcessWindowStation(station), "window station")
                desk = user32.CreateDesktopW("coder", None, None, 0, 0x10000000, ctypes.byref(sa))
                _need(desk, "desktop")
            finally:
                user32.SetProcessWindowStation(old)
                kernel.LocalFree(sd)
            _desk.update(name=name + "\\coder", keep=(station, desk))
        return _desk["name"]


def _contained(base, package, capability):
    """base's token inside the container. Made directly: CreateProcess's own way needs a registered profile per user."""
    out = w.HANDLE()
    cap = (_Attr * 1)(_Attr(capability, 4))
    caps = _Caps(package, cap, 1, 0)
    _need(kernelbase.CreateAppContainerToken(base, ctypes.byref(caps), ctypes.byref(out)), "the container token")
    return out


def _pipe(child_reads: bool):
    sa = _Security(ctypes.sizeof(_Security), None, True)
    r, wr = w.HANDLE(), w.HANDLE()
    _need(kernel.CreatePipe(ctypes.byref(r), ctypes.byref(wr), ctypes.byref(sa), 0), "CreatePipe")
    kernel.SetHandleInformation(wr if child_reads else r, 1, 0)   # our end is not inherited
    return r, wr


def _job(memory_mb: int, processes: int, cpu_percent: int):
    job = kernel.CreateJobObjectW(None, None)
    _need(job, "CreateJobObject")
    lim = _Extended()
    lim.Basic.LimitFlags = 0x2000 | 0x200 | 0x8 | 0x400   # kill on close, job memory, active processes, no error dialogs
    lim.Basic.ActiveProcessLimit = processes
    lim.JobMemoryLimit = memory_mb * 1048576
    ok = kernel.SetInformationJobObject(job, 9, ctypes.byref(lim), ctypes.sizeof(lim))
    if ok:
        cpu = _Cpu(0x1 | 0x4, max(1, min(100, cpu_percent)) * 100)   # hard cap
        ok = kernel.SetInformationJobObject(job, 15, ctypes.byref(cpu), ctypes.sizeof(cpu))
    if not ok:
        err = ctypes.get_last_error()
        kernel.CloseHandle(job)
        raise SandboxError("job limits failed (Windows error %d)" % err)
    return job


def run(cmdline: str, cwd: str, env: dict, container: str, *, exe=None, stdin: bytes = b"", timeout: float = 60, max_output: int = 200000, token=None,
        memory_mb: int = 4096, processes: int = 64, cpu_percent: int = 50, min_free_mb: int = 0) -> dict:
    """Runs cmdline in the container (as token's user when given) and returns exit_code, output (stdout and stderr together),
    truncated and stopped ("" / "time" / "disk"). Output above max_output is read and dropped, so the command does not hang."""
    handles, sids = [], []

    def keep(h):
        handles.append(h)
        return h

    def close(h):
        if h in handles:
            handles.remove(h)
            kernel.CloseHandle(h)

    def sid(text):
        s = ctypes.c_void_p()
        _need(advapi.ConvertStringSidToSidW(text, ctypes.byref(s)), "ConvertStringSidToSid")
        sids.append(s)
        return s

    attrs = None
    try:
        in_r, in_w = map(keep, _pipe(True))
        out_r, out_w = map(keep, _pipe(False))
        job = keep(_job(memory_mb, processes, cpu_percent))
        base = token
        if base is None:   # no user of its own: this process's own token, in the container
            base = w.HANDLE()
            _need(advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x02000000, ctypes.byref(base)), "OpenProcessToken")
            keep(base)
        boxed = keep(_contained(base, sid(container), sid(INTERNET_CLIENT)))
        size = ctypes.c_size_t()
        kernel.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))
        buf = ctypes.create_string_buffer(size.value)
        _need(kernel.InitializeProcThreadAttributeList(buf, 2, 0, ctypes.byref(size)), "attribute list")
        attrs = buf
        inherit = (w.HANDLE * 2)(in_r, out_w)
        jobs = (w.HANDLE * 1)(job)
        for key, val in ((0x20002, inherit), (0x2000D, jobs)):   # only these handles, born in the job
            _need(kernel.UpdateProcThreadAttribute(buf, 0, key, ctypes.byref(val), ctypes.sizeof(val), None, None), "process attribute")
        si = _Startup()
        si.cb, si.dwFlags = ctypes.sizeof(si), 0x100
        si.hStdInput, si.hStdOutput, si.hStdError = in_r, out_w, out_w
        si.lpAttributeList = ctypes.cast(buf, ctypes.c_void_p)
        si.lpDesktop = _desktop()
        block = ctypes.create_unicode_buffer("".join("%s=%s\0" % kv for kv in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0")
        flags = 0x80000 | 0x08000000 | 0x400 | 0x4000   # extended start info, no window, unicode environment, below normal
        pi, line = _Proc(), ctypes.create_unicode_buffer(cmdline)
        ok = advapi.CreateProcessAsUserW(boxed, exe, line, None, None, True, flags, block, cwd, ctypes.byref(si), ctypes.byref(pi))
        _need(ok, "start in the sandbox")
        proc = keep(w.HANDLE(pi.hProcess))
        kernel.CloseHandle(pi.hThread)
        close(in_r)
        close(out_w)
        got, state = bytearray(), {"cut": False}

        def reader():
            chunk, n = ctypes.create_string_buffer(65536), w.DWORD()
            while kernel.ReadFile(out_r, chunk, 65536, ctypes.byref(n), None) and n.value:
                room = max_output - len(got)
                got.extend(chunk.raw[:min(n.value, max(room, 0))])
                if n.value > room:
                    state["cut"] = True

        def writer():
            pos, n = 0, w.DWORD()
            while pos < len(stdin) and kernel.WriteFile(in_w, stdin[pos:pos + 65536], len(stdin[pos:pos + 65536]), ctypes.byref(n), None):
                pos += n.value
            close(in_w)

        threads = [threading.Thread(target=f, daemon=True) for f in (reader, writer)]
        for t in threads:
            t.start()
        end, stopped = time.monotonic() + timeout, ""
        while kernel.WaitForSingleObject(proc, 500) == 0x102:
            if time.monotonic() >= end:
                stopped = "time"
            elif min_free_mb and shutil.disk_usage(cwd).free < min_free_mb * 1048576:
                stopped = "disk"
            if stopped:
                break
        kernel.TerminateJobObject(job, 1)   # also what the command left running in the background
        kernel.WaitForSingleObject(proc, 5000)
        code = w.DWORD()
        kernel.GetExitCodeProcess(proc, ctypes.byref(code))
        for t in threads:
            t.join(5)
        return {"exit_code": None if stopped else ctypes.c_int32(code.value).value, "output": bytes(got), "truncated": state["cut"], "stopped": stopped}
    finally:
        if attrs is not None:
            kernel.DeleteProcThreadAttributeList(attrs)
        for h in list(handles):
            kernel.CloseHandle(h)
        for s in sids:
            kernel.LocalFree(s)
