"""Offline synthetic Codex events. Never execute the example commands."""

import contextlib
import io
import json
import unittest
from unittest.mock import patch

from codex_hook import decision, direct_adb, main


def event(command):
    return dict(hook_event_name="PreToolUse", tool_name="Bash", tool_input={"command": command})


class HookTest(unittest.TestCase):
    def test_direct(self):
        for command in (
            "adb devices", "AdB.EXE help", "/opt/sdk/adb shell id", r".\adb.exe version",
            r'& "C:\Test SDK\adb.exe" shell id', "command adb shell id",
            "A=1 /sdk/adb devices", "Get-Date; adb.exe shell id", "true && adb shell",
            "echo test | adb shell cat", "echo test\nadb shell id",
            r"Start-Process -FilePath 'D:\tools\adb.exe' -ArgumentList version",
            "echo 'adb is a word'; adb devices",
        ):
            with self.subTest(command=command):
                self.assertTrue(direct_adb(command))

    def test_non_commands(self):
        for command in (
            "python ai_adb.py -s SERIAL run -- shell id", r".\ai-adb.cmd X exec -- adb shell id",
            "ai-adb.cmd status", "myadb devices", "adb.py", "Get-Command adb",
            "git add adb.exe", "echo 'run this; adb shell id'", "Write-Output 'adb devices'",
            'rg "adb" docs', "cat <<'DOC'\nadb shell\nDOC", "# adb devices\necho ok",
            "$doc = @'\r\nadb shell id\r\n'@", 'echo "a | adb shell cat"',
        ):
            with self.subTest(command=command):
                self.assertIsNone(decision(event(command)))

    def test_scope(self):
        for data in (None, [], {}, event(None), event(7),
                     dict(event("adb"), tool_name="Read"),
                     dict(event("adb"), hook_event_name="PostToolUse")):
            self.assertIsNone(decision(data))

    def test_stdin_stdout(self):
        def run(raw):
            output = io.StringIO()
            with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(raw))), contextlib.redirect_stdout(output):
                main()
            return output.getvalue()

        self.assertEqual(run(b"invalid"), "")
        self.assertEqual(run(json.dumps(event("echo adb")).encode()), "")
        result = json.loads(run(json.dumps(event("adb devices")).encode()))
        denial = result["hookSpecificOutput"]
        self.assertEqual(denial["hookEventName"], "PreToolUse")
        self.assertEqual(denial["permissionDecision"], "deny")
        self.assertIn('ai_adb.py" -s SERIAL run -- shell', denial["permissionDecisionReason"])
