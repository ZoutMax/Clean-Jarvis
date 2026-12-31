"""The Coder's virtual machines (Hyper-V). Off until coder.json names machines:
  "machines": [{"name": "<exact name>", "home_assistant": true}, {"name": "<another>"}]
Only these are seen or touched. The programs of the assistant cannot reach any of this: it runs in the service, outside their sandbox,
and the sandbox cannot connect to the service.

  machines       the state of the machines; free
  machine_plan   checks an action and tells in words what it does; changes nothing
  machine_do     does it, once per approved proposal; Home Assistant calls it only after a person approved. It gets the plan that was approved
                 back and refuses when the plan would be another one now. It answers when it is over
  machine_job    how that went, for when that answer did not arrive (after the restart of the machine of Home Assistant itself)
Every action is one call to Hyper-V, made once, with a time limit. Nothing is retried, watched or put back, and nothing goes on in the
background: afterwards the state is read once, and the answer says what Hyper-V said and how the machine is. One action at a time on the
whole PC; reading goes on meanwhile. The machine Home Assistant runs in is never left off: only reading, "restart" (the system inside
restarts itself, Hyper-V never sees the machine off) and making or removing a checkpoint are allowed for it.
That machine is known by "home_assistant": true and also by its address: the machine that has the caller's address is the one that calls."""
import copy
import json
import os
import re
import subprocess
import threading
import time

OPS = ("machines", "machine_plan", "machine_do", "machine_job")
SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "machines.ps1")
READ_S, DO_S = 45, 120                       # seconds one call to Hyper-V may take: reading, an action
FRESH_S, WAIT_READ_S, OLD_S = 5, 10, 60      # one read serves everyone for so long; wait for a read that runs; the oldest answer when it stays busy
RESERVE_MB = 2048                            # memory the PC keeps for itself when a machine gets more
KEEP = 50                                    # finished actions whose result is remembered
BLANK = "\u115f\u1160\u2800\u3164\uffa0"       # they look like nothing but count as letters or signs
NAME = re.compile(r"(?!.*[%s])[\w][\w .:()-]{0,59}" % BLANK)
CHECKPOINT = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
# action -> (title, states it starts from, allowed for the machine of Home Assistant, what it does)
ACTIONS = {
    "start": ("Start", ("Off", "Saved"), True, "The machine starts."),
    "shut_down": ("Shut down", ("Running",), False, "The system inside is asked to shut down: its open programs are closed, and work in them that is not saved is lost. The machine goes off when it is done, and stays off until someone starts it."),
    "restart": ("Restart", ("Running",), True, "The system inside is asked to restart itself: its open programs are closed, and work in them that is not saved is lost. Everything on it is away for some minutes. When it does not take the request, nothing else is done."),
    "turn_off": ("Turn off", ("Running", "Paused", "Saved"), False, "The power is cut at once, like pulling the plug: work that is not saved is lost and files can be damaged. It stays off."),
    "save": ("Save and stop", ("Running",), False, "The machine is frozen as it is and stops; starting it goes on from there."),
    "checkpoint_create": ("Make a checkpoint of", ("Running", "Off", "Saved"), True, "The state of now is kept so you can go back to it. It takes disk space that grows until it is removed."),
    "checkpoint_apply": ("Go back to a checkpoint of", ("Running", "Off", "Saved"), False, "Everything that changed on the machine since that checkpoint is lost. It can be off afterwards."),
    "checkpoint_remove": ("Remove a checkpoint of", ("Running", "Off", "Saved"), True, "It is not possible any more to go back to that checkpoint. The machine itself stays as it is."),
    "change": ("Change processors or memory of", ("Off",), False, "")}
HOST = "Home Assistant, and so this assistant, runs in this machine: after \"%s\" nobody here could start it again. Use \"restart\", or do it on the PC itself."
HOST_SIZE = "Home Assistant, and so this assistant, runs in this machine: its processors and memory are not changed from here. Its owner can change it by hand in Hyper-V."
LOST = "Hyper-V gave no answer, so it is not known whether it was done. Look at the list of machines before you ask again."


class Refused(Exception):
    """Not done; the text goes back to the assistant."""


class NotTaken(Refused):
    """The system inside said no to the shutdown request, so it stays on."""


def _ps(request: dict, timeout: float) -> dict:
    """One run of machines.ps1. The request goes in as data on stdin, never as a part of a command line."""
    exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    try:
        done = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", SCRIPT], input=json.dumps(request).encode("ascii") + b"\n",
                              capture_output=True, timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = json.loads(done.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
    except subprocess.TimeoutExpired:
        raise TimeoutError("Hyper-V did not finish in %d seconds" % timeout) from None
    except OSError:
        raise Refused("Hyper-V could not be asked on this PC.") from None
    except (ValueError, IndexError):   # it ran and said nothing: what it was asked can have been done
        raise TimeoutError("Hyper-V did not answer") from None
    if out.get("not_taken"):
        raise NotTaken(str(out["not_taken"]))
    if out.get("error"):
        raise Refused("Hyper-V: %s" % " ".join(str(out["error"]).split())[:400])
    return out


def _said(name) -> str:
    """A name in quotes, on one line, that cannot end its own quotes."""
    text = "".join(c for c in " ".join(str(name).split()) if c.isprintable() and c not in BLANK)
    return '"%s"' % re.sub("[\"\u201c-\u201f\u2033\u2036\u00ab\u00bb\u301d-\u301f\uff02]", "'", text)[:100]


def _number(value, what):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise Refused("%s is a whole number." % what)
    return value


class Machines:
    def __init__(self, conf, log, ps=_ps):
        self.log, self.ps, self.hosts, self.names = log, ps, set(), []
        self.jobs, self.lock = {}, threading.Lock()   # proposal -> {"status": running, done, failed or lost; "text"; "machine"}
        self.reading, self.seen, self.changed = threading.Lock(), None, 0.0   # one read at a time; the last one (when, what); when an action began or ended
        if conf is not None and not isinstance(conf, list):
            log.warning("\"machines\" in coder.json is not used: it is a list, [{\"name\": ...}]")
        for row in conf if isinstance(conf, list) else []:
            name = row.get("name") if isinstance(row, dict) else None
            if not isinstance(name, str) or not name.strip() or name in self.names or not isinstance(row.get("home_assistant", False), bool):
                log.warning("a line of \"machines\" in coder.json is not used: each is {\"name\": ..., \"home_assistant\": true or false}")
                continue
            self.names.append(name)
            if row.get("home_assistant"):
                self.hosts.add(name)

    def handle(self, op: str, body: dict, caller: str) -> dict:
        if op == "machine_job":
            with self.lock:
                return dict(self.jobs.get(str(body.get("proposal")), {"status": "unknown", "text": ""}))
        if not self.names:
            raise Refused("No virtual machine is allowed for the assistant. The owner of the PC can name machines in coder.json (\"machines\").")
        if op == "machines":
            return {"machines": self.look(caller, FRESH_S)[0]}
        if op == "machine_plan":
            return self.plan(body, caller)[0]
        return self.do(body, caller)

    # ---- reading
    def look(self, caller: str, age: float = 0, wait: float = WAIT_READ_S) -> tuple:
        """(the machines, the PC). A program runs for it, so there is one read at a time and everyone who waits shares it. age = how old
        the answer may be."""
        since = max(time.perf_counter() - age, self.changed)
        seen = self.seen
        if not seen or seen[0] < since:
            if self.reading.acquire(timeout=wait):
                try:
                    seen = self.seen
                    if not seen or seen[0] < since:
                        began = time.perf_counter()
                        seen = self.seen = (began, self.ps({"action": "status", "machines": self.names}, READ_S))
                except TimeoutError as exc:
                    raise Refused(str(exc)) from None
                finally:
                    self.reading.release()
            elif not age or not seen or seen[0] < max(time.perf_counter() - OLD_S, self.changed):
                raise Refused("The PC is busy reading its machines. Try again in a minute.")
        got = copy.deepcopy(seen[1])
        for m in got["machines"]:
            m["home_assistant"] = m["name"] in self.hosts or any(caller in (n.get("addresses") or []) for n in m.get("network") or [])
        return got["machines"], got["pc"]

    # ---- checking
    def plan(self, body: dict, caller: str, wait: float = WAIT_READ_S) -> tuple:
        """({title, effect, detail, state, request} for the person who approves, the checked request, the machine). Refused when it cannot or may
        not be done. effect says everything that matters: it is what the approver always sees."""
        name, action = body.get("machine"), body.get("action")
        if name not in self.names:
            raise Refused("That machine is not on the list of this PC. Allowed: %s" % ", ".join(self.names))
        if action not in ACTIONS:
            raise Refused("action is one of: %s" % ", ".join(ACTIONS))
        rows, pc = self.look(caller, wait=wait)
        m = next(x for x in rows if x["name"] == name)
        title, states, on_host, effect = ACTIONS[action]
        if m["home_assistant"] and not on_host:
            raise Refused(HOST_SIZE if action == "change" else HOST % action)
        if action == "change" and m["state"] in ("Running", "Paused", "Saved"):
            raise Refused("The machine is %s now, and its size can only be changed while it is off. Shut it down first, then change it, then start it: each is a proposal of its own." % m["state"])
        if m["state"] not in states:
            raise Refused("The machine is %s now; %s needs: %s." % (m["state"], action, " or ".join(states)))
        if action == "restart" and not m["takes_requests"]:
            raise Refused("The system inside does not take requests from Hyper-V now (its shutdown service is off or not ready), so it cannot be asked to restart.")
        req, more = {"machine": name, "action": action}, []
        if action == "checkpoint_create":
            req["name"] = body.get("name") or time.strftime("Coder %Y-%m-%d %H.%M")
            if not isinstance(req["name"], str) or not NAME.fullmatch(req["name"]):
                raise Refused("name: at most 60 letters, digits and spaces.")
            more.append("Checkpoint: %s" % req["name"])
            effect = "The new checkpoint is called %s. %s" % (_said(req["name"]), effect)
        if action in ("checkpoint_apply", "checkpoint_remove"):
            point = body.get("checkpoint")
            found = [c for c in m["checkpoints"] if isinstance(point, str) and CHECKPOINT.fullmatch(point) and c["id"].lower() == point.lower()]
            if not found:
                raise Refused("checkpoint is the id of one of its checkpoints; list_machines shows them.")
            req["checkpoint"] = found[0]["id"]
            more.append("Checkpoint: %s, made %s, id %s" % (_said(found[0]["name"]), found[0]["made"], found[0]["id"]))
            effect = "The checkpoint is %s, made %s. %s" % (_said(found[0]["name"]), found[0]["made"], effect)
        if action == "change":
            cpus, memory = _number(body.get("cpus"), "cpus"), _number(body.get("memory_mb"), "memory_mb")
            if cpus is not None and not 1 <= cpus <= pc["processors"]:
                raise Refused("cpus: 1 to %d on this PC." % pc["processors"])
            if memory is not None:
                if memory < 512 or memory % 2:
                    raise Refused("memory_mb: an even number, 512 or more.")
                room = pc["free_mb"] + m["memory_assigned_mb"] - RESERVE_MB
                if memory > m["memory_mb"] and memory > room:
                    raise Refused("The PC has no room for that: at most %d MB now." % max(room, 0))
                if m["dynamic_memory"] and not m["memory_min_mb"] <= memory <= m["memory_max_mb"]:
                    raise Refused("This machine's memory is dynamic, between %d and %d MB." % (m["memory_min_mb"], m["memory_max_mb"]))
            for key, value, unit in (("cpus", cpus, "processors"), ("memory_mb", memory, "MB memory")):
                if value is not None and value != m[key]:
                    req[key] = value
                    more.append("%d %s (now %d)" % (value, unit, m[key]))
            if not more:
                raise Refused("Give cpus or memory_mb, other than they are now (%d, %d)." % (m["cpus"], m["memory_mb"]))
            mode = "dynamic, %d to %d MB" % (m["memory_min_mb"], m["memory_max_mb"]) if m["dynamic_memory"] else "fixed"
            effect = "The machine gets %s. Its memory is %s." % (" and ".join(more), mode)
            more.append("Memory: %s" % mode)
        if m["home_assistant"] and action == "restart":
            effect += " Home Assistant and its assistants run in this machine and are away too."
        title = "%s %s" % (title, name)
        return ({"title": title, "effect": effect, "detail": "\n".join(["Machine: %s" % name, "Action: %s" % action, "State now: %s" % m["state"]] + more),
                 "state": m["state"], "request": req}, req, m)

    # ---- doing
    def do(self, body: dict, caller: str) -> dict:
        """Carries out body["plan"], the plan that was approved, and says how it went. The plan is made again now and must come out the
        same, word for word: nobody approved anything else."""
        pid, by, was = body.get("proposal"), " ".join(str(body.get("by") or "").split())[:80], body.get("plan")
        if not isinstance(pid, str) or not re.fullmatch(r"[0-9a-f]{12}", pid) or not by or not isinstance(was, dict) or not isinstance(was.get("request"), dict):
            raise Refused("Only an approved proposal is carried out.")
        with self.lock:
            if pid in self.jobs:
                return dict(self.jobs[pid])   # never twice
            for j in self.jobs.values():
                if j["status"] == "running":
                    raise Refused("Another action on a machine is still running (%s)." % j["machine"])
            for old in list(self.jobs)[:-KEEP]:
                del self.jobs[old]
            job = self.jobs[pid] = {"status": "running", "text": "", "machine": str(was["request"].get("machine"))[:100]}   # from here on it is known that it was asked
        try:
            new = self._once(pid, by, was, caller)
        except Refused as exc:
            new = {"status": "failed", "text": str(exc)}
        except Exception as exc:  # noqa: BLE001 - it can have been done
            self.log.exception("machine")
            new = {"status": "lost", "text": "%s (%s)" % (LOST, type(exc).__name__)}
        self.log.info("machine: proposal %s, approved by %s -> %s: %s", pid, by, new["status"], new["text"])
        with self.lock:
            job.update(new)
            return dict(job)

    def _once(self, pid, by, was, caller) -> dict:
        """Check, one call to Hyper-V, one look."""
        plan, req, m = self.plan(was["request"], caller, READ_S - 5)
        if plan != was:
            raise Refused("The machine changed since this was proposed (it is %s now), so nothing was done. Ask again." % m["state"])
        name, action = req["machine"], req["action"]
        self.log.info("machine: %s, approved by %s (proposal %s) -> started", "; ".join(plan["detail"].splitlines()), by, pid)
        status, text = "done", {"shut_down": "The system inside was asked to shut down; the machine goes off when it is done.",
                                "restart": "The system inside was asked to restart."}.get(action, "Hyper-V did it.")
        try:
            self.ps(dict(req, action={"shut_down": "stop", "turn_off": "off", "change": "set"}.get(action, action)), DO_S)
        except NotTaken as exc:
            status, text = "failed", "%s Nothing was done." % exc
        except Refused as exc:
            status, text = "failed", "%s." % str(exc).rstrip(".")
            if action in ("shut_down", "restart"):
                text += " It is possible that the system inside does it all the same."
        except TimeoutError:
            status, text = "lost", LOST
        self.changed = time.perf_counter()
        try:
            now = next(x for x in self.look(caller, wait=READ_S - 5)[0] if x["name"] == name)
        except Refused:
            return {"status": status, "text": text + " Its state could not be read afterwards."}
        text += " The machine is %s now." % now["state"].lower()
        if action == "change" and "cpus" in now:   # what is really set, also when only half of it was
            text += " It has %d processors and %d MB memory." % (now["cpus"], now["memory_mb"])
            if status == "done" and any(now[k] != req[k] for k in ("cpus", "memory_mb") if k in req):
                status, text = "failed", "Hyper-V gave no error, but the size is not what was asked." + text[len("Hyper-V did it."):]
        return {"status": status, "text": text}
