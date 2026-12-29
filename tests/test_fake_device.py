"""Exercise the simulation with the production command parser, entirely offline."""

from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import ai_adb
import fake_device


class SimulatedTabletTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ai-adb-sim-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.serial = fake_device.SERIAL
        self.adb = partial(fake_device.adb, self.root, self.serial)
        for mock in (patch("subprocess.Popen", side_effect=AssertionError("external command")),
                     patch.object(ai_adb.host, "adb", partial(fake_device.adb, self.root))):
            mock.start()
            self.addCleanup(mock.stop)

    def screen(self, name, package):
        c = dict(name=name, package=package, width=360, height=640, serial=self.serial,
                 sim_root=str(self.root))
        screen = fake_device.Screen(c)
        self.addCleanup(screen.stop)
        c["display"] = screen.start()
        return screen, c

    def test_two_screens(self):
        self.assertEqual(ai_adb.identity(self.serial), self.serial)
        left, a = self.screen("left", "app.left")
        right, b = self.screen("right", "app.right")
        self.assertNotEqual(a["display"], b["display"])
        for config in (a, b):
            ai_adb.open_app(config, *ai_adb.inspect(self.serial))
        result = ai_adb.inspect(self.serial)
        self.assertIsNone(ai_adb.verified(a, *result)["mCurrentFocus"])
        self.assertEqual(ai_adb.verified(b, *result)["mCurrentFocus"], "app.right")
        for screen, config in ((left, a), (right, b)):
            data = screen.ask("png")
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(struct.unpack(">II", data[16:24]), (360, 640))
            self.assertIn(config["package"].encode(), data)
            with self.assertRaises(NotImplementedError):
                screen.ask("jpg")
        for config, cmd in ((a, "tap 10 20"), (b, "swipe 20 30 40 50 300"), (b, "keyevent KEYCODE_BACK")):
            self.adb("shell", f'input -d {config["display"]} {cmd}')
        events = fake_device.snapshot(self.root)["events"]
        self.assertEqual(events[0], dict(display=a["display"], command="tap 10 20", package="app.left"))
        self.assertEqual([e["package"] for e in events[1:]], ["app.right", "app.right"])
        left.stop()
        with self.assertRaises(EOFError):
            left.ask("ping")
        self.assertEqual(right.ask("ping"), b"")
        right.stop()
        self.assertEqual(list(fake_device.snapshot(self.root)["displays"]), ["0"])

    def test_fail_closed(self):
        with self.assertRaises(ValueError):
            fake_device.snapshot(Path(tempfile.gettempdir()))
        with self.assertRaises(ValueError):
            fake_device.adb(self.root, "OTHER", "shell", "getprop ro.serialno")
        for cmd in ("input tap 1 2", "input -d 0 tap 2 3", "input -d 87 tap 7 4", "anything"):
            with self.assertRaises(ValueError):
                self.adb("shell", cmd)
        _, config = self.screen("blocked", "com.simulated.background")
        with self.assertRaisesRegex(RuntimeError, "task on display 0"):
            ai_adb.open_app(config, *ai_adb.inspect(self.serial))
        self.assertFalse(fake_device.snapshot(self.root)["events"])

    def test_concurrent_events_are_preserved(self):
        _, c = self.screen("shared", "com.example.offline")
        ai_adb.open_app(c, *ai_adb.inspect(self.serial))
        cmds = [f"tap {i} 5" for i in range(12)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(self.adb, "shell", f'input -d {c["display"]} {cmd}') for cmd in cmds]
            for job in jobs:
                job.result()
        self.assertCountEqual([e["command"] for e in fake_device.snapshot(self.root)["events"]], cmds)
