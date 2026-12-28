"""隔离回归测试。运行 python -B -m unittest discover -s tests -p test_storage.py -v"""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import zipfile

TOOLS = Path(__file__).resolve().parents[1] / "components" / "tools"
sys.path.insert(0, str(TOOLS))
import kb_write as write
import kb_backup as backup


class TempVault(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="kb-test-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.vault = self.root / "项目 笔记"
        self.vault.mkdir()
        self.notes = self.vault / "当前.md"
        self.notes.write_bytes(b"# Intro\r\nV1\r\n")
        state = patch.object(write, "WORKSPACE_OVERRIDE", str(self.root))
        state.start()
        self.addCleanup(state.stop)

    def cli(self, script, *args, stdin=None):
        return subprocess.run([sys.executable, "-B", str(TOOLS / script), *map(str, args)],
                              input=stdin, capture_output=True, cwd=self.root, encoding="utf-8")

    def apply(self, ops):
        plan = write.build_plan(self.vault, ops)
        return write.apply_operations(self.vault, ops, plan["planHash"], self.root)


class TestWrite(TempVault):
    def test_empty_config_never_writes_current_directory(self):
        cfg = self.root / "config.json"
        cfg.write_text('{"initialized":true,"vault":{}}', encoding="utf-8")
        result = self.cli("kb_write.py", "--config", cfg, "plan", "--ops", "-",
                          stdin='[{"op":"create","path":"wrong.md","content":"x"}]')
        self.assertEqual(2, result.returncode)
        self.assertIn("vault.path", result.stderr)

    def test_cli_stdin_unicode_and_json_receipt(self):
        data = json.dumps([dict(op="create", path="新 项目/会议.md", content="试行")], ensure_ascii=False)
        common = ("kb_write.py", "--workspace", self.root, "--vault", self.vault)
        plan = self.cli(*common, "plan", "--ops", "-", "--json", stdin=data)
        self.assertEqual(0, plan.returncode, plan.stderr)
        result = self.cli(*common, "apply", "--ops", "-", "--plan-hash", json.loads(plan.stdout)["planHash"],
                          "--json", stdin=data)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(json.loads(result.stdout)["txnId"])
        self.assertEqual("试行", (self.vault / "新 项目/会议.md").read_text(encoding="utf-8"))

    def test_refuse_ambiguous_paths_and_missing_source(self):
        for name in ("../x.md", "/x.md", "C:" + "/x.md", ".Git/x.md", "foo/.Obsidian/x.md",
                     "NUL.md", "x.md:y.md", "x.txt", "a//b.md", "a. /b.md"):
            with self.subTest(name=name), self.assertRaises(write.WriteError):
                write.build_plan(self.vault, [dict(op="create", path=name, content="y")])
        with self.assertRaises(write.WriteError):
            write.build_plan(self.vault, [dict(op="move", path="missing.md", to="a.md")])
        with self.assertRaises(write.WriteError):
            write.build_plan(self.vault, [dict(op="create", path=n, content="") for n in ("A.md", "a.md")])

    def test_plan_does_not_transfer_to_other_vault_or_stale_file(self):
        ops = [dict(op="replace", path=self.notes.name, content="V2")]
        plan = write.build_plan(self.vault, ops)
        other = self.root / "另一个库"
        other.mkdir()
        (other / self.notes.name).write_bytes(self.notes.read_bytes())
        with self.assertRaises(write.WriteError):
            write.apply_operations(other, ops, plan["planHash"])
        self.notes.write_bytes(b"external")
        with self.assertRaises(write.WriteError):
            write.apply_operations(self.vault, ops, plan["planHash"])
        self.assertEqual(b"external", self.notes.read_bytes())

    def test_section_preserves_bom_and_ignores_fenced_heading(self):
        self.notes.write_bytes(b"\xef\xbb\xbf# H\r\n~~~\r\n## Child\r\n~~~\r\n## Child")
        self.apply([dict(op="replace_section", path=self.notes.name, heading="H > Child", content="real")])
        self.assertEqual(b"\xef\xbb\xbf# H\r\n~~~\r\n## Child\r\n~~~\r\n## Child\r\nreal\r\n",
                         self.notes.read_bytes())
        self.notes.write_bytes(b"# H\n## Child\n## Child\n")
        with self.assertRaises(write.WriteError):
            self.apply([dict(op="replace_section", path=self.notes.name, heading="H > Child", content="real")])

    def test_move_delete_and_integrity_checked_trash_restore(self):
        before = self.notes.read_bytes()
        receipt = self.apply([dict(op="move", path=self.notes.name, to="子目录/旧.md"),
                              dict(op="delete", path="子目录/旧.md")])
        self.assertFalse(self.notes.exists())
        args = SimpleNamespace(action="restore", txn=receipt["txnId"], force=False)
        trash = Path(receipt["trashDir"]) / "子目录/旧.md"
        trash.write_bytes(b"damaged")
        with self.assertRaises(write.WriteError):
            write.trash_cmd(args, self.vault)
        trash.write_bytes(before)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(0, write.trash_cmd(args, self.vault))
        self.assertEqual(before, (self.vault / "子目录/旧.md").read_bytes())
        args.txn = "../something"
        with self.assertRaises(write.WriteError):
            write.trash_cmd(args, self.vault)

    def test_external_edit_to_untouched_file_survives_rollback(self):
        before = self.notes.read_bytes()
        other = self.vault / "other.md"
        other.write_bytes(b"other")
        original = write.atomic_write

        def interleave(p, data, **kw):
            if p == self.notes and data == b"V2":
                other.write_bytes(b"external")
            return original(p, data, **kw)

        with patch.object(write, "atomic_write", interleave), self.assertRaises(write.WriteError):
            self.apply([dict(op="replace", path=self.notes.name, content="V2"),
                        dict(op="replace", path=other.name, content="V3")])
        self.assertEqual(before, self.notes.read_bytes())
        self.assertEqual(b"external", other.read_bytes())
        self.assertFalse((self.vault / ".kb-write.lock").exists())
        journal = next((self.root / "_automation/state/kb-write").glob("*/journal.json"))
        self.assertEqual("rolled_back", json.loads(journal.read_text(encoding="utf-8"))["state"])

    def test_receipt_failure_rolls_back_create_move_delete(self):
        before = self.notes.read_bytes()
        original = write.save_json

        def fail_receipt(p, data):
            if p.parent.name == "write-receipts":
                raise OSError("simulated full disk")
            return original(p, data)

        with patch.object(write, "save_json", fail_receipt), self.assertRaises(write.WriteError):
            self.apply([dict(op="move", path=self.notes.name, to="moved.md"),
                        dict(op="delete", path="moved.md"),
                        dict(op="create", path="another.md", content="x")])
        self.assertEqual(before, self.notes.read_bytes())
        self.assertEqual([self.notes], list(self.vault.rglob("*.md")))

    def test_late_edit_is_preserved_and_manual_recovery_reported(self):
        original = write.atomic_write

        def interleave(p, data, **kw):
            if p == self.vault / "other.md":
                self.notes.write_bytes(b"external")
                raise OSError("simulated error")
            return original(p, data, **kw)

        with patch.object(write, "atomic_write", interleave), self.assertRaisesRegex(write.WriteError, "人工核对"):
            self.apply([dict(op="replace", path=self.notes.name, content="V2"),
                        dict(op="create", path="other.md", content="V3")])
        self.assertEqual(b"external", self.notes.read_bytes())
        journal = next((self.root / "_automation/state/kb-write").glob("*/journal.json"))
        self.assertEqual("rollback_failed", json.loads(journal.read_text(encoding="utf-8"))["state"])

    def test_exclusive_lock(self):
        with write.vault_lock(self.vault), self.assertRaisesRegex(write.WriteError, "锁定"):
            self.apply([dict(op="delete", path=self.notes.name)])
        self.assertTrue(self.notes.exists())


class TestBackup(TempVault):
    def archive(self, data, *, bad=None, extra=False):
        path = self.root / "fixture.zip"
        manifest = dict(format="kb-backup-1", fileCount=len(data), files={}, totalBytes=0)
        with zipfile.ZipFile(path, "w") as z:
            for rel, content in data.items():
                manifest["files"][rel] = dict(size=len(content), sha256=backup.sha_bytes(content))
                manifest["totalBytes"] += len(content)
                z.writestr(rel, content if rel != bad else b"!" * len(content))
            z.writestr("_manifest.json", json.dumps(manifest))
            if extra:
                z.writestr("extra.md", b"unexpected")
        return path

    def test_roundtrip_and_machine_readable_json(self):
        ignored = self.vault / "nested/.obsidian"
        ignored.mkdir(parents=True)
        (ignored / "private.json").write_bytes(b"private")
        (self.vault / "图.bin").write_bytes(bytes(range(256)))
        args = ("kb_backup.py", "--vault", self.vault, "create", "--out", self.root / "备份", "--json")
        first = self.cli(*args)
        self.assertEqual(0, first.returncode, first.stderr)
        path = json.loads(first.stdout)["zip"]
        self.assertNotEqual(path, json.loads(self.cli(*args).stdout)["zip"])
        self.assertEqual(0, self.cli("kb_backup.py", "verify", path).returncode)
        for existing in (True, False):
            dst = self.root / ("restore-%s" % existing)
            if existing:
                dst.mkdir()
            result = self.cli("kb_backup.py", "restore", path, "--to", dst)
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertEqual(self.notes.read_bytes(), (dst / self.notes.name).read_bytes())
            self.assertEqual(bytes(range(256)), (dst / "图.bin").read_bytes())
            self.assertFalse((dst / "nested/.obsidian/private.json").exists())

    def test_backup_cannot_include_itself(self):
        result = self.cli("kb_backup.py", "--vault", self.vault, "create", "--out", self.vault / "backup")
        self.assertNotEqual(0, result.returncode)
        self.assertFalse(list(self.vault.rglob("*.zip")))

    def test_damaged_last_file_leaves_existing_and_new_destination_unchanged(self):
        path = self.archive({self.notes.name: b"new", "last.md": b"bad"}, bad="last.md")
        before = self.notes.read_bytes()
        self.assertNotEqual(0, self.cli("kb_backup.py", "verify", path).returncode)
        for dest in (self.vault, self.root / "new"):
            result = self.cli("kb_backup.py", "restore", path, "--to", dest, "--force")
            self.assertNotEqual(0, result.returncode)
        self.assertEqual(before, self.notes.read_bytes())
        self.assertFalse((self.root / "new").exists())

    def test_manifest_and_unsafe_names_rejected(self):
        for rel in ("../escape.md", "/abs.md", "D:" + "/abs.md", "a\\b.md", ".obsidian/data.json", "com1.md"):
            path = self.archive({rel: b"bad"})
            with self.subTest(rel=rel), zipfile.ZipFile(path) as z, self.assertRaises(ValueError):
                backup.verify_archive(z)
        for data, extra in (({"a.md": b"", "A.md": b""}, False), ({"a.md": b"ok"}, True)):
            with zipfile.ZipFile(self.archive(data, extra=extra)) as z, self.assertRaises(ValueError):
                backup.verify_archive(z)
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("_manifest.json", "{}")
        with zipfile.ZipFile(path) as z, self.assertRaises(ValueError):
            backup.verify_archive(z)

    def test_force_merge_rolls_back_on_copy_failure(self):
        stage = self.root / "stage"
        stage.mkdir()
        before = self.notes.read_bytes()
        (stage / self.notes.name).write_bytes(b"new")
        files = {self.notes.name: {"sha256": backup.sha_bytes(b"new")}, "missing.md": {}}
        with self.assertRaises(OSError):
            backup.merge_snapshot(stage, self.vault, files, True)
        self.assertEqual(before, self.notes.read_bytes())
        self.assertFalse((self.vault / "missing.md").exists())


if __name__ == "__main__":
    unittest.main()
