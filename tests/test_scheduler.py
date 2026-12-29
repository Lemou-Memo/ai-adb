"""Offline validation. Never select an Android device or start adb."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import ai_adb as cli
import host
import scheduler


class Scheduling(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ai-adb-sim-")
        self.addCleanup(tmp.cleanup)
        self.sim = Path(tmp.name).resolve()
        self.root = self.sim/"sessions"
        self.root.mkdir()
        env = patch.dict(os.environ, AI_ADB_SIM_ROOT=str(self.sim))
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("AI_ADB_IN_EXEC", None)

    def test_signals_and_partial_telemetry(self):
        policy = scheduler.settings(self.root)
        self.assertEqual(policy["max_slots"], 4)
        for key, value in [("thermal_status", 3), ("gpu_pct", 90),
                           ("mem_available_mib", 767), ("cpu_pct", 85)]:
            self.assertIn(key, scheduler.pressure({key: value}, policy, 0)[0])
        self.assertFalse(scheduler.pressure({}, policy, 1))
        self.assertTrue(scheduler.pressure({}, policy, 2))
        self.assertFalse(scheduler.pressure({"cpu_pct": 15, "mem_available_mib": 1024}, policy, 2))
        with self.assertRaises(ValueError):
            scheduler.settings(self.root, {"max_slots": 7})
        self.assertEqual(scheduler.settings(self.root), policy)

    def test_abandoned_ticket_has_no_priority(self):
        token = "a"*32
        (self.root/(token+".wait")).touch()
        host.publish(self.root/"queue.json", [{"kind": "X", "id": token, "expires": time.time()+120}])
        self.assertEqual(scheduler.wait_for(self.root, "auto", 0, lambda: 123), 123)
        self.assertEqual(scheduler.pending(self.root), [])

    def test_expiry_and_requeue_after_pressure(self):
        def busy():
            raise scheduler.Busy("gpu_pct")
        with self.assertRaisesRegex(scheduler.Busy, "gpu_pct"):
            scheduler.wait_for(self.root, "auto", 1, busy)
        self.assertEqual(scheduler.pending(self.root), [])
        self.assertFalse(list(self.root.glob("*.wait")))
        results = iter([98, 10])
        def retry():
            if next(results) > 85:
                busy()
            return "healthy"
        self.assertEqual(scheduler.wait_for(self.root, "auto", 5, retry), "healthy")

    def native(self, owner, query="shell getprop ro.serialno", wait=0, kind="run"):
        a = cli.parse(["--owner", owner, kind, "--wait", str(wait), "--", *query.split()])
        a.serial = "SIMULATED"
        return cli.native(a, self.root)

    def test_native_runs_under_lock_and_releases_after_failure(self):
        def prove_lock(*args):
            self.assertTrue(cli.active(self.root)["X"]["running"])
            self.assertRaises(scheduler.Busy, cli.available, cli.active(self.root), "auto", "org.example")
            raise RuntimeError("deliberate")
        with patch.object(host, "adb", side_effect=prove_lock):
            with self.assertRaisesRegex(RuntimeError, "deliberate"):
                self.native("alice")
        self.assertEqual(cli.active(self.root), {})
        with patch("subprocess.run", side_effect=AssertionError("external command")):
            with self.assertRaisesRegex(ValueError, "disabled"):
                self.native("alice", "python test.py", kind="exec")
        self.assertEqual(cli.active(self.root), {})

    def test_native_waits_behind_x_and_holder_can_finish(self):
        def cli_x(action):
            a = cli.parse(["--owner", "holder", "X", action])
            a.serial = "SIMULATED"
            with host.lock(self.root/"operations.lock", timeout=5):
                return cli.execute(a, self.root)
        cli_x("open")
        with contextlib.redirect_stdout(io.StringIO()) as capture, ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.native, "next", wait=10)
            try:
                deadline = time.monotonic()+4
                while not (self.root/"queue.json").exists() and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertEqual(host.read(self.root/"queue.json")[0]["kind"], "run")
                self.assertFalse(future.done())
                self.assertEqual(self.native("holder"), 0)
                self.assertFalse(future.done())
            finally:
                cli_x("close")
            self.assertEqual(future.result(timeout=6), 0)
        self.assertEqual(capture.getvalue().split(), ["SIMULATED", "SIMULATED"])
        self.assertEqual(scheduler.pending(self.root), [])

    def test_native_preserves_command_exit_code_and_inherited_serial(self):
        # Use the host interpreter as a stand-in for an existing test script.
        os.environ.pop("AI_ADB_SIM_ROOT")
        a = cli.parse(["--owner", "user", "exec", "--", sys.executable, "-c",
                       "import os,sys; sys.exit(7 if os.environ['ANDROID_SERIAL']=='unit' else 1)"])
        a.serial = "unit"
        self.assertEqual(cli.native(a, self.root), 7)
        self.assertEqual(cli.active(self.root), {})
        a = cli.parse(["--owner", "user", "run", "--", "exec-out", "screencap", "-p"])
        a.serial = "unit"
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as f:
            cli.native(a, self.root)
            self.assertEqual(f.call_args.args[0], ["adb", "-s", "unit", "exec-out", "screencap", "-p"])
            self.assertNotIn("stdout", f.call_args.kwargs)

    def test_performance_profile_and_target_guard(self):
        self.assertEqual(cli.parse(["auto", "open", "--profile", "performance"]).slot, "X")
        for command in ["-s other shell", "kill-server", "connect example"]:
            with self.assertRaises(ValueError):
                self.native("user", command)


if __name__ == "__main__":
    unittest.main()
