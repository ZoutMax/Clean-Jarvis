"""The PC side of the Coder tool set (kit step 716): files, commands, Python, pip and git in a closed workspace. Stdlib only, Windows.

It runs as a part of the PC's service supervisor (or as a service of its own) and is called by JARVIS (coder_api.py) over HTTP.
Config coder.json next to this script (written by setup.ps1):
  {"port": 8906, "bind": "0.0.0.0", "allow_from": ["<address of Home Assistant>"], "key_file": "...", "workspace": "...\\\\workspace",
   "user": "<local user>", "user_password_file": "...", "log_file": "...\\\\coder.log"}
Every person has a space of their own: workspace\\<space id>, with its own container (sandbox.py), so one person's programs cannot
read another's. The assistant's files are touched only from inside that sandbox too, so a link or junction it makes leads nowhere.

  GET  /health            {"ok": true}, no key
  POST /v1/<op>           header X-Jarvis-Key, JSON {"space": "<16 hex>", ...}; ops: info list read write delete run python pip git
                          and for the virtual machines named in coder.json (machines.py): machines machine_plan machine_do machine_job
Limits: LIMITS below, each can be set in coder.json. Every call is one line in the log."""
import hmac
import json
import logging
import logging.handlers
import os
import re
import select
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import machines  # noqa: E402
import sandbox  # noqa: E402

LIMITS = {"timeout_s": 60, "max_timeout_s": 300, "output_bytes": 60000, "file_bytes": 8 * 1048576, "space_mb": 5120, "min_free_mb": 20480,
          "memory_mb": 4096, "processes": 64, "cpu_percent": 50, "parallel": 2}
CONF = {}
LOG = logging.getLogger("coder")
MACHINES = machines.Machines(None, LOG)   # none until coder.json names some
SPACE = re.compile(r"[0-9a-f]{16}")
PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9._,-]+\])?((==|>=|<=|~=|!=|<|>)[A-Za-z0-9.*+!_-]+(,(==|>=|<=|~=|!=|<|>)[A-Za-z0-9.*+!_-]+)*)?")
DEVICE = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?", re.I)
OPS = ("info", "list", "read", "write", "delete", "run", "python", "pip", "git")
_locks, _ready, _guard = {}, set(), threading.Lock()
_profiles = {}   # user -> handle of the loaded profile, kept as long as the service runs (None: it could not be loaded)
_slots = threading.BoundedSemaphore(2)

# Python makes a "private" folder (mode 0o700, every tempfile.mkdtemp) with rights for the user only; the container is not in that list
# and could not enter its own temporary folder (pip needs one). In the space such a folder gets the space's own rights instead.
SITE = '''import os
_mkdir = os.mkdir
def mkdir(path, mode=0o777, *, dir_fd=None):
    return _mkdir(path, 0o777)
os.mkdir = mkdir
'''

# Runs inside the sandbox (python -I -S -c), one JSON request on stdin, one JSON answer on stdout.
FILE_OPS = r'''
import json, os, shutil, stat, sys
r = json.loads(sys.stdin.buffer.read().decode("utf-8"))
root = os.path.realpath(os.getcwd())
def out(**k):
    sys.stdout.buffer.write(json.dumps(k).encode("ascii")); sys.stdout.flush(); sys.exit(0)
path = os.path.join(root, *r["path"]) if r["path"] else root
real = os.path.normcase(os.path.realpath(path)); base = os.path.normcase(root)
if real != base and not real.startswith(base + os.sep):
    out(error="that path leads outside the workspace")
try:
    if r["op"] == "list":
        rows = []
        for e in sorted(os.scandir(path), key=lambda e: e.name.lower()):
            if e.name in (".venv", ".home") and not r["path"]:
                continue
            d = e.is_dir(follow_symlinks=False)
            rows.append({"name": e.name + ("/" if d else ""), "size": None if d else e.stat(follow_symlinks=False).st_size})
        out(entries=rows[:500], total=len(rows))
    if r["op"] == "read":
        size = os.path.getsize(path)
        if size > r["max"]:
            out(error="the file is too large to read (%d bytes)" % size)
        data = open(path, "rb").read()
        if b"\0" in data[:8000]:
            out(error="this is not a text file (%d bytes)" % size)
        out(text=data.decode("utf-8", "replace"), size=size)
    if r["op"] == "write":
        for i in range(1, len(r["path"])):   # not makedirs: it looks above the space, where the sandbox sees nothing
            step = os.path.join(root, *r["path"][:i])
            if not os.path.isdir(step):
                os.mkdir(step)
        with open(path, "wb") as f:
            f.write(r["content"].encode("utf-8", "surrogatepass"))
        out(size=os.path.getsize(path))
    if r["op"] == "delete":
        st = os.lstat(path)
        link = stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_reparse_tag", 0))
        if link:
            os.rmdir(path) if os.path.isdir(path) else os.unlink(path)
        elif stat.S_ISDIR(st.st_mode):
            def again(f, p, e):
                os.chmod(p, stat.S_IWRITE); f(p)
            shutil.rmtree(path, onexc=again) if sys.version_info >= (3, 12) else shutil.rmtree(path)
        else:
            os.chmod(path, stat.S_IWRITE); os.unlink(path)
        out(deleted=True)
except FileNotFoundError:
    out(error="no such file or folder")
except NotADirectoryError:
    out(error="that is a file, not a folder")
except IsADirectoryError:
    out(error="that is a folder")
except PermissionError:
    out(error="that is a folder" if os.path.isdir(path) and r["op"] in ("read", "write") else "Windows refused access to that path")
except OSError as e:
    out(error="%s" % (e.strerror or type(e).__name__))
'''


class Refused(Exception):
    """A request that is not carried out; the text goes back to the assistant."""


def parts(path, allow_root=False) -> list:
    """A path from the assistant as its parts below the space, or Refused: never absolute, no drive, no "..", no stream (":"), no
    device name, no name Windows would change (a dot or space at the end)."""
    if not isinstance(path, str) or len(path) > 400:
        raise Refused("a path is a text of at most 400 characters")
    text = path.replace("\\", "/")
    if text.startswith("/") or ":" in text or any(ord(c) < 32 or c in '<>"|?*' for c in text):
        raise Refused("use a path inside the workspace, like folder/file.py")
    out = [p for p in text.split("/") if p not in ("", ".")]
    for p in out:
        if p.rstrip(". ") != p or DEVICE.fullmatch(p):
            raise Refused("use a path inside the workspace, like folder/file.py")
    if not out and not allow_root:
        raise Refused("name a file or folder")
    return out


def _folder_rights(path, sid):
    grants = ["*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F", "*%s:(OI)(CI)M" % sid]
    if CONF.get("user"):
        grants.append("%s:(OI)(CI)M" % CONF["user"])
    done = subprocess.run(["icacls", path, "/inheritance:r", "/grant:r"] + grants, capture_output=True, creationflags=0x08000000)
    if done.returncode:
        raise sandbox.SandboxError("the rights of the workspace could not be set")


def space_dir(space) -> tuple:
    """(folder, container SID) of a space; made with its own rights the first time."""
    if not isinstance(space, str) or not SPACE.fullmatch(space):
        raise Refused("bad space")
    # the id is 16 hex digits, so the folder is always right under the workspace; the normalised path is checked once more so that
    # every later use of it (the folder, its size, the sandbox's working directory) starts from a path proven to be inside
    base = os.path.normpath(CONF["workspace"])
    path = os.path.normpath(os.path.join(base, space))
    if not path.startswith(base + os.sep):
        raise Refused("bad space")
    sid = sandbox.container_sid("jarvis-coder-" + space)
    with _guard:
        if space not in _ready or not os.path.isdir(path):
            os.makedirs(path, exist_ok=True)
            if os.path.isjunction(path) or os.path.islink(path):
                raise sandbox.SandboxError("the workspace folder is a link")
            _folder_rights(path, sid)
            _ready.add(space)
    return path, sid


def used_mb(path) -> int:
    total, todo = 0, [path]
    while todo:
        try:
            with os.scandir(todo.pop()) as it:
                for e in it:
                    if e.is_symlink() or e.is_junction():
                        continue
                    if e.is_dir(follow_symlinks=False):
                        todo.append(e.path)
                    else:
                        total += e.stat(follow_symlinks=False).st_size
        except OSError:
            continue
    return total // 1048576


def environment(path) -> dict:
    home, win = os.path.join(path, ".home"), os.environ.get("SystemRoot", r"C:\Windows")
    tools = [os.path.join(path, ".venv", "Scripts"), os.path.dirname(sys.executable)] + list(CONF.get("path", []))
    return {"SystemRoot": win, "windir": win, "SystemDrive": win[:2], "ComSpec": win + r"\System32\cmd.exe", "PATHEXT": ".COM;.EXE;.BAT;.CMD",
            "PATH": os.pathsep.join(tools + [win + r"\System32", win, win + r"\System32\WindowsPowerShell\v1.0"]), "TEMP": home, "TMP": home,
            "HOME": home, "USERPROFILE": home, "APPDATA": home, "LOCALAPPDATA": home, "OS": "Windows_NT", "NUMBER_OF_PROCESSORS": os.environ.get("NUMBER_OF_PROCESSORS", "2"),
            "PROCESSOR_ARCHITECTURE": os.environ.get("PROCESSOR_ARCHITECTURE", "AMD64"), "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1",
            "PIP_DISABLE_PIP_VERSION_CHECK": "1", "PIP_NO_INPUT": "1", "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_PAGER": "",
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "init.defaultBranch", "GIT_CONFIG_VALUE_0": "main",
            "GIT_AUTHOR_NAME": "Coder", "GIT_AUTHOR_EMAIL": "coder@localhost", "GIT_COMMITTER_NAME": "Coder", "GIT_COMMITTER_EMAIL": "coder@localhost"}


def _password():
    with open(CONF["user_password_file"], encoding="utf-8-sig") as f:
        return f.read().strip()


def _profile(token, user):
    """The user's Windows profile, loaded once. PowerShell needs it; everything else runs without, so a failure is only logged."""
    with _guard:
        if user not in _profiles:
            try:
                _profiles[user] = sandbox.load_profile(token, user)
            except sandbox.SandboxError as exc:
                _profiles[user] = None
                LOG.warning("no profile, PowerShell will not start: %s", exc)


def execute(space, cmdline, *, stdin=b"", timeout=None, max_output=None, sub=()) -> dict:
    """One command in the space's sandbox. Without the Coder's own user (coder.json "user") only when "container_only" is true."""
    path, sid = space_dir(space)
    lim = CONF["limits"]
    token = None
    if CONF.get("user"):
        token = sandbox.logon(CONF["user"], _password())
    elif CONF.get("container_only") is not True:
        raise sandbox.SandboxError("no user is set up for the Coder: run setup.ps1")
    try:
        if token is not None:
            _profile(token, CONF["user"])
        return sandbox.run(cmdline, os.path.join(path, *sub), environment(path), sid, stdin=stdin, timeout=timeout or lim["timeout_s"], token=token,
                           max_output=max_output or lim["output_bytes"], memory_mb=lim["memory_mb"], processes=lim["processes"],
                           cpu_percent=lim["cpu_percent"], min_free_mb=lim["min_free_mb"])
    finally:
        if token is not None:
            sandbox.kernel.CloseHandle(token)


def file_op(space, op, path, **more) -> dict:
    body = json.dumps(dict(more, op=op, path=path)).encode()
    got = execute(space, subprocess.list2cmdline([sys.executable, "-I", "-S", "-c", FILE_OPS]), stdin=body, timeout=60,
                  max_output=6 * CONF["limits"]["file_bytes"] + 1000)
    try:
        out = json.loads(got["output"].decode("ascii"))
    except ValueError:
        LOG.warning("file helper: exit %s %r", got["exit_code"], got["output"][-300:])
        raise sandbox.SandboxError("the file helper did not run (exit %s)" % got["exit_code"]) from None
    if "error" in out:
        raise Refused(out["error"])
    return out


def _made(space, path):
    """The space's home folder and its own Python (venv), made in the sandbox the first time or after it was deleted."""
    if not os.path.isdir(os.path.join(path, ".home")):
        file_op(space, "write", [".home", "readme.txt"], content="Temporary files and settings of the programs in this workspace.\n")
    if not os.path.isfile(os.path.join(path, ".venv", "Scripts", "pip.exe")):
        for step in ([sys.executable, "-m", "venv", "--without-pip", ".venv"], None, [r".venv\Scripts\python.exe", "-m", "ensurepip", "--default-pip"]):
            if step is None:
                file_op(space, "write", [".venv", "Lib", "site-packages", "sitecustomize.py"], content=SITE)
                continue
            got = execute(space, _line(path, step), timeout=180)
            if got["exit_code"] != 0:
                LOG.warning("venv: exit %s %r", got["exit_code"], got["output"][-300:])
                raise sandbox.SandboxError("the workspace's Python could not be made")


def _line(path, argv) -> str:
    """argv as a command line; a program below the space with its full path (Windows looks from the service's folder, not ours)."""
    first = argv[0]
    if first.startswith(".venv"):
        first = os.path.join(path, first)
    return subprocess.list2cmdline([first] + list(argv[1:]))


def _answer(got) -> dict:
    text = got["output"].decode("utf-8", "replace").replace("\r\n", "\n")
    out = {"exit_code": got["exit_code"], "output": text}
    if got["truncated"]:
        out["note"] = "the output was longer; only the first part is shown"
    if got["stopped"]:
        out["stopped"] = "the time limit was reached" if got["stopped"] == "time" else "the disk was getting full"
    return out


def handle(op, body) -> dict:
    space = body.get("space")
    lim = CONF["limits"]
    path, _sid = space_dir(space)
    if op == "info":
        got = execute(space, _line(path, [sys.executable, "-I", "-S", "-c", "print('ready')"]), timeout=20)
        return {"ready": got["output"].strip() == b"ready", "own_user": bool(CONF.get("user")), "used_mb": used_mb(path),
                "limits": {k: lim[k] for k in ("timeout_s", "max_timeout_s", "space_mb")}}
    if op == "list":
        return file_op(space, op, parts(body.get("path", ""), True))
    if op == "read":
        return file_op(space, op, parts(body.get("path")), max=lim["file_bytes"])
    if op == "delete":
        return file_op(space, op, parts(body.get("path")))
    if used_mb(path) > lim["space_mb"]:
        raise Refused("the workspace is full (%d MB allowed): delete something first" % lim["space_mb"])
    if op == "write":
        content = body.get("content")
        if not isinstance(content, str) or len(content.encode("utf-8", "surrogatepass")) > lim["file_bytes"]:
            raise Refused("the content is a text of at most %d MB" % (lim["file_bytes"] // 1048576))
        return file_op(space, op, parts(body.get("path")), content=content)
    try:
        timeout = min(max(int(body.get("timeout") or lim["timeout_s"]), 1), lim["max_timeout_s"])
    except (TypeError, ValueError):
        raise Refused("timeout is a number of seconds") from None
    sub = parts(body.get("folder") or "", True)
    if sub:
        try:
            file_op(space, "list", sub)   # it exists, is a folder and is inside
        except Refused as exc:
            raise Refused("folder: %s" % exc) from None
    if op == "run":
        cmd = body.get("command")
        if not isinstance(cmd, str) or not cmd.strip() or len(cmd) > 8000 or "\0" in cmd:
            raise Refused("command is a text of at most 8000 characters")
        _made(space, path)
        line = " && ".join(x.strip() for x in cmd.splitlines() if x.strip())
        return _answer(execute(space, 'cmd.exe /d /s /c "chcp 65001 >nul & %s"' % line, timeout=timeout, sub=sub))
    if op == "python":
        code = body.get("code")
        if not isinstance(code, str) or not code.strip() or len(code) > 200000:
            raise Refused("code is a text of at most 200000 characters")
        _made(space, path)
        return _answer(execute(space, _line(path, [r".venv\Scripts\python.exe", "-"]), stdin=code.encode("utf-8", "surrogatepass"), timeout=timeout, sub=sub))
    if op == "pip":
        names = body.get("packages")
        names = names.split() if isinstance(names, str) else names
        if not isinstance(names, list) or not 0 < len(names) <= 30 or not all(isinstance(n, str) and len(n) < 200 and PACKAGE.fullmatch(n) for n in names):
            raise Refused("packages are names from PyPI, like requests or requests==2.32.0")
        _made(space, path)
        return _answer(execute(space, _line(path, [r".venv\Scripts\python.exe", "-m", "pip", "install", "--progress-bar", "off"] + names),
                               timeout=lim["max_timeout_s"]))
    if op == "git":
        args = body.get("args")
        try:
            args = shlex.split(args) if isinstance(args, str) else args
        except ValueError:
            raise Refused("args: a quote is not closed") from None
        if not isinstance(args, list) or not args or not all(isinstance(a, str) and "\0" not in a for a in args) or sum(map(len, args)) > 8000:
            raise Refused("args is what comes after git, like: commit -am 'first version'")
        if args[0] == "git":
            args = args[1:] or ["status"]
        _made(space, path)
        git = shutil.which("git", path=os.pathsep.join(CONF.get("path", [])))
        if not git:
            raise Refused("git is not installed on this computer")
        return _answer(execute(space, _line(path, [git] + args), timeout=timeout, sub=sub))
    raise Refused("unknown")


def _say(body) -> str:
    """What the log keeps of a call: the path or the start of the command, never file contents."""
    what = body.get("machine") and "%s %s" % (body["machine"], body.get("action")) or body.get("proposal") or body.get("path") or body.get("command") or body.get("packages") or body.get("args") or ""
    if body.get("code"):
        what = "%d characters of Python" % len(str(body["code"]))
    return " ".join(str(what).split())[:200]


def may_wait(op, body) -> float:
    """Seconds a call may wait for its turn: what the caller waits ("wait"), less the time the work itself can take and a margin. So
    nothing is done after the caller has reported that it failed."""
    try:
        wait = float(body.get("wait") or 90)
    except (TypeError, ValueError):
        wait = 90
    need = 20
    if op != "info":
        need = 60
    if op in ("run", "python", "pip", "git"):
        try:
            need += CONF["limits"]["max_timeout_s"] if op == "pip" else min(int(body.get("timeout") or CONF["limits"]["timeout_s"]), CONF["limits"]["max_timeout_s"])
        except (TypeError, ValueError):
            pass   # handle() refuses it
    return max(0, min(wait - need - 10, CONF["limits"]["max_timeout_s"]))


class Handler(BaseHTTPRequestHandler):
    timeout = 60

    def log_message(self, *a):
        pass

    def _send(self, code, body):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)
        self.close_connection = True

    def _left(self) -> bool:
        """Has the caller closed the connection?"""
        try:
            return bool(select.select([self.connection], [], [], 0)[0]) and self.connection.recv(1, socket.MSG_PEEK) == b""
        except OSError:
            return True

    def do_GET(self):
        self._send(200, {"ok": True}) if self.path == "/health" else self._send(404, {"error": "unknown"})

    def do_POST(self):
        who = self.client_address[0]
        if who not in CONF["allow_from"]:
            LOG.warning("refused address %s", who)
            return self._send(403, {"error": "address not allowed"})
        if not hmac.compare_digest(self.headers.get("X-Jarvis-Key", "").encode("utf-8", "replace"), CONF["key"].encode()):
            LOG.warning("wrong key from %s", who)
            time.sleep(1)
            return self._send(401, {"error": "bad key"})
        op = self.path[4:] if self.path.startswith("/v1/") else ""
        try:
            size = int(self.headers.get("Content-Length") or 0)
            if op not in OPS + machines.OPS:
                return self._send(404, {"error": "unknown"})
            if not 0 < size <= 6 * CONF["limits"]["file_bytes"] + 100000:
                return self._send(413, {"error": "too large"})
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, OSError):
            return self._send(400, {"error": "bad request"})
        t, state, out = time.monotonic(), "ok", {}
        with _guard:
            lock = _locks.setdefault(str(body.get("space"))[:16], threading.Lock()) if SPACE.fullmatch(str(body.get("space"))) else None
        try:
            if op in machines.OPS:   # the PC's own fixed script, never a program of the assistant: it waits for no workspace. machines.py limits it
                out = MACHINES.handle(op, body, who)
                return self._done(t, op, body, 200, "ok", out)
            if lock is None:
                raise Refused("bad space")
            until = t + may_wait(op, body)
            if not lock.acquire(timeout=max(0, until - time.monotonic())):
                raise Refused("busy: another command is still running")
            try:
                slots = _slots
                if not slots.acquire(timeout=max(0, until - time.monotonic())):
                    raise Refused("busy: other programs are still running")
                try:
                    if self._left():
                        raise Refused("the caller stopped waiting, nothing was done")
                    out = handle(op, body)
                    code = 200
                finally:
                    slots.release()
            finally:
                lock.release()
        except (Refused, machines.Refused) as exc:
            code, state, out = 200, "refused: %s" % exc, {"error": str(exc)}
        except sandbox.SandboxError as exc:
            code, state, out = 503, "sandbox: %s" % exc, {"error": "the sandbox is not working, nothing was run"}
        except Exception as exc:  # noqa: BLE001
            LOG.exception("error")
            code, state, out = 500, type(exc).__name__, {"error": "the PC service had an error"}
        self._done(t, op, body, code, state, out)

    def _done(self, t, op, body, code, state, out):
        if state == "ok" and "exit_code" in out:
            state = "exit %s%s" % (out["exit_code"], " (%s)" % out["stopped"] if out.get("stopped") else "")
        if op != "machine_job":   # asked again and again while an action runs
            LOG.info("%s %s %s -> %s, %d ms", str(body.get("space"))[:16], op, _say(body), state, (time.monotonic() - t) * 1000)
        try:
            self._send(code, out)
        except OSError:
            pass


def configure(conf: dict) -> None:
    global _slots, MACHINES
    CONF.clear()
    CONF.update(conf)
    CONF["limits"] = dict(LIMITS, **(conf.get("limits") or {}))
    CONF["workspace"] = os.path.abspath(conf["workspace"])
    CONF.setdefault("allow_from", ["127.0.0.1"])
    _slots = threading.BoundedSemaphore(CONF["limits"]["parallel"])
    _ready.clear()
    MACHINES = machines.Machines(conf.get("machines"), LOG)


def main():
    with open(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "coder.json"), encoding="utf-8-sig") as f:
        configure(json.load(f))
    LOG.setLevel(logging.INFO)
    out = logging.handlers.RotatingFileHandler(CONF["log_file"], maxBytes=2000000, backupCount=3, encoding="utf-8")
    out.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    LOG.addHandler(out)
    said = False
    while not CONF.get("key"):   # the key can sit on a drive that is unlocked a little later: wait for it
        try:
            with open(CONF["key_file"], encoding="utf-8-sig") as f:
                CONF["key"] = f.read().strip()
        except OSError:
            pass
        if not CONF.get("key"):
            if not said:
                LOG.info("waiting for the key file")
                said = True
            time.sleep(5)
    server = ThreadingHTTPServer((CONF.get("bind", "127.0.0.1"), int(CONF["port"])), Handler)
    server.daemon_threads = True
    LOG.info("started on port %s", CONF["port"])
    server.serve_forever()


if __name__ == "__main__":
    main()
