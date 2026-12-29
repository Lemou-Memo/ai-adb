"""Cooperative per-device scheduling for Android commands and virtual displays."""
import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
import uuid

import host
import scheduler as sched

BASE = Path(os.getenv("LOCALAPPDATA", Path.home()))/"ai-adb"/"v1"
PACKAGE = r"[a-zA-Z][a-zA-Z0-9_]*(?:\.[a-zA-Z][a-zA-Z0-9_]*)+"
COMPONENT = re.compile(r"(" + PACKAGE + r")/[A-Za-z0-9_.$]+")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()[:24]


def devices():
    p = subprocess.run(["adb", "devices"], check=True, timeout=8, capture_output=True,
                       encoding="utf-8", creationflags=host.HIDDEN)
    return re.findall(r"(?m)^(\S+)\s+device\s*$", p.stdout)


def device(serial):
    online = devices()
    if not serial and len(online) == 1:
        return online[0]
    if not serial or serial not in online:
        raise ValueError(f"pick one online device with -s SERIAL: {online}")
    return serial


def identity(serial):
    # USB and wireless transports of the same tablet must share the same leases.
    hardware = host.adb(serial, "shell", "getprop", "ro.serialno").strip()
    return hardware if hardware.lower() not in ("", "unknown", "null", "0") else serial


def windows(raw):
    """On Android 17 non-top displays may have mCurrentFocus=null."""
    result = {}
    for part in re.split(r"(?m)^\s*Display: mDisplayId=", raw)[1:]:
        number = int(re.match(r"\d+", part)[0])
        entry = {}
        for key in ("mFocusedApp", "mCurrentFocus"):
            found = re.search(r"(?m)^\s*" + key + r"=([^\r\n]*)", part)
            value = found[1] if found else ""
            component = COMPONENT.search(value)
            entry[key] = component[1] if component else (None if value == "null" else "?")
        result[number] = entry
    return result


def inspect(serial):
    # Resolve the live logical ID and foreground in one shell round trip.
    raw = host.adb(serial, "shell",
                   "cmd display get-displays | cut -c1-300; dumpsys window displays | "
                   "grep -E 'Display: mDisplayId=|mCurrentFocus=|mFocusedApp='")
    names = {int(i): name for i, name in re.findall(
        r'(?m)^Display id (\d+): DisplayInfo\{"([^"]+)"', raw)}
    return names, windows(raw)


def verified(c, names, apps, require_app=True):
    i = c["display"]
    if not i or names.get(i) != c["name"] or i not in apps:
        raise RuntimeError("display missing or replaced, refusing fallback to main screen")
    focus = apps[i]
    if require_app and (focus["mFocusedApp"] != c["package"] or
                        focus["mCurrentFocus"] not in (None, c["package"])):
        raise RuntimeError(f"foreground changed on {i}: {focus}, input blocked")
    return focus


def open_app(c, names, apps):
    pkg, serial, display = c["package"], c["serial"], c["display"]
    verified(c, names, apps, False)
    for screen, focus in apps.items():
        if screen != display and pkg in focus.values():
            raise RuntimeError(f"{pkg} is in the foreground on display {screen}")
    if apps[display]["mFocusedApp"] == pkg:
        return verified(c, names, apps)
    # A singleTask launcher can move an existing task, even with MULTIPLE_TASK.
    tasks = host.adb(serial, "shell", "dumpsys activity activities | grep -E '^Display #|\\* Hist '")
    for section in re.split(r"(?m)^Display #", tasks)[1:]:
        task_display = int(re.match(r"\d+", section)[0])
        if task_display != display and any(m[1] == pkg for m in COMPONENT.finditer(section)):
            if not c.get("allow_background_task"):
                raise RuntimeError(f"{pkg} has a task on display {task_display}. "
                                   "Use --allow-background-task only if it may move.")
    intent = "-a android.intent.action.MAIN -c android.intent.category.LAUNCHER"
    raw = host.adb(serial, "shell", f"cmd package resolve-activity --brief {intent} -p {pkg}")
    target = raw.strip().splitlines()[-1] if raw.strip() else ""
    match = COMPONENT.fullmatch(target)
    if not match or match[1] != pkg:
        raise RuntimeError(f"no unambiguous launcher for {pkg}")
    response = host.adb(serial, "shell", f"am start --display {display} -f 0x18000000 {intent} -n {shlex.quote(target)}")
    if "Error:" in response or "Exception" in response:
        raise RuntimeError(response[:400])
    for delay in (.35, .4, .6, 1, 1):
        time.sleep(delay)
        names, apps = inspect(serial)
        focus = verified(c, names, apps, False)
        if focus["mFocusedApp"] == pkg and focus["mCurrentFocus"] in (pkg, None):
            return focus
        if any(pkg in f.values() for i, f in apps.items() if i != display):
            raise RuntimeError("Android placed the app on another display, no input sent")
    raise RuntimeError(f"app did not reach expected display: {focus}")


def input_args(args, c):
    if args.action == "back":
        return "keyevent KEYCODE_BACK"
    coords = args.coords
    if not all(0 <= n < (c["height"] if i % 2 else c["width"]) for i, n in enumerate(coords)):
        raise ValueError("coordinates outside this display")
    suffix = ""
    if args.action == "swipe":
        if not 50 <= args.ms <= 5000:
            raise ValueError("swipe duration should be 50..5000 ms")
        suffix = f" {args.ms}"
    return args.action + " " + " ".join(map(str, coords)) + suffix


def active(root):
    result = {}
    for slot in sched.SLOTS + "X":
        pointer = root/(slot+".json")
        if pointer.exists():
            name = host.read(pointer)["name"]
            if not re.fullmatch("aiadb_" + slot + "_[a-f0-9]{16}", name):
                continue
            folder = root/name
            if (folder/"ready.json").exists() and host.alive(folder):
                result[slot] = {**host.read(folder/"config.json"), **host.read(folder/"ready.json")}
    if sched.locked(root/"native.lock"):
        if "X" not in result:
            result["X"] = dict(slot="X", package=None, name="native", display=None,
                               owner=host.read(root/"native.json")["owner"], transient=True)
        result["X"]["running"] = True
    return result


def owner_id(value):
    if not value:
        raise ValueError("outside Codex specify --owner <unique-session-label> before the slot")
    return digest(value)


def available(sessions, slot, package, limit=4):
    choices = sched.SLOTS[:limit]
    if slot not in ("auto", "X") and slot not in choices:
        raise ValueError(f"slot disabled, configured slots: {choices}")
    if "X" in sessions or (slot == "X" and sessions):
        raise sched.Busy("device busy: exclusive and shared sessions cannot coexist")
    if slot == "auto":
        slot = next((s for s in choices if s not in sessions), None)
    if slot is None or (slot != "X" and len(sessions) >= limit):
        raise sched.Busy("all configured slots busy")
    if slot in sessions:
        raise sched.Busy("slot busy, see status")
    if package and any(c["package"] == package for c in sessions.values()):
        raise sched.Busy("package reserved by a different session")
    return slot


def create(a, root, sessions, owner):
    policy = sched.settings(root)
    slot = available(sessions, a.slot, a.package, policy["max_slots"])
    if slot == "X":
        if a.package:
            raise ValueError("X is a reservation only, omit package")
    elif not re.fullmatch(PACKAGE, a.package or ""):
        raise ValueError("open requires an installed launcher package")
    if not 30 <= a.idle <= 14400:
        raise ValueError("idle must be 30..14400 seconds")
    size = re.fullmatch(r"(\d+)x(\d+)/(\d+)", a.size)
    if not size:
        raise ValueError("use --size 1280x800/240")
    w, h, density = map(int, size.groups())
    if not (320 <= min(w, h) <= max(w, h) <= 4096 and w*h <= 5000000 and 100 <= density <= 640):
        raise ValueError("unsupported display size or density")
    name = "aiadb_" + slot + "_" + uuid.uuid4().hex[:16]
    folder = root/name
    c = dict(serial=a.serial, owner=owner, slot=slot, name=name, package=a.package,
             idle=a.idle, width=w, height=h, dpi=density, allow_background_task=a.allow_background_task)
    sim_root = os.getenv("AI_ADB_SIM_ROOT")
    if sim_root:
        c["sim_root"] = sim_root
    sample = None
    if slot != "X":
        sample = sched.sample(a.serial, sim_root)
        reasons = sched.pressure(sample, policy, len(sessions))
        if reasons:
            if getattr(a, "last_pressure", None) != reasons:
                sched.audit(root, "defer", len(sessions), sample, reasons=reasons)
                a.last_pressure = reasons
            raise sched.Busy(", ".join(reasons))
        names, apps = inspect(a.serial)
        if not names or not apps or any(a.package in f.values() for f in apps.values()):
            raise RuntimeError("unrecognized device layout or package already in foreground")
    host.publish(root/(slot+".json"), dict(name=name))
    c.update(host.start(folder, c))
    try:
        (folder/"committed").touch(exist_ok=False)
        if slot != "X":
            open_app(c, *inspect(a.serial))
        sched.audit(root, "open", len(sessions)+1, sample, slot=slot)
    except BaseException:
        if (folder/"committed").exists() and host.alive(folder):
            host.call(folder, "close")
        raise
    return dict(slot=slot, display=c["display"], package=a.package, idle=a.idle,
                size=a.size if slot != "X" else None, session=name,
                metrics=sample, active=len(sessions)+1)


def status(a, root, sessions, owner):
    names, apps = inspect(a.serial) if any(s != "X" for s in sessions) else ({}, {})
    rows = []
    for slot, c in sessions.items():
        row = dict(slot=slot, mine=c["owner"] == owner, display=c["display"],
                   package=c["package"], session=c["name"])
        if slot != "X":
            row["size"] = [c["width"], c["height"]]
            row["focus"] = apps.get(c["display"])
            try:
                verified(c, names, apps)
                row["ready"] = True
            except RuntimeError:
                row["ready"] = False
        if c.get("running"):
            row["native_running"] = True
        if row["mine"] and not c.get("transient"):
            row.update(host.call(root/c["name"], "status"))
        rows.append(row)
    return dict(sessions=rows, policy=sched.settings(root),
                queue=[i["kind"] for i in sched.pending(root)])


def execute(a, root):
    sessions = active(root)
    if a.action == "status":
        return status(a, root, sessions, digest(a.owner or ""))
    if a.action == "monitor":
        if "X" in sessions and sessions["X"]["owner"] != digest(a.owner or ""):
            raise RuntimeError("device reserved by an exclusive session")
        values = sched.sample(a.serial, os.getenv("AI_ADB_SIM_ROOT"))
        policy = sched.settings(root)
        sched.audit(root, "monitor", len(sessions), values)
        return dict(metrics=values, policy=policy, active=len(sessions),
                    pressure=sched.pressure(values, policy, len(sessions)))
    owner = owner_id(a.owner)
    if a.action == "configure":
        if sessions or sched.pending(root):
            raise RuntimeError("configure requires an idle device and empty queue")
        changes = {k: getattr(a, k) for k in sched.BOUNDS if getattr(a, k) is not None}
        return dict(policy=sched.settings(root, changes))
    if a.action == "open":
        for slot, session in sessions.items():
            if session["owner"] == owner and (a.slot in ("X", slot) or slot == "X"
                                              or session["package"] == a.package):
                raise RuntimeError(f"you already hold {slot}, reuse or close it")
        return create(a, root, sessions, owner)
    c = sessions.get(a.slot)
    if not c or c["owner"] != owner:
        raise RuntimeError("slot missing or owned by a different session")
    if c.get("transient") or (c.get("running") and a.action == "close"):
        raise RuntimeError("a native command is still running")
    folder = root/c["name"]
    common = dict(slot=a.slot, display=c["display"], package=c["package"])
    if a.action == "close":
        result = host.call(folder, "close")
        if a.slot != "X":
            for _ in range(6):
                names, _ = inspect(a.serial)
                if c["name"] not in names.values():
                    break
                time.sleep(.2)
            if not names or c["name"] in names.values():
                raise RuntimeError("worker stopped, display removal could not be verified")
        sched.audit(root, "close", len(sessions)-1, slot=a.slot)
        return dict(**common, closed=True, **result)
    if a.action in ("stop-record", "keep"):
        if a.slot == "X" and a.action != "keep":
            raise ValueError("X supports keep and close only")
        return dict(**common, **host.call(folder, a.action))
    if a.slot == "X":
        raise ValueError("X is an exclusive reservation, no display")
    host.call(folder, "keep")
    names, apps = inspect(a.serial)
    if a.action == "launch":
        return dict(**common, focus=open_app(c, names, apps))
    verified(c, names, apps, require_app=a.action != "screenshot")
    if a.action in ("record", "screenshot"):
        ext = ".mp4" if a.action == "record" else ".png"
        path = Path(a.path or (a.slot + "-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f") + ext))
        if path.suffix.lower() != ext:
            raise ValueError("expected " + ext)
        opts = dict(path=str(path.absolute()))
        if a.action == "record":
            if not 1 <= a.seconds <= 3600:
                raise ValueError("seconds must be 1..3600")
            opts.update(fps=a.fps, seconds=a.seconds)
        return dict(**common, **host.call(folder, a.action, **opts))
    command = input_args(a, c)
    out = host.adb(a.serial, "shell", f"input -d {c['display']} {command}")
    if out.strip():
        raise RuntimeError("unexpected Android input response: " + out[:300])
    after = verified(c, *inspect(a.serial), require_app=False)
    return dict(**common, sent=command, focus_after=after)


def native(a, root):
    """Hold the device for the entire command, including inherited stdin/stdout."""
    if not a.command or a.command[0].startswith("-"):
        raise ValueError("use run -- shell ... or exec -- python script.py")
    if a.slot == "run" and a.command[0] in {
            "start-server", "kill-server", "server", "connect", "disconnect",
            "pair", "reconnect", "devices", "track-devices", "mdns", "attach", "detach"}:
        raise ValueError("host-wide commands are outside a single device lease")
    if os.getenv("AI_ADB_IN_EXEC"):
        raise ValueError("recursive reservation: use the already leased script transport")
    owner = owner_id(a.owner or uuid.uuid4().hex)
    with contextlib.ExitStack() as stack:
        def reserve(reuse_only=False):
            sessions = active(root)
            if any(c["owner"] == owner and s != "X" for s, c in sessions.items()):
                raise RuntimeError("close your shared screen before running native commands")
            mine = sessions.get("X", {}).get("owner") == owner
            if reuse_only and not mine:
                return None
            if sessions and (not mine or sessions["X"].get("running")):
                if reuse_only:
                    return None
                raise sched.Busy("device reserved")
            stack.enter_context(host.lock(root/"native.lock"))
            host.publish(root/"native.json", dict(owner=owner))
            if mine:
                host.call(root/sessions["X"]["name"], "keep")
            sched.audit(root, "native", 1, reused=mine)
            return True
        sched.wait_for(root, a.slot, a.wait, reserve, reuse=lambda: reserve(True))
        if os.getenv("AI_ADB_SIM_ROOT"):
            if a.slot != "run" or a.command != ["shell", "getprop", "ro.serialno"]:
                raise ValueError("native programs disabled in simulation")
            print(host.adb(a.serial, *a.command))
            return 0
        cmd = ["adb", "-s", a.serial, *a.command] if a.slot == "run" else a.command
        env = dict(os.environ, ANDROID_SERIAL=a.serial, AI_ADB_IN_EXEC="1")
        return subprocess.run(cmd, env=env).returncode


def parse(argv):
    p = argparse.ArgumentParser(description="Share Android displays or queue a native ADB task.")
    p.add_argument("-s", "--serial", default=os.getenv("ANDROID_SERIAL"))
    p.add_argument("--owner", default=os.getenv("AI_ADB_OWNER") or os.getenv("CODEX_THREAD_ID"))
    # Keep everything after -- intact for the original binary, including options.
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" in argv and any(tok in ("run", "exec") for tok in argv[:argv.index("--")]):
        i = argv.index("--")
        p.add_argument("slot", choices=("run", "exec"))
        p.add_argument("--wait", type=int, default=120)
        a = p.parse_args(argv[:i])
        a.command, a.action = argv[i+1:], a.slot
        return a
    standalone = ("status", "devices", "monitor", "configure")
    p.add_argument("slot", choices=[*sched.SLOTS, "auto", "X", *standalone, "run", "exec"])
    for key, (lo, hi) in sched.BOUNDS.items():
        p.add_argument("--"+key.replace("_", "-"), type=int,
                       help=f"configure only, {lo}..{hi}")
    sub = p.add_subparsers(dest="action")
    o = sub.add_parser("open", help="reserve a screen for one package, or reserve X for exclusive work")
    o.add_argument("package", nargs="?")
    o.add_argument("--wait", type=int, default=120, help="queue timeout in seconds, 0 for immediate")
    o.add_argument("--profile", choices=("shared", "performance"), default="shared")
    o.add_argument("--size", default="1280x800/240")
    o.add_argument("--allow-background-task", action="store_true",
                   help="allow launch even if a previous task might move from another display")
    o.add_argument("--idle", type=int, default=1200, help="auto-close after N idle seconds")
    sub.add_parser("tap").add_argument("coords", type=int, nargs=2)
    swipe = sub.add_parser("swipe")
    swipe.add_argument("coords", type=int, nargs=4)
    swipe.add_argument("--ms", type=int, default=300)
    sub.add_parser("screenshot").add_argument("path", nargs="?")
    record = sub.add_parser("record")
    record.add_argument("path")
    record.add_argument("--seconds", type=int, default=30)
    record.add_argument("--fps", type=int, default=8)
    for op in ("back", "launch", "stop-record", "close", "keep"):
        sub.add_parser(op)
    a = p.parse_args(argv)
    if a.slot != "configure" and any(getattr(a, key) is not None for key in sched.BOUNDS):
        p.error("policy options require configure")
    if a.slot in standalone and not a.action:
        a.action = a.slot
    elif a.slot in (*standalone, "run", "exec") or not a.action or (a.slot == "auto" and a.action != "open"):
        p.error("use status, auto open PACKAGE, SLOT COMMAND, run -- shell ... or exec -- SCRIPT")
    if a.action == "open" and a.profile == "performance":
        if a.package or a.slot not in ("X", "auto"):
            p.error("use auto open --profile performance without a package for exclusive access")
        a.slot = "X"
    return a


def main(argv=None):
    a = parse(argv)
    try:
        simulation = os.getenv("AI_ADB_SIM_ROOT")
        if simulation is not None:
            import fake_device
            if not simulation:
                raise ValueError("empty simulation directory")
            root = fake_device._root(simulation)/"sessions"
            a.serial = fake_device.SERIAL
        if a.action == "devices":
            print(json.dumps({"ok": True, "devices": [a.serial] if simulation else devices()}))
            return 0
        if not simulation:
            a.serial = device(a.serial)
            root = BASE/digest(identity(a.serial))
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if a.action in ("run", "exec"):
            return native(a, root)
        if a.action == "open":
            result = sched.wait_for(root, a.slot, a.wait, lambda: execute(a, root))
        else:
            with host.lock(root/"operations.lock", timeout=45):
                result = execute(a, root)
        print(json.dumps(dict(ok=True, serial=a.serial, simulated=bool(simulation), **result), ensure_ascii=False))
        return 0
    except Exception as e:
        print(json.dumps(dict(ok=False, error=str(e)), ensure_ascii=False),
              file=sys.stderr if a.action in ("run", "exec") else sys.stdout)
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
