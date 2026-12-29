"""Run the production CLI and watchdogs against a temporary synthetic tablet.

Only the process, scheduling and routing behavior is under test. This cannot
measure real Android device capacity, render apps or verify physical input.
"""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time

import fake_device
import host


CLI = Path(__file__).resolve().with_name("ai_adb.py")
REFUSALS = {
    "foreign_input": "owned by a different session",
    "foreign_release": "owned by a different session",
    "out_of_bounds": "coordinates outside",
    "duplicate_package": "package reserved",
    "exclusive_conflict": "exclusive and shared",
    "high_load": "cpu_pct",
    "capacity": "all configured slots busy",
}


class Failure(Exception):
    """Only controlled messages from this file may be printed in CI."""


def check(condition, message):
    if not condition:
        raise Failure(message)


class Simulation:
    def __init__(self, root):
        self.root = root
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("AI_ADB_", "ANDROID_", "PYTHON"))}
        self.env.update(AI_ADB_SIM_ROOT=str(root), PATH="", LOCALAPPDATA=str(root),
                        PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1")
        self.initial = fake_device.snapshot(root)["displays"]
        self.rejected = []

    def run(self, owner, *args, reject=None):
        # Every operation starts an independent client process, including status.
        cmd = [sys.executable, "-B", "-X", "utf8", str(CLI), "--owner", owner, *map(str, args)]
        p = subprocess.run(cmd, cwd=self.root, env=self.env, timeout=45, stdin=subprocess.DEVNULL,
                           capture_output=True, encoding="utf-8", creationflags=host.HIDDEN)
        label = " ".join(map(str, args[:2]))
        try:
            row = json.loads(p.stdout)
        except json.JSONDecodeError:
            raise Failure(f"{label} returned invalid JSON (exit {p.returncode})") from None
        if reject is not None:
            check(p.returncode == 1 and row.get("ok") is False, f"{reject} unexpectedly succeeded")
            check(REFUSALS[reject] in row.get("error", ""), f"{reject} failed for the wrong reason")
            self.rejected.append(reject)
        else:
            check(p.returncode == 0 and row.get("ok") is True, f"{label} failed")
            check(row.get("serial") == fake_device.SERIAL and row.get("simulated") is True,
                  "expected a simulated CLI response")
        return row

    def open(self, owner):
        pkg = f"com.sample.{owner}"
        row = self.run(owner, "auto", "open", pkg, "--wait", 20, "--idle", 30)
        check(row["package"] == pkg and row["display"] > 0, "wrong application or main display")
        return row

    def clean(self):
        summary = self.run("observer", "status")
        check(not summary["sessions"], "session still active")
        check(fake_device.snapshot(self.root)["displays"] == self.initial, "screen not released")
        check(not summary["queue"] and not self.queue(), "stale queue entries")

    def exercise(self, i, owner, session):
        slot, display, pkg = session["slot"], session["display"], session["package"]
        rows = self.run(owner, "status")["sessions"]
        check([r["slot"] for r in rows if r["mine"]] == [slot], "owner mismatch")
        check(all(r["ready"] for r in rows), "display missing or outside target application")
        tap = f"tap {10 + i} {20 + i}"
        swipe = f"swipe {30 + i} 40 {50 + i} 60"
        self.run(owner, slot, *tap.split())
        self.run(owner, slot, *swipe.split(), "--ms", 300)
        image = self.root / f"{owner}.png"
        self.run(owner, slot, "screenshot", image)
        data = image.read_bytes()
        marker = f'SIMULATED display={display} name={session["session"]} package={pkg}'
        check(data.startswith(b"\x89PNG\r\n\x1a\n") and marker.encode() in data, "wrong screenshot")
        check(struct.unpack(">II", data[16:24]) == (1280, 800), "wrong screenshot dimensions")
        return [(display, pkg, command) for command in (tap, swipe + " 300")]

    def batch(self, n):
        start = len(fake_device.snapshot(self.root)["events"])
        owners = [f"batch{n}user{i}" for i in range(n)]
        with ThreadPoolExecutor(max_workers=n) as pool:
            sessions = list(pool.map(self.open, owners))
            check(len({s["slot"] for s in sessions}) == n, "duplicate slot")
            check(len({s["display"] for s in sessions}) == n, "duplicate display")
            check(len(fake_device.snapshot(self.root)["displays"]) == n + 1, "wrong screen count")
            if n == 1:
                self.reject_conflicts(owners[0], sessions[0])
            if n == 6:
                self.run("extra", "auto", "open", "com.sample.extra", "--wait", 0, reject="capacity")
            expected = list(pool.map(self.exercise, range(n), owners, sessions))
            events = fake_device.snapshot(self.root)["events"][start:]
            actual = [(e["display"], e["package"], e["command"]) for e in events]
            check(sorted(actual) == sorted(e for pair in expected for e in pair), "input misrouted")
            closing = [pool.submit(self.run, owner, s["slot"], "close")
                       for owner, s in zip(owners, sessions)]
            for job in closing:
                check(job.result()["closed"], "close did not complete")
        self.clean()
        return dict(clients=n, distinct_displays=n, owners_checked=n,
                    routed_inputs=len(actual), verified_pngs=n, released=n)

    def reject_conflicts(self, owner, session):
        slot = session["slot"]
        self.run("other", slot, "tap", 10, 20, reject="foreign_input")
        self.run("other", slot, "close", reject="foreign_release")
        self.run(owner, slot, "tap", -1, 0, reject="out_of_bounds")
        self.run("other", "auto", "open", session["package"], "--wait", 0, reject="duplicate_package")
        self.run("other", "X", "open", "--wait", 0, reject="exclusive_conflict")
        metrics = self.root / "metrics.json"
        host.publish(metrics, dict(cpu_pct=98, gpu_pct=None, mem_available_mib=512, thermal_status=0))
        try:
            result = self.run("busy", "auto", "open", "com.sample.busy", "--wait", 0,
                              reject="high_load")
            check("mem_available_mib" in result["error"], "missing memory pressure")
        finally:
            metrics.unlink(missing_ok=True)

    def queue(self):
        path = self.root / "sessions" / "queue.json"
        return host.read(path) if path.exists() else []

    def wait_queued(self, job, length):
        # Synchronize on actual registration instead of guessing process start times.
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if job.done():
                job.result()
                raise Failure("waiter bypassed the exclusive reservation")
            if len(self.queue()) == length:
                return
            time.sleep(.05)
        raise Failure("waiter did not enter the queue")

    def fifo(self):
        self.run("config", "configure", "--max-slots", 1)
        self.run("holder", "X", "open", "--wait", 0, "--idle", 30)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.open, "first")
            self.wait_queued(first, 1)
            second = pool.submit(self.open, "second")
            self.wait_queued(second, 2)
            check(self.run("observer", "status")["queue"] == ["auto", "auto"],
                  "status did not report both waiters")
            self.run("holder", "X", "close")
            a = first.result(timeout=10)
            check(not second.done() and len(self.queue()) == 1, "FIFO order or capacity violated")
            self.run("first", a["slot"], "close")
            b = second.result(timeout=10)
            self.run("second", b["slot"], "close")
        self.clean()
        return dict(waiters=2, admitted=["first", "second"], released=True)

    def shutdown(self):
        # An assertion failure may leave detached test watchdogs alive.
        for path in (self.root / "sessions").glob("*/config.json"):
            c = host.read(path)
            if c.get("serial") == fake_device.SERIAL and c.get("sim_root") == str(self.root):
                if host.alive(path.parent):
                    host.call(path.parent, "close")


def main():
    report = dict(ok=False, mode="offline", device=fake_device.SERIAL,
                  hardware_performance_measured=False, batches=[])
    try:
        with tempfile.TemporaryDirectory(prefix="ai-adb-sim-") as folder:
            sim = Simulation(Path(folder).resolve())
            try:
                sim.run("config", "configure", "--max-slots", 6)
                for n in (1, 2, 3, 4, 6):
                    report["batches"].append(sim.batch(n))
                check(set(sim.rejected) == set(REFUSALS), "missing negative test")
                report["rejected"] = sim.rejected
                report["fifo"] = sim.fifo()
            finally:
                sim.shutdown()
        report["ok"] = True
    except Exception as exc:
        report["error"] = str(exc) if isinstance(exc, Failure) else type(exc).__name__
    print(json.dumps(report, separators=(",", ":")))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
