"""独立进程端到端测试，数据只在临时项目中生成。"""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import unittest

KIT = Path(__file__).resolve().parents[1]
DECISION = dict(type="决策", title="报表格式", summary="使用逗号分隔的 CSV", reason="对端仅支持 CSV",
                source="file:需求.md#L2-L3", tags=["导出", "报表"])


class ProjectCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="kb-test-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "中文 项目"
        self.root.mkdir()
        self.doc = self.root / "需求.md"
        self.doc.write_text("# 需求\n导出 CSV\n对端只读 CSV\n无关段落\n", encoding="utf-8")
        self.ws = self.root / ".kb"
        self.vault = self.ws / "知识库"

    def proc(self, args, data=None, code=0):
        p = subprocess.run([sys.executable, "-B", *map(str, args)], cwd=self.root, timeout=90,
                           env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1",
                                "KB_CONFIG": str(self.base / "无关配置.json")},
                           input=json.dumps(data, ensure_ascii=False) if data is not None else None,
                           capture_output=True, encoding="utf-8", errors="replace")
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return p.stdout if code == 0 else p.stderr + p.stdout

    def start(self, *args, code=0):
        return self.proc([KIT / "start.py", "--workspace", self.root, *args], code=code)

    def cli(self, *args, data=None, code=0):
        text = self.proc([self.ws / "kb.py", *args], data=data, code=code)
        return json.loads(text) if not code else text

    def save(self, item, *args):
        argv = ["remember", "--file", "-", *args]
        preview = self.cli(*argv, data=item)
        self.assertEqual(preview["result"], "preview")
        result = self.cli(*argv, "--apply", preview["planHash"], data=item)
        self.assertEqual(result["result"], "saved")
        return result

    def test_first_run_repeated_and_coverage(self):
        self.start("--link", "--dry-run")
        self.assertFalse(self.ws.exists())
        entry = self.root / "AGENTS.md"
        entry.write_text("保留用户规则", encoding="utf-8")
        self.start("--link")
        self.start("--link")
        self.assertEqual(entry.read_text(encoding="utf-8"), "保留用户规则")
        self.assertFalse((self.ws / ".codebuddy/settings.json").exists())
        self.assertEqual(len(list(self.vault.rglob("*.md"))), 1)
        self.assertEqual(self.cli("inventory")["total"], 1)
        self.assertEqual(self.cli("recall")["matched"], 0)
        self.save([DECISION, dict(type="待办", title="试跑", summary="测试导出", next="交给对方核验",
                                  owner="验收人", source="评审会第 2 项")])
        self.assertEqual(self.cli("recall", "报表格式")["results"][0]["reason"], DECISION["reason"])
        self.assertEqual(self.cli("recall", "--project", "中文 项目乙")["matched"], 0)
        self.assertTrue(self.cli("inventory")["files"][0]["cited"])
        self.assertEqual(self.cli("review")["next_steps"][0]["owner"], "验收人")
        self.assertEqual(self.cli("search", "CSV", "--project", self.root.name, "--json")[0]["project"], self.root.name)
        self.assertEqual(self.cli("remember", "--file", "-", data=DECISION)["result"], "unchanged")
        self.assertEqual(self.cli("gates", "--json")["fail_total"], 0)
        self.assertTrue(self.cli("selftest", "--json")["ok"])

    def test_navigation_recovery_stale_plan_and_manual_override(self):
        self.start()
        self.save(DECISION)
        nav = next(self.vault.rglob("00-项目记忆-索引.md"))
        current = nav.read_bytes()
        nav.unlink()
        self.assertEqual(self.cli("review")["navigation"]["status"],"needs_repair")
        repair = self.cli("navigation")
        self.assertFalse(nav.exists())
        nav.write_bytes(b"# hand edited")
        self.cli("navigation", "--apply", repair["planHash"], code=2)
        self.assertEqual(self.cli("review")["navigation"]["status"],"manual_check")
        self.assertEqual(nav.read_bytes(), b"# hand edited")
        nav.unlink()
        self.assertEqual(self.cli("navigation","--apply",repair["planHash"])["result"],"saved")
        self.assertEqual(nav.read_bytes(),current)
        self.assertEqual(self.cli("navigation")["result"],"unchanged")
        self.assertFalse((self.ws/"_automation/state/kb-index").exists())

    def test_draft_promote_revise_close_history(self):
        self.start()
        self.save(dict(DECISION, status="待确认"))
        self.assertEqual(self.cli("recall")["matched"], 0)
        self.assertFalse(self.cli("search", "CSV", "--json"))
        self.assertEqual(self.cli("recall", "--pending")["matched"], 1)
        self.save(DECISION, "--revise")
        self.assertEqual(self.cli("recall", "--pending")["matched"], 0)
        new = dict(DECISION, summary="改用 JSON", reason="新版接口升级", source="联调确认单 42")
        self.cli("remember", "--file", "-", data=new, code=2)
        self.save(new, "--revise")
        self.assertFalse(self.cli("search", "CSV", "--json"))
        self.assertEqual(self.cli("recall", "--history")["results"][0]["summary"], DECISION["summary"])
        self.assertEqual(self.cli("recall")["results"][0]["revision"], 2)
        self.save(dict(new, status="已终结", summary="报表下线"), "--revise")
        self.assertEqual(self.cli("recall")["matched"], 0)
        self.assertEqual(self.cli("recall", "--history")["matched"], 3)
        self.assertFalse(self.cli("search", "JSON", "--json"))

    def test_prepare_visible_archives_keeps_pending_and_history_out_of_default_search(self):
        self.start("--mode","index")
        self.save(DECISION)
        self.save(dict(DECISION,summary="改用 JSON",reason="新接口联调通过",source="新接口验收清单第 6 项"),"--revise")
        self.save(dict(type="约束",title="尚待核对",summary="仅供核实",status="待确认",source="提案第三项"))
        plan = self.cli("archives")
        self.assertEqual(len(plan["changes"]),2)
        self.cli("archives","--apply","invalid",code=2)
        self.assertEqual(self.cli("archives","--apply",plan["planHash"])["result"],"moved")
        self.assertIn("_待确认",self.cli("recall","--pending")["results"][0]["path"])
        self.assertIn("_历史版本",self.cli("recall","--history")["results"][0]["path"])
        self.assertFalse(self.cli("search","CSV","--json"))
        self.assertFalse(self.cli("search","仅供核实","--json"))
        self.assertEqual(self.cli("archives")["result"], "unchanged")

    def test_old_vault_and_wiki(self):
        old = self.base / "旧 资料"
        old.mkdir()
        p = old / "旧资料.md"
        p.write_bytes(b"# old\n")
        self.start("--vault", old, code=2)
        self.assertFalse(self.ws.exists())
        self.start("--vault", old, "--existing", "--mode", "wiki", "--projects-dir", "工程")
        self.assertEqual(list(old.iterdir()), [p])
        self.start()
        self.save(DECISION)
        self.assertTrue(self.cli("search", "报表格式", "--json")[0]["path"].startswith("工程/"))
        self.assertTrue(self.cli("selftest", "--json")["ok"])
        self.assertEqual(p.read_bytes(), b"# old\n")
        self.start("--project", "违规换项目", code=2)

    def test_conflict_manual_change_and_source_drift(self):
        self.start()
        args = ["remember", "--file", "-"]
        prev = self.cli(*args, data=DECISION)
        self.doc.write_text("# 原文\n开始变更\n新接口\n", encoding="utf-8")
        self.cli(*args, "--apply", prev["planHash"], data=DECISION, code=2)
        self.assertFalse((self.vault / "10-项目").exists())
        self.doc.write_text("# 更新\n导出 CSV\n对端只读 CSV\n", encoding="utf-8")
        self.save(DECISION)
        self.doc.write_text("# 更新\n导出 XML\n对端只读 XML\n", encoding="utf-8")
        row = self.cli("recall")["results"][0]
        self.assertIn("来源已变更", row["warnings"])
        path = self.vault / row["path"]
        path.write_text("手工更新", encoding="utf-8")
        self.cli(*args, "--revise", data=DECISION, code=2)
        self.assertEqual(path.read_text(encoding="utf-8"), "手工更新")
        self.assertTrue(self.cli("recall")["skipped"])

    def test_input_boundaries(self):
        self.start()
        for change in (dict(title="../越界"), dict(title="NUL"), dict(reason=""), dict(source=""),
                       dict(source="file:需求.md#L99"), dict(source="file:../需求.md"),
                       dict(summary="示例 " + "api_key" + "=" + "fake" * 3), dict(next="\n# 覆盖")):
            with self.subTest(keys=list(change)):
                self.cli("remember", "--file", "-", data=[DECISION, dict(DECISION, title="另一条") | change], code=2)
        self.assertFalse((self.vault / "10-项目").exists())

    def test_guard_bound_workspace_and_preview_duplicates(self):
        self.start()
        self.save(DECISION)
        self.cli("init", code=1)
        self.cli("config", "reset", code=1)
        self.cli("backup", "--vault", str(self.base), "list", code=1)
        candidate = self.cli("remember", "--file", "-", data=dict(DECISION, title="同一结论"))
        self.assertEqual(len(candidate["possible_duplicates"]), 1)
        delta = self.cli("remember", "--file", "-", "--revise", data=dict(DECISION, summary="改成 XML"))
        self.assertEqual(delta["replaces"][0]["summary"], DECISION["summary"])
        self.assertEqual(self.cli("recall")["results"][0]["summary"], DECISION["summary"])

    def test_every_category_iosafe_and_backup(self):
        self.start("--link")
        self.assertTrue((self.root / "AGENTS.md").exists())
        items = [dict(DECISION, type=t, title=t + "样例", summary="这是" + t + "样例", next="验证")
                 for t in ("目标", "约束", "决策", "进展", "问题", "经验", "待办")]
        self.save(items)
        self.assertFalse(self.cli("review")["check_missing"])
        self.assertEqual(self.cli("recall")["matched"], 7)
        self.assertEqual(self.cli("gates", "--json")["fail_total"], 0)
        z = self.cli("backup", "create", "--json")["zip"]
        restored = self.base / "恢复"
        self.proc([self.ws / "kb.py", "backup", "restore", z, "--to", restored])
        self.assertEqual({p.relative_to(restored): p.read_bytes() for p in restored.rglob("*.md")},
                         {p.relative_to(self.vault): p.read_bytes() for p in self.vault.rglob("*.md")})


if __name__ == "__main__":
    unittest.main()
