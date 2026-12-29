"""No Android device required. Run from ai-adb with python -B -m unittest discover -s tests."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ai_adb as cli
import host


class Sessions(unittest.TestCase):
    def setUp(self):
        self.c = dict(slot="A", owner="someone", serial="test", display=7,
                      package="dev.example.app", name="aiadb_A_unique", width=1024, height=640)
        self.apps = cli.windows("""
    Display: mDisplayId=0 (organized)
    mCurrentFocus=Window{aaa u0 com.example.launcher/.Home}
    mFocusedApp=ActivityRecord{bbb u0 com.example.launcher/.Home t9}
    Display: mDisplayId=7 (organized)
    mCurrentFocus=null
    mFocusedApp=ActivityRecord{ccc u0 dev.example.app/.ProbeActivity t12}
""")
        self.names = {0: "main", 7: self.c["name"]}

    def test_different_foreground_on_main_allowed(self):
        f = cli.verified(self.c, self.names, self.apps)
        self.assertIsNone(f["mCurrentFocus"])
        self.assertEqual(self.c["package"], f["mFocusedApp"])

    def test_recycled_display_and_main_blocked(self):
        for name, display in [("replacement", 7), (self.c["name"], 0)]:
            with self.assertRaises(RuntimeError):
                cli.verified(dict(self.c, display=display), {display: name}, self.apps)

    def test_foreign_window_or_unknown_blocked(self):
        for other in ("com.android.settings", "?", "com.android.permissioncontroller"):
            self.apps[7]["mCurrentFocus"] = other
            with self.assertRaises(RuntimeError):
                cli.verified(self.c, self.names, self.apps)

    def test_no_duplicate_package_and_mutual_exclusion(self):
        sessions = {"A": self.c}
        self.assertEqual(cli.available(sessions, "auto", "other.app"), "B")
        for slot, pkg in [("auto", self.c["package"]), ("X", None), ("A", "other.app")]:
            with self.assertRaises(RuntimeError):
                cli.available(sessions, slot, pkg)
        with self.assertRaises(RuntimeError):
            cli.available({"X": self.c}, "auto", "other.app")

    def test_no_cross_session_operations(self):
        with patch.object(cli, "active", return_value={"A": self.c}), patch.object(host, "call") as send:
            for op in ("close", "back", "screenshot", "keep"):
                args = cli.parse(["--owner", "other", "A", op])
                with self.assertRaises(RuntimeError):
                    cli.execute(args, Path("."))
            send.assert_not_called()

    def test_coordinate_and_duration_checks(self):
        for args in (["tap", "1024", "0"], ["tap", "-1", "20"],
                     ["swipe", "20", "5", "30", "640"],
                     ["swipe", "20", "5", "30", "60", "--ms", "7000"]):
            with self.assertRaises(ValueError):
                cli.input_args(cli.parse(["A", *args]), self.c)
        self.assertEqual(cli.input_args(cli.parse(["A","tap","1023","639"]), self.c), "tap 1023 639")

    def test_prior_task_is_not_moved(self):
        self.apps[7]["mFocusedApp"] = None
        raw = "Display #0 (activities from top to bottom):\n * Hist #0: ActivityRecord{abc u0 dev.example.app/.Main t1}"
        with patch.object(host, "adb", return_value=raw) as send:
            with self.assertRaisesRegex(RuntimeError, "has a task"):
                cli.open_app(self.c, self.names, self.apps)
            self.assertEqual(send.call_count, 1)

    def test_usb_wifi_same_lock_and_no_orphan_pointer(self):
        with patch.object(host, "adb", return_value="123456\n"):
            self.assertEqual(cli.identity("192.0.2.1:5555"), cli.identity("123456"))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            host.publish(root/"A.json", {"name": "aborted"})
            self.assertEqual(cli.active(root), {})

    def test_reject_overlong_or_unsafe_package_before_launch(self):
        with patch.object(host, "start") as start:
            for pkg in ("com.test;exit", "bad value", "-x", "a/b"):
                with self.assertRaises(ValueError):
                    cli.create(cli.parse(["A", "open", pkg] if pkg != "-x" else
                                         ["A", "open", "--", pkg]), Path("."), {}, "test")
            start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
