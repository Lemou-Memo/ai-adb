"""A watchdog owns one non-mirroring screen. Only a local file mailbox is used."""
import base64
import contextlib
import json
import os
from pathlib import Path
import queue
import subprocess as sp
import sys
import threading
import time
import traceback
import uuid

from media_writer import Record

HIDDEN = getattr(sp, "CREATE_NO_WINDOW", 0)
ROOT = Path(__file__).resolve().parent


def publish(path, data):
    tmp = path.with_suffix(".writing")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    for i in range(10):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if i == 9:
                raise
            time.sleep(.02)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@contextlib.contextmanager
def lock(path, timeout=0):
    """A kernel lock also disappears on an unclean process exit."""
    until = time.monotonic() + timeout
    with path.open("a+b") as f:
        f.seek(0)
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= until:
                    raise TimeoutError(f"lock busy: {path.name}")
                time.sleep(.04)
        yield


def alive(folder):
    try:
        with lock(folder/"life.lock"):
            return False
    except TimeoutError:
        return True


def adb(serial, *args, timeout=12):
    if "AI_ADB_SIM_ROOT" in os.environ:
        import fake_device
        return fake_device.adb(os.environ["AI_ADB_SIM_ROOT"], serial, *args, timeout=timeout)
    p = sp.run(["adb", "-s", serial, *map(str, args)], stdin=sp.DEVNULL,
               capture_output=True, timeout=timeout, creationflags=HIDDEN)
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout).decode("utf-8", "replace")[:600].strip()
                           or f"adb returned {p.returncode}")
    return p.stdout.decode("utf-8", "replace")


class Screen:
    def __init__(self, config):
        self.cfg = config
        self.process = None
        self.inbox = queue.Queue()

    def _reader(self):
        try:
            stream = self.process.stdout
            while True:
                header = stream.readline(128)
                if not header.startswith(b"AIADB "):
                    raise EOFError(f"display stream closed or invalid: {header[:60]!r}")
                _, action, length = header.split()
                size = int(length)
                if not 0 <= size <= 64*1024*1024:
                    raise ValueError("bad frame size")
                frame = stream.read(size)
                if len(frame) != size:
                    raise EOFError("short frame")
                self.inbox.put((action.decode("ascii"), base64.b64decode(frame, validate=True)))
        except Exception as exc:
            self.inbox.put(exc)

    def receive(self, expected):
        try:
            msg = self.inbox.get(timeout=8)
        except queue.Empty:
            raise TimeoutError("no reply from display bridge")
        if isinstance(msg, Exception):
            raise msg
        action, data = msg
        if action != expected:
            raise IOError(f"expected {expected}, received {action}")
        return data

    def ask(self, action):
        self.process.stdin.write((action + "\n").encode("ascii"))
        self.process.stdin.flush()
        data = self.receive("pong" if action == "ping" else action)
        if action != "ping" and not data:
            raise ValueError("screen has no frame yet")
        return data

    def start(self):
        c = self.cfg
        if "AI_ADB_SIM_ROOT" in os.environ or c["serial"] == "SIMULATED":
            raise RuntimeError("refusing real transport for simulation")
        path = "/data/local/tmp/" + c["name"] + ".jar"
        if not (ROOT/"bridge/ai-screen.jar").is_file():
            raise FileNotFoundError("Build bridge/ai-screen.jar with python bridge/build.py first")
        adb(c["serial"], "push", ROOT/"bridge/ai-screen.jar", path)
        try:
            command = (f"CLASSPATH={path} app_process / --nice-name={c['name']} "
                       f"AiScreen {c['name']} {c['width']} {c['height']} {c['dpi']}")
            self.process = sp.Popen(["adb", "-s", c["serial"], "shell", "-T", command],
                                    stdin=sp.PIPE, stdout=sp.PIPE, stderr=sys.stderr,
                                    creationflags=HIDDEN)
            threading.Thread(target=self._reader, daemon=True).start()
            display = int(self.receive("ready"))
            if display <= 0:
                raise ValueError("invalid virtual display ID")
            return display
        finally:
            # The dex is mapped. Leave no shared binary for another client to replace.
            adb(c["serial"], "shell", "rm", "-f", path, timeout=5)

    def stop(self):
        p = self.process
        if p is None:
            return
        with contextlib.suppress(OSError):
            p.stdin.write(b"quit\n")
            p.stdin.close()
        try:
            p.wait(timeout=4)
        except sp.TimeoutExpired:
            p.kill()
            p.wait()


def serve(folder):
    config = read(folder/"config.json")
    ttl = config["idle"]
    screen = None
    record = None
    last = None
    with lock(folder/"life.lock"):
        try:
            display = None
            if config["slot"] != "X":
                if config.get("sim_root"):
                    import fake_device
                    screen = fake_device.Screen(config)
                else:
                    screen = Screen(config)
                display = screen.start()
            info = dict(display=display, pid=os.getpid())
            publish(folder/"ready.json", info)
            # Do not outlive an interrupted 'open' before its slot was registered.
            for _ in range(100):
                if (folder/"committed").exists():
                    break
                time.sleep(.05)
            else:
                return
            touched = heartbeat = time.monotonic()
            while True:
                now = time.monotonic()
                # A long synchronous native command reusing X is activity.
                # Retain a full idle window for subsequent steps and cleanup.
                if config["slot"] == "X" and now - heartbeat >= 1:
                    try:
                        with lock(folder.parent/"native.lock"):
                            pass
                    except TimeoutError:
                        touched = now
                    heartbeat = now
                if screen and screen.process.poll() is not None:
                    raise EOFError("ADB connection closed")
                if screen and now - heartbeat > 8:
                    screen.ask("ping")
                    heartbeat = now
                if record:
                    try:
                        if record.expired():
                            last = record.finish()
                            record = None
                            touched = time.monotonic()
                        elif record.due():
                            record.feed(screen.ask("jpg"))
                    except Exception as e:
                        record.abort()
                        record = None
                        touched = time.monotonic()
                        last = {"error": str(e)}
                        traceback.print_exc()
                request = folder/"request.json"
                if not request.exists():
                    if record is None and now - touched > ttl:
                        break
                    time.sleep(.015 if record else (.045 if now-touched < 10 else .2))
                    continue
                req = read(request)
                request.unlink()
                op = req["op"]
                reply = folder/(req["id"] + ".reply")
                if op != "status":
                    touched = now
                try:
                    if time.time() > req["deadline"]:
                        raise ValueError("expired request")
                    result = {}
                    if op == "close":
                        break
                    elif op == "screenshot":
                        data = screen.ask("png")
                        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                            raise ValueError("invalid PNG")
                        path = Path(req["path"])
                        path.parent.mkdir(exist_ok=True, parents=True)
                        with path.open("xb") as f:
                            f.write(data)
                        result = dict(path=str(path), bytes=len(data))
                    elif op == "record":
                        if record:
                            raise ValueError("recording already active")
                        first = screen.ask("jpg")
                        record = Record(Path(req["path"]), req["fps"], req["seconds"])
                        try:
                            record.feed(first)
                        except Exception:
                            record.abort()
                            record = None
                            raise
                        last = None
                        result = dict(path=req["path"], seconds=req["seconds"], fps=req["fps"])
                    elif op == "stop-record":
                        if record:
                            try:
                                last = record.finish()
                            finally:
                                record = None
                        if not last or "error" in last:
                            raise ValueError((last or {}).get("error", "no recording"))
                        result = last
                    elif op in ("status", "keep"):
                        if screen and op == "keep":
                            screen.ask("ping")
                        result = dict(recording=bool(record), last_recording=last,
                                      idle_left=max(0, round(ttl-(now-touched))))
                    else:
                        raise ValueError("unknown request")
                    publish(reply, {"result": result})
                except Exception as exc:
                    publish(reply, {"error": str(exc)})
                    if isinstance(exc, (TimeoutError, EOFError, BrokenPipeError)):
                        raise
        finally:
            if screen:
                screen.stop()
            if record:
                try:
                    last = record.finish()
                except Exception as e:
                    last = dict(error=str(e))
            publish(folder/"ended.json", {"last_recording": last})


def call(folder, op, **kwargs):
    request_id = uuid.uuid4().hex
    reply = folder/(request_id + ".reply")
    if not alive(folder) or (folder/"request.json").exists():
        raise RuntimeError("session closed or still busy")
    publish(folder/"request.json", dict(op=op, id=request_id, deadline=time.time()+12, **kwargs))
    until = time.monotonic()+40
    while time.monotonic() < until:
        if reply.exists():
            answer = read(reply)
            reply.unlink()
            if "error" in answer:
                raise RuntimeError(answer["error"])
            return answer["result"]
        if not alive(folder):
            if op == "close" and (folder/"ended.json").exists():
                return read(folder/"ended.json")
            raise RuntimeError(f"session exited: {folder/'host.log'}")
        time.sleep(.025)
    raise TimeoutError(f"session timed out: {folder/'host.log'}")


def start(folder, config):
    folder.mkdir()
    publish(folder/"config.json", config)
    with (folder/"host.log").open("xb") as log:
        p = sp.Popen([sys.executable, "-B", "-X", "utf8", str(ROOT/"host.py"), str(folder)],
                     stdin=sp.DEVNULL, stdout=log, stderr=log, close_fds=True,
                     creationflags=(sp.DETACHED_PROCESS | sp.CREATE_NEW_PROCESS_GROUP)
                     if os.name == "nt" else 0, start_new_session=os.name != "nt")
    until = time.monotonic()+24
    while time.monotonic() < until:
        if (folder/"ready.json").exists():
            threading.Thread(target=p.wait, daemon=True).start()
            return read(folder/"ready.json")
        if p.poll() is not None:
            raise RuntimeError(f"could not start session: {folder/'host.log'}")
        time.sleep(.06)
    p.kill()
    p.wait()
    raise TimeoutError(f"startup timeout: {folder/'host.log'}")


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
