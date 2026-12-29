"""Install only in temporary profiles. No SDK, ADB or real Codex home needed."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import install


class InstallerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # The Windows runner may expose TEMP via its 8.3 alias. The installer
        # canonicalizes CODEX_HOME, including for rollback write targets.
        base = Path(tmp.name).resolve()
        self.root = base / "source"
        self.home = base / "profile with spaces 测试"
        self.home.mkdir()
        for name in (*install.FILES.values(), "install.py"):
            dst = self.root / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            if name.endswith(".jar"):
                dst.write_bytes(b"placeholder for local file copying")
            else:
                shutil.copyfile(install.ROOT / name, dst)
        self.patch = patch.object(install, "ROOT", self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.rules = self.home / "AGENTS.md"
        self.override = self.home / "AGENTS.override.md"
        self.hooks = self.home / "hooks.json"
        self.skill = self.home / install.SKILL[0]
        self.tool = self.home / "ai-adb/ai_adb.py"

    def files(self):
        return {p.relative_to(self.home): p.read_bytes() for p in self.home.rglob("*") if p.is_file()}

    def cli(self, *args):
        stdout = subprocess.check_output([sys.executable, "-B", self.root / "install.py", *args],
                                         cwd=self.home, env=dict(os.environ, CODEX_HOME=str(self.home)))
        return json.loads(stdout)

    def test_default_cli_idempotence_and_cleanup(self):
        self.assertEqual(self.cli()["action"], "installed")
        before = self.files()
        self.assertTrue(self.skill.is_file())
        self.assertFalse(self.hooks.exists())
        self.assertIn(str(self.tool), self.rules.read_text("utf8"))
        self.assertEqual(self.cli()["action"], "unchanged")
        self.assertEqual(before, self.files())
        for name, src in install.FILES.items():
            self.assertEqual((self.home / name).read_bytes(), (self.root / src).read_bytes())
        self.assertEqual(self.cli("--uninstall")["action"], "uninstalled")
        self.assertFalse(self.rules.exists() or self.skill.exists() or self.tool.exists())
        self.assertEqual(self.cli("--uninstall")["action"], "unchanged")

    def test_precedence_preservation_and_migration(self):
        self.rules.write_bytes(b"\xef\xbb\xbforiginal\r\n")
        self.override.write_bytes(b"  \n")
        install.install(self.home)
        self.assertIn(install.START.encode(), self.rules.read_bytes())
        self.override.write_bytes(b"override")
        install.install(self.home)
        self.assertEqual(self.rules.read_bytes(), b"\xef\xbb\xbforiginal\r\n")
        self.assertIn(install.START.encode(), self.override.read_bytes())
        self.override.write_bytes(self.override.read_bytes() + b"\nnew rule\n")
        install.install(self.home, uninstall=True)
        self.assertEqual(self.override.read_bytes(), b"override\nnew rule\n")

    def test_existing_skill_requires_opt_in_and_restores(self):
        self.skill.parent.mkdir(parents=True)
        self.skill.write_bytes(b"original")
        notes = self.skill.parent / "notes.md"
        notes.write_bytes(b"keep")
        before = self.files()
        with self.assertRaisesRegex(ValueError, "replace-skill"):
            install.install(self.home)
        self.assertEqual(before, self.files())
        result = install.install(self.home, replace_skill=True)
        self.assertEqual((Path(result["backup"]) / install.SKILL[0]).read_bytes(), b"original")
        (self.root / "ai_adb.py").write_bytes(b"next release")
        install.install(self.home)
        self.assertEqual(self.tool.read_bytes(), b"next release")
        install.install(self.home, uninstall=True)
        self.assertEqual(self.skill.read_bytes(), b"original")
        self.assertEqual(notes.read_bytes(), b"keep")

    def test_edited_file_or_unowned_tool_is_protected(self):
        self.tool.parent.mkdir()
        self.tool.write_bytes(b"mine")
        with self.assertRaisesRegex(ValueError, "modified"):
            install.install(self.home, replace_skill=True)
        self.tool.unlink()
        install.install(self.home)
        self.tool.write_bytes(b"manual change")
        for uninstall in (False, True):
            before = self.files()
            with self.assertRaisesRegex(ValueError, "modified"):
                install.install(self.home, uninstall=uninstall)
            self.assertEqual(before, self.files())

    def test_optional_hook_preserves_other_settings(self):
        config = self.home / "config.toml"
        config.write_bytes(b"# leave trust alone")
        original = b'{"description": "keep", "hooks": {"PreToolUse": [{"matcher":"Other","hooks":[]}]}}\n'
        self.hooks.write_bytes(original)
        result = self.cli("--hook")
        self.assertTrue(result["hook_registered"])
        self.assertEqual(self.cli()["action"], "unchanged")
        self.assertEqual(self.cli("--hook")["action"], "unchanged")
        groups = json.loads(self.hooks.read_bytes())["hooks"]["PreToolUse"]
        self.assertEqual([g["matcher"] for g in groups], ["Other", "Bash"])
        command = groups[-1]["hooks"][0]["command"]
        self.assertIn(str(self.home / "ai-adb/codex_hook.py"), command)
        self.assertNotIn(str(self.root), command)
        self.cli("--uninstall")
        self.assertEqual(config.read_bytes(), b"# leave trust alone")
        self.assertEqual(self.hooks.read_bytes(), original)

    def test_hook_merge_after_other_edits(self):
        install.install(self.home, hook=True)
        obj = json.loads(self.hooks.read_bytes())
        obj["hooks"]["SessionStart"] = [{"hooks": [], "matcher": "startup"}]
        self.hooks.write_bytes(install.json_bytes(obj))
        (self.root / "codex_hook.py").write_bytes(b"# next release")
        install.install(self.home)
        install.install(self.home, uninstall=True)
        self.assertEqual(json.loads(self.hooks.read_bytes()), {"hooks": {"SessionStart": obj["hooks"]["SessionStart"]}})

    def test_invalid_configuration_fails_without_partial_changes(self):
        for content in (b"{", b'{"hooks":false}', b'{"hooks":{},"hooks":{}}'):
            self.hooks.write_bytes(content)
            before = self.files()
            with self.assertRaises(ValueError):
                install.install(self.home, hook=True)
            self.assertEqual(before, self.files())

    def test_failed_install_rolls_back(self):
        self.rules.write_bytes(b"user rules")
        original = install.write

        def fail_manifest(path, data):
            if path == self.home / install.MANIFEST:
                raise OSError("test failure")
            return original(path, data)

        with patch.object(install, "write", side_effect=fail_manifest):
            with self.assertRaisesRegex(OSError, "test failure"):
                install.install(self.home, hook=True)
        self.assertFalse(self.hooks.exists() or self.tool.exists() or self.skill.exists())
        self.assertEqual(self.rules.read_bytes(), b"user rules")


if __name__ == "__main__":
    unittest.main()
