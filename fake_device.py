"""Offline Android fixture for simulate.py. No shell or device transport."""

from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
import re
import struct
import tempfile
import zlib


SERIAL = "SIMULATED"
PACKAGE = r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+"
INTENT = "-a android.intent.action.MAIN -c android.intent.category.LAUNCHER"
INSPECT = ("cmd display get-displays | cut -c1-300; dumpsys window displays | "
           "grep -E 'Display: mDisplayId=|mCurrentFocus=|mFocusedApp='")
TASKS = r"dumpsys activity activities | grep -E '^Display #|\* Hist '"


def _root(root):
    root = Path(root).resolve(strict=True)
    temp = Path(tempfile.gettempdir()).resolve(strict=True)
    relative = root.relative_to(temp)
    if not root.is_dir() or not relative.parts or not relative.parts[0].startswith("ai-adb-sim-"):
        raise ValueError("expected a temporary ai-adb-sim-* directory")
    return root


@contextmanager
def _state(root, *, write=False, timeout=12):
    # Reuse only the mailbox's file primitives. Imports are delayed for host.serve.
    from host import lock, publish, read
    root = _root(root)
    path = root / "tablet.json"
    guard = root / "tablet.lock"
    if any(p.is_symlink() for p in (guard, path, path.with_suffix(".writing"))):
        raise ValueError("simulator files cannot be symlinks")
    with lock(guard, timeout):
        state = read(path) if path.exists() else {
            "displays": {"0": {"name": "Built-in Screen", "package": "com.simulated.home"}},
            "next_id": 7, "top": "0", "events": [],
        }
        yield state
        if write:
            publish(path, state)


def snapshot(root):
    """Return a detached copy. Display keys are strings, event display IDs integers."""
    with _state(root) as state:
        return state


def _inspect(state):
    rows = [f'Display id {i}: DisplayInfo{{"{d["name"]}", displayId {i}, state ON}}'
            for i, d in state["displays"].items()]
    for i, d in state["displays"].items():
        app = window = "null"
        if d["package"]:
            component = d["package"] + "/.MainActivity"
            app = f"ActivityRecord{{e01 u0 {component} t{i}}}"
            if state["top"] == i:
                window = f"Window{{f02 u0 {component}}}"
        rows.extend([f"  Display: mDisplayId={i}", f"    mCurrentFocus={window}",
                     f"    mFocusedApp={app}"])
    return "\n".join(rows) + "\n"


def _tasks(state):
    rows = []
    for i, d in state["displays"].items():
        rows.append(f"Display #{i} (activities from top to bottom):")
        if d["package"]:
            rows.append(f'    * Hist #0: ActivityRecord{{e01 u0 {d["package"]}/.MainActivity t{i}}}')
        if i == "0":
            rows.append("    * Hist #1: ActivityRecord{e02 u0 com.simulated.background/.MainActivity t1}")
    return "\n".join(rows) + "\n"


def adb(root, serial, *args, timeout=12):
    """Accept only commands known to ai_adb. Never fall back to a real command."""
    if serial != SERIAL or args[:1] != ("shell",):
        raise ValueError("only SIMULATED shell requests are accepted")
    command = " ".join(map(str, args[1:]))
    with _state(root, write=command.startswith(("am start ", "input ")), timeout=timeout) as state:
        if command == "getprop ro.serialno":
            return SERIAL + "\n"
        if command == INSPECT:
            return _inspect(state)
        if command == TASKS:
            return _tasks(state)
        resolve = re.fullmatch(re.escape(f"cmd package resolve-activity --brief {INTENT} -p ")
                               + f"({PACKAGE})", command)
        if resolve:
            return f"priority=0 preferredOrder=0 match=0x108000\n{resolve[1]}/.MainActivity\n"
        launch = re.fullmatch(r"am start --display (\d+) -f 0x18000000 "
                              + re.escape(INTENT) + rf" -n ({PACKAGE})/\.MainActivity", command)
        event = re.fullmatch(r"input -d (\d+) (tap \d+ \d+|swipe (?:\d+ ){4}\d+|keyevent KEYCODE_BACK)",
                             command)
        if not (launch or event):
            raise ValueError("unsupported simulated shell request")
        i = (launch or event)[1]
        if i == "0" or i not in state["displays"]:
            raise ValueError("target must be a registered virtual display")
        display = state["displays"][i]
        state["top"] = i
        if launch:
            display["package"] = launch[2]
            return f"Starting: Intent {{ cmp={launch[2]}/.MainActivity }}\n"
        if not display["package"]:
            raise ValueError("no app on simulated display")
        state["events"].append(dict(display=int(i), command=event[2], package=display["package"]))
        return ""


def _png(width, height, label):
    """A solid test frame, with the simulated display identity in a PNG text chunk."""
    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data)))
    stamp = label.encode("ascii")
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row = b"\0" + sha256(stamp).digest()[:3] * width
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"tEXt", b"Description\0" + stamp)
            + chunk(b"IDAT", zlib.compress(row * height)) + chunk(b"IEND", b""))


class Screen:
    def __init__(self, config):
        if config["serial"] != SERIAL:
            raise ValueError("only SIMULATED screens are supported")
        self.root = _root(config["sim_root"])
        self.name = config["name"]
        self.width, self.height = config["width"], config["height"]
        self.display = None
        self.process = self

    def poll(self):
        return None if self.display is not None else 0

    def start(self):
        if self.display is not None:
            raise RuntimeError("screen already exists")
        with _state(self.root, write=True) as state:
            i = state["next_id"]
            state["next_id"] += 1
            state["displays"][str(i)] = dict(name=self.name, package=None)
        self.display = i
        return i

    def ask(self, action):
        d = snapshot(self.root)["displays"].get(str(self.display))
        if not d or d["name"] != self.name:
            raise EOFError("simulated display gone")
        if action == "ping":
            return b""
        if action == "png":
            label = f'SIMULATED display={self.display} name={self.name} package={d["package"]}'
            return _png(self.width, self.height, label)
        raise NotImplementedError("offline fixture supports ping and PNG only")

    def stop(self):
        if self.display is None:
            return
        with _state(self.root, write=True) as state:
            i = str(self.display)
            if state["displays"].get(i, {}).get("name") == self.name:
                del state["displays"][i]
                if state["top"] == i:
                    state["top"] = "0"
        self.display = None
