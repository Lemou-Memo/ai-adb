"""Per-device policy and a crash-resistant, cooperative FIFO for new work."""
import contextlib
import datetime as dt
import json
from pathlib import Path
import time
import uuid

import host
import metrics

SLOTS = "ABCDEF"
DEFAULTS = dict(max_slots=4, cpu_limit=85, gpu_limit=90, min_memory=768, thermal_limit=3)
BOUNDS = dict(max_slots=(1, len(SLOTS)), cpu_limit=(1, 100), gpu_limit=(1, 100),
              min_memory=(0, 131072), thermal_limit=(1, 6))


class Busy(RuntimeError):
    """Only transient conflicts qualify for waiting."""


def settings(root, changes=None):
    path = root/"policy.json"
    values = DEFAULTS.copy()
    if path.exists():
        values.update(host.read(path))
    if changes:
        values.update(changes)
    for k, (lo, hi) in BOUNDS.items():
        if type(values[k]) is not int or not lo <= values[k] <= hi:
            raise ValueError(f"{k} must be {lo}..{hi}")
    if changes:
        host.publish(path, values)
    return values


def sample(serial, simulation=None):
    if simulation is not None:
        path = Path(simulation)/"metrics.json"
        return host.read(path) if path.exists() else dict(
            cpu_pct=15, gpu_pct=10, thermal_status=0, mem_available_mib=4096,
            mem_total_mib=8192, battery_c=28)
    return metrics.sample(serial, host.adb)


def pressure(values, policy, count):
    reasons = []
    for signal, setting in [("cpu_pct", "cpu_limit"), ("gpu_pct", "gpu_limit"),
                            ("thermal_status", "thermal_limit")]:
        v = values.get(signal)
        if v is not None and v >= policy[setting]:
            reasons.append(f"{signal}={v} >= {policy[setting]}")
    mem = values.get("mem_available_mib")
    if mem is not None and mem < policy["min_memory"]:
        reasons.append(f"mem_available_mib={mem} < {policy['min_memory']}")
    if count >= 2 and (mem is None or
                       (values.get("cpu_pct") is None and values.get("thermal_status") is None)):
        reasons.append("insufficient load data for more than two screens")
    return reasons


def audit(root, event, count, values=None, **fields):
    # No serial numbers, owners, app names, command lines or media paths.
    path = root/"load.jsonl"
    row = dict(time=dt.datetime.now(dt.timezone.utc).isoformat(), event=event,
               active=count, metrics=values, **fields)
    if path.exists() and path.stat().st_size > 1024*1024:
        path.replace(root/"load.previous.jsonl")
    with path.open("a", encoding="utf-8") as stream:
        print(json.dumps(row, separators=(",", ":")), file=stream)


def locked(path):
    try:
        with host.lock(path):
            return False
    except TimeoutError:
        return True


def pending(root, own=None):
    """Read live waiters only. Call under operations.lock."""
    path = root/"queue.json"
    if not path.exists():
        return []
    old = host.read(path)
    current = []
    for item in old:
        key = uuid.UUID(hex=item["id"]).hex
        lease = root/(key+".wait")
        if key == own or (item["expires"] > time.time() and lease.exists() and locked(lease)):
            current.append(item)
        elif lease.exists() and not locked(lease):
            lease.unlink(missing_ok=True)
    if len(old) != len(current):
        host.publish(path, current)
    return current


def remove(root, key):
    queue = pending(root, key)
    host.publish(root/"queue.json", [i for i in queue if i["id"] != key])


def wait_for(root, kind, seconds, attempt, *, reuse=None):
    """Call attempt under the device mutex. Never hold it while sleeping."""
    if type(seconds) is not int or not 0 <= seconds <= 3600:
        raise ValueError("--wait must be 0..3600 seconds")
    key = uuid.uuid4().hex
    lease = root/(key+".wait")
    end = time.monotonic() + seconds
    queued = False
    reason = "another operation is running"
    try:
        with host.lock(lease):
            try:
                while True:
                    remaining = end-time.monotonic()
                    if queued and remaining <= 0:
                        raise Busy(f"timed out waiting for {kind}: {reason}")
                    try:
                        guard = host.lock(root/"operations.lock", timeout=max(0, remaining))
                        with contextlib.ExitStack() as stack:
                            try:
                                stack.enter_context(guard)
                            except TimeoutError:
                                raise Busy("another device operation is running")
                            if queued and time.monotonic() >= end:
                                raise Busy(reason)
                            if reuse is not None:
                                existing = reuse()
                                if existing is not None:
                                    if queued:
                                        remove(root, key)
                                        queued = False
                                    return existing
                            queue = pending(root, key)
                            if not queued and seconds:
                                queue.append(dict(id=key, kind=kind, expires=time.time()+max(0, remaining)))
                                host.publish(root/"queue.json", queue)
                                queued = True
                            if queue and queue[0]["id"] != key:
                                raise Busy(f"waiting behind {queue[0]['kind']}")
                            result = attempt()
                            if queued:
                                remove(root, key)
                                queued = False
                            return result
                    except Busy as exc:
                        reason = str(exc)
                        if seconds == 0 or time.monotonic() >= end:
                            raise Busy(f"{kind} unavailable: {reason}") from None
                    time.sleep(min(.5, max(0, end-time.monotonic())))
            finally:
                if queued:
                    with contextlib.suppress(TimeoutError):
                        with host.lock(root/"operations.lock", timeout=.2):
                            remove(root, key)
    finally:
        lease.unlink(missing_ok=True)
