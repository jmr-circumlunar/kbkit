"""Run python -B -m unittest discover -s tests -p test_sensitive.py -v"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile


TOOLS = Path(__file__).resolve().parents[1] / "components" / "tools"
SCANNER = TOOLS / "scan_sensitive.py"
sys.path.insert(0, str(TOOLS))
import scan_sensitive as scanner


class TestSensitive(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.package = self.root / "发布内容"
        self.package.mkdir()
        self.words = self.root / "private.txt"
        self.term = "demo-" + "PrivateName"
        self.words.write_text(self.term + "\n", encoding="utf-8-sig")

    def cli(self, *args, stdin=None):
        return subprocess.run([sys.executable, "-B", str(SCANNER), *map(str, args)], input=stdin,
                              cwd=self.root, capture_output=True, encoding="utf-8")

    def test_private_terms_scan_scripts_config_self_and_unnamed_text(self):
        filenames = ["scan_sensitive.py", "install.ps1", "install.sh", "配置.json.example", "readme.md",
                     "main.js", "theme.css", ".obsidian/config", "LICENSE", "script.vbs", "notes.dat"]
        for name in filenames:
            path = self.package / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("first\n" + self.term.lower(), encoding="utf-16" if name.endswith(".ps1") else "utf-8")
        result = self.cli(self.package, "--denylist", self.words, "--json")
        self.assertEqual(1, result.returncode, result.stderr)
        hits = json.loads(result.stdout)
        self.assertEqual(set(filenames), {h["file"] for h in hits})
        self.assertEqual({2}, {h["line"] for h in hits})
        self.assertNotIn(self.term.lower(), (result.stdout + result.stderr).lower())

    def test_sensitive_path_and_credentials_never_echoed(self):
        names = [self.term + ".md", "safe.json"]
        key = "fake" + "Key" * 11
        for name in names:
            (self.package / name).write_text(json.dumps({"apiKey": key}), encoding="utf-8")
        result = self.cli(self.package, "--denylist", "-", stdin=self.term + "\n")
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertIn("凭据赋值", result.stdout)
        self.assertIn("已隐藏路径", result.stdout)
        for secret in (self.term, key, str(self.root)):
            self.assertNotIn(secret, result.stdout + result.stderr)

    def test_detect_paths_and_network_addresses_with_placeholders(self):
        lines = ["{{VAULT}} " + "E:" + "\\资料\\项目", "/" + "Users/" + "userX/notes",
                 "/" + "home/" + "demo/dir", "private " + ".".join(("10", "1", "2", "3")),
                 "demo@" + "local.test", "Bearer " + "m" * 30, "password" + "=mock-credential"]
        (self.package / "config.template").write_text("\n".join(lines), encoding="utf-8")
        hits = scanner.scan(self.package)
        self.assertEqual(set(range(1, len(lines) + 1)), {h["line"] for h in hits})
        self.assertTrue(all("snippet" not in h for h in hits))

    def test_scanner_itself_and_placeholders_are_clean(self):
        (self.package / SCANNER.name).write_bytes(SCANNER.read_bytes())
        (self.package / "demo.md").write_text(
            "Bearer {{MCP_TOKEN}}\nhttp://127.0.0.1:27123\n版本 V1.2.3.4\n" + 'password' + '="{{PASSWORD}}"',
            encoding="utf-8")
        self.assertEqual([], scanner.scan(self.package))

    def test_zip_checks_every_member_no_extraction(self):
        path = self.root / "交付.zip"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("kb-toolkit/components/notes.md", self.term)
            z.writestr("kb-toolkit/.git/config", self.term)
            z.writestr("kb-toolkit/payload.bin", b"\0\1")
        result = self.cli(path, "--json", "--private-terms", self.words)
        self.assertEqual(1, result.returncode, result.stderr)
        self.assertEqual(3, len(json.loads(result.stdout)))
        self.assertNotIn(self.term, result.stdout)
        self.assertFalse((self.root / "kb-toolkit").exists())

    def test_words_inside_package_and_empty_or_invalid_inputs_fail_closed(self):
        private = self.package / "do-not-ship.txt"
        private.write_bytes(self.words.read_bytes())
        self.assertEqual(2, self.cli(self.package, "--denylist", private).returncode)
        self.assertEqual(2, self.cli(self.package, "--denylist", "-", stdin="").returncode)
        self.assertEqual(2, self.cli(self.root / "missing.zip").returncode)
        empty = self.root / "empty"
        empty.mkdir()
        self.assertEqual(2, self.cli(empty).returncode)


if __name__ == "__main__":
    unittest.main()
