"""Install AI ADB into one local Codex profile. No device or network access."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parent
MANIFEST = "ai-adb/.install.json"
TOOLS = ("ai_adb.py", "host.py", "metrics.py", "media_writer.py",
         "scheduler.py", "codex_hook.py", "bridge/ai-screen.jar")
SKILL = ("skills/ai-adb/SKILL.md", "skills/ai-adb/agents/openai.yaml")
FILES = {"ai-adb/" + name: name for name in TOOLS} | {name: name for name in SKILL}
GUIDES = ("AGENTS.override.md", "AGENTS.md")
START, END = "<!-- ai-adb:start -->", "<!-- ai-adb:end -->"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()


def parse_json(data):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate JSON keys")
        return obj

    obj = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise ValueError("expected a JSON object")
    return obj


def read(path):
    return path.read_bytes() if path.exists() else None


def check_path(home, relative):
    path = home
    for part in Path(relative).parts:
        path = path / part
        if path.is_symlink() or (path.exists() and
                getattr(path.lstat(), "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)):
            raise ValueError(f"refusing linked installation path {path}")
    return path


def write(path, data):
    if data is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staged = Path(temp.name)
        temp.write(data)
    try:
        if path.exists():
            staged.chmod(stat.S_IMODE(path.stat().st_mode))
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def original(home, key, name):
    if not re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[a-f0-9]{12}", key):
        raise ValueError("invalid backup ID")
    return check_path(home, f"ai-adb-backups/{key}/{name}").read_bytes()


def apply(home, before, after, backup, preserve):
    changes = [k for k in after if before[k] != after[k]]
    if not changes:
        return None
    snapshot = check_path(home, f"ai-adb-backups/{backup}")
    for name in set(changes) | set(preserve):
        if before[name] is not None:
            write(snapshot / name, before[name])
    updated = []
    try:
        for name in changes:
            dst = check_path(home, name)
            if read(dst) != before[name]:
                raise ValueError(f"file changed during installation: {dst}")
            write(dst, after[name])
            updated.append(name)
    except BaseException:
        for name in reversed(updated):
            write(home / name, before[name])
        raise
    return str(snapshot) if snapshot.exists() else None


def guidance(home):
    cli = home / "ai-adb/ai_adb.py"
    return f"""{START}
## Android device scheduling
Use $ai-adb for every live Android task through ADB, scripts or MCP. Use the installed
`python "{cli}"` entry point. Discover with `devices`, then check `-s SERIAL status`.
Queue automatically. Use `-s SERIAL run -- shell ...` for one ADB operation or
`-s SERIAL exec -- python test.py` for a whole script. For MCP or a multi-step
native test acquire `-s SERIAL X open --wait 120` first, keep it through cleanup
and release your own X in finally. Use `auto open PACKAGE --wait 120` only for
explicit virtual-display work. If busy, wait or retry through this queue.
Never bypass it, take another owner's slot or fall back to the main screen.
Offline file analysis needs no reservation. These rules grant no device permission.
{END}
"""


def update_rules(home, before, after, old, state, uninstall):
    for name in GUIDES:
        data = before[name]
        if not data or not (START.encode() in data or END.encode() in data):
            continue
        block = old.get("block", "").encode()
        if (name != old.get("guide") or not block or data.count(block) != 1
                or data.count(START.encode()) != 1 or data.count(END.encode()) != 1):
            raise ValueError(f"{name} contains an unknown or edited AI ADB section")
        rest = data.replace(block, b"", 1)
        after[name] = rest if rest or old["guide_existed"] else None
    if uninstall:
        return
    override = after[GUIDES[0]]
    name = GUIDES[0] if override and override.decode("utf-8-sig").strip() else GUIDES[1]
    data = after[name] or b""
    data.decode("utf-8-sig")  # reject a mixed-encoding edit
    newline = "\r\n" if b"\r\n" in data else "\n"
    section = (("\n\n" if data else "") + guidance(home)).replace("\n", newline)
    state.update(guide=name, guide_existed=after[name] is not None, block=section)
    after[name] = data + section.encode()


def hook_definition(home, script):
    executable = sys.executable
    target = str(home / "ai-adb/codex_hook.py")
    if os.name == "nt":
        # PowerShell needs the call operator for a quoted executable.
        def quote(s):
            return "'" + s.replace("'", "''") + "'"
        program = executable if re.fullmatch(r"[\w.:/\\-]+", executable) else "& " + quote(executable)
        command = f"{program} -I -B {quote(target)}"
    else:
        command = shlex.join([executable, "-I", "-B", target])
    return {"matcher": "Bash", "hooks": [{
        "type": "command", "command": command, "timeout": 10,
        "statusMessage": "Checking ADB scheduling " + digest(script)[:12],
    }]}


def update_hook(home, before, after, old, state, enable, uninstall, backup):
    prior = old.get("hook")
    if not prior and not enable:
        return
    raw = before["hooks.json"]
    obj = {} if raw is None else parse_json(raw)
    events = obj.setdefault("hooks", {})
    if not isinstance(events, dict) or not isinstance(events.setdefault("PreToolUse", []), list):
        raise ValueError("invalid hooks.PreToolUse in hooks.json")
    groups = events["PreToolUse"]
    managed = bool(prior and prior in groups)
    pristine = managed and digest(raw) == old["hook_sha"]
    if managed:
        index = groups.index(prior)
        if uninstall:
            if pristine:
                key = old["hook_backup"]
                after["hooks.json"] = original(home, key, "hooks.json") if key else None
                return
            groups.pop(index)
            if not groups:
                events.pop("PreToolUse")
            if not events:
                obj.pop("hooks")
            after["hooks.json"] = json_bytes(obj) if obj else None
            return
    elif prior and any("codex_hook.py" in json.dumps(group) for group in groups):
        raise ValueError("the installed hook was edited, review hooks.json before continuing")
    elif not enable:
        return  # A user removed the handler. Do not re-enable it on upgrade.
    else:
        index = len(groups)
    hook = hook_definition(home, after["ai-adb/codex_hook.py"])
    if any("codex_hook.py" in json.dumps(group) for i, group in enumerate(groups) if i != index):
        raise ValueError("hooks.json already mentions codex_hook.py outside this installation")
    state["hook"] = hook
    state["hook_backup"] = old.get("hook_backup") if managed else (backup if raw else None)
    if index == len(groups):
        groups.append(hook)
    elif groups[index] == hook:
        state["hook_sha"] = old["hook_sha"]
        return
    else:
        groups[index] = hook
    after["hooks.json"] = json_bytes(obj)
    # Restore the original bytes only if the user has not edited unrelated handlers.
    state["hook_sha"] = "" if managed and not pristine else digest(after["hooks.json"])


def install(home, *, uninstall=False, hook=False, replace_skill=False):
    home = Path(home).expanduser().resolve()
    raw = read(check_path(home, MANIFEST))
    if raw is None and uninstall:
        return {"action": "unchanged", "home": str(home)}
    old = parse_json(raw) if raw is not None else {}
    if raw is not None and (old.get("format") != "ai-adb/1" or set(old["files"]) != set(FILES)):
        raise ValueError(f"unrecognized installer manifest {home / MANIFEST}")
    backup = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid.uuid4().hex[:12]
    names = [*FILES, *GUIDES]
    if hook or old.get("hook"):
        names.append("hooks.json")
    before = {name: read(check_path(home, name)) for name in names}
    after = before.copy()
    state = {"format": "ai-adb/1", "files": {}, "replaced": old.get("replaced", {}).copy()}
    for name, source in FILES.items():
        existing = before[name]
        if existing is not None and digest(existing) != old.get("files", {}).get(name):
            if uninstall or name not in SKILL or not replace_skill:
                hint = " Use --replace-skill to back up and replace it." if name in SKILL and not uninstall else ""
                raise ValueError(f"refusing to overwrite existing or modified {name}.{hint}")
            state["replaced"].setdefault(name, backup)
        if uninstall:
            after[name] = None
            if name in SKILL and name in state["replaced"]:
                after[name] = original(home, state["replaced"][name], name)
        else:
            path = ROOT / source
            if not path.is_file():
                hint = " Run python -B bridge/build.py first." if source.endswith(".jar") else ""
                raise ValueError(f"missing {source}.{hint}")
            after[name] = path.read_bytes()
            state["files"][name] = digest(after[name])
    update_rules(home, before, after, old, state, uninstall)
    update_hook(home, before, after, old, state, hook, uninstall, backup)
    before[MANIFEST] = raw
    after[MANIFEST] = None if uninstall else json_bytes(state)
    preserve = [k for k in SKILL if state["replaced"].get(k) == backup]
    saved = apply(home, before, after, backup, preserve)
    if uninstall:
        for directory in ("ai-adb/bridge", "ai-adb", "skills/ai-adb/agents", "skills/ai-adb"):
            try:
                (home / directory).rmdir()  # only if empty
            except OSError:
                pass
    return {"action": "unchanged" if before == after else "uninstalled" if uninstall else "installed",
            "home": str(home), "backup": saved, "guide": state.get("guide"),
            "hook_registered": bool(state.get("hook"))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--uninstall", action="store_true", help="remove this installation")
    parser.add_argument("--hook", action="store_true", help="register an optional Bash PreToolUse check")
    parser.add_argument("--replace-skill", action="store_true", help="back up and replace a conflicting skill")
    args = parser.parse_args()
    if args.uninstall and (args.hook or args.replace_skill):
        parser.error("--uninstall cannot be combined with install flags")
    home = os.getenv("CODEX_HOME") or Path.home() / ".codex"
    try:
        result = install(home, **vars(args))
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    if result.get("hook_registered"):
        result["review"] = "Review the optional command in Codex /hooks. No trust settings were changed."
    print(json.dumps(result))


if __name__ == "__main__":
    main()
