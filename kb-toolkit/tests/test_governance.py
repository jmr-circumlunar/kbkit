"""在隔离目录验证门禁、接入范围和无损补齐。"""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "components" / "tools"))
import check_gates as gates
import normalize_frontmatter as norm

NOTE = ('---\ntype: note\ntitle: "交接"\nproject: "试点甲"\nkind: 现状\nstate: 生效\n'
        'created: 2026-01-01\nupdated: 2026-01-01\nsource: 会议记录\n---\n# 交接\n')
PARTIAL = ('\ufeff---\r\nstate: 暂缓\r\ncreated: 2026-01-05\r\n保留字段:\r\n  内容: |\r\n'
           '    原始说明\r\n    第二行\r\nmodule: 我的模块\r\ntags: [自定义, 代码]\r\n---\r\n# 正文\r\n原样保留')


class GovernanceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="kb-gates-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / "库 有空格"
        self.vault.mkdir()
        self.path = self.root / "kb-config.json"
        self.config()

    def config(self, *, portable=True, **vault):
        self.cfg = {"vault": {"path": str(self.vault), **vault}, "memory": {"portable": portable}}
        self.path.write_text(json.dumps(self.cfg), encoding="utf-8")

    def note(self, rel, value):
        p = self.vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(value.encode("utf-8") if isinstance(value, str) else value)
        return p

    def cli(self, module, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        argv = ["tool", "--config", str(self.path), *args]
        if module is norm:
            argv += ["--workspace", str(self.root)]
        with patch.object(sys, "argv", argv), redirect_stdout(out), redirect_stderr(err):
            actual = module.main()
        self.assertEqual(actual, code, msg=err.getvalue())
        return out.getvalue()

    def test_lite_and_custom_use_their_actual_directories(self):
        for layout, dirs in [
            ("lite-4", {k: gates.DEFAULT_DIRS[k] for k in gates.LITE_KEYS}),
            ("custom", {"index": "路由", "projects": "工程", "experience": "经验", "assets": "素材"}),
        ]:
            with self.subTest(layout=layout):
                self.config(portable=False, layout=layout, dirs=dirs)
                for d in dirs.values():
                    (self.vault / d).mkdir(exist_ok=True)
                self.note(dirs["projects"] + "/试点甲/代码/交接.md", NOTE)
                result = json.loads(self.cli(gates, "--json", "--strict"))
                self.assertEqual(result["fail_total"], 0, result["fails"])
                self.assertNotIn("G1", result["skipped"])

    def test_default_layout_is_still_checked(self):
        self.config(portable=False, layout="default-7")
        report = json.loads(self.cli(gates, "--strict", "--json", code=1))
        self.assertEqual(len(report["fails"]["G1"]), 7)

    def test_portable_bootstrap_and_unregistered_project(self):
        self.note("00-索引/工作空间上下文.md", NOTE.replace("type: note", "type: index"))
        result = json.loads(self.cli(gates, "--json", "--strict"))
        self.assertIn("G1", result["skipped"])
        for i in range(4):
            self.note(f"10-项目/试点甲/项目记忆/交接{i}.md", NOTE)
        result = json.loads(self.cli(gates, "--json", "--strict"))
        self.assertEqual(result["meta_count"], 5)

    def test_attach_only_skips_existing_notes_and_stamped_files(self):
        self.config(attachOnly=True, layout="custom", dirs={"projects": "研发"})
        self.note("其他资料/旧库.md", b"\xff")
        self.note("研发/试点甲/设计/存量.md", b"\xff")
        p = self.note("研发/试点甲/项目记忆/交接.md", NOTE + "<!-- kb-memory-v1 abc -->")
        report = json.loads(self.cli(gates, "--json", "--strict"))
        self.assertEqual(report["meta_count"], 1)
        self.assertEqual(report["scope"], "项目记忆")
        p.write_bytes((PARTIAL + "<!-- kb-memory-v1 abc -->").encode())
        original = p.read_bytes()
        self.cli(norm, "--apply")
        self.assertEqual(p.read_bytes(), original)
        self.assertFalse((self.root / "_automation").exists())

    def test_skip_hidden_and_linked_paths_including_windows_junction(self):
        for name in (".history", ".drafts", ".kb", ".trash", ".obsidian", ".any"):
            self.note("10-项目/试点甲/项目记忆/" + name + "/历史.md", b"\xff")
        self.note(".隐藏.md", b"\xff")
        outside = self.root / "其他库"
        outside.mkdir()
        (outside / "禁止访问.md").write_bytes(b"\xff")
        link = self.vault / "目录链接"
        if os.name == "nt":
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                            "$ErrorActionPreference='Stop'; New-Item -ItemType Junction "
                            "-Path $env:KB_TEST_LINK -Target $env:KB_TEST_TARGET | Out-Null"],
                           check=True, env={**os.environ, "KB_TEST_LINK": str(link), "KB_TEST_TARGET": str(outside)})
        else:
            link.symlink_to(outside, target_is_directory=True)
        self.assertEqual(json.loads(self.cli(gates, "--json"))["meta_count"], 0)
        self.cli(norm, "--apply")
        self.assertEqual((outside / "禁止访问.md").read_bytes(), b"\xff")

    def test_preview_then_apply_is_non_destructive_and_repeatable(self):
        self.config(layout="custom", dirs={"projects": "工程"})
        p = self.note("工程/试点甲/代码/交接.md", PARTIAL)
        original = p.read_bytes()
        self.assertIn("拟补充 1 篇", self.cli(norm))
        self.assertEqual(p.read_bytes(), original)
        self.assertFalse((self.root / "_automation").exists())
        self.cli(norm, "--apply")
        after = p.read_bytes()
        self.assertTrue(after.startswith(b"\xef\xbb\xbf---\r\n"))
        self.assertTrue(after.endswith(PARTIAL.split("\r\n", 1)[1].encode()))
        self.assertIn('project: "试点甲"\r\n', after.decode("utf-8-sig"))
        self.assertNotIn(b"\r\r\n", after)
        self.assertIn("拟补充 0 篇", self.cli(norm, "--apply"))
        self.assertEqual(after, p.read_bytes())
        before = list((self.root / "_automation/state/kb-write").glob("*/before/**/交接.md"))
        self.assertEqual(len(before), 1)
        self.assertEqual(before[0].read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
