"""只在隔离项目试运行真实 CLI，不访问真实知识库或调度器。"""
import json
from datetime import datetime
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

KIT = Path(__file__).resolve().parents[1]


class Wizard(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="kb-guide-")
        self.addCleanup(td.cleanup)
        self.base = Path(td.name).resolve()
        self.project = self.base / "大桥 工程"
        self.project.mkdir()
        self.ws = self.project / ".kb"
        self.db = self.ws / "_automation/state/kb-index/index.db"
        self.cli = self.ws / "kb.py"
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", HOME=str(self.base),
                        USERPROFILE=str(self.base), KB_CONFIG=str(self.base / "foreign.json"))
        self.guide = [KIT / "guide.py", "--workspace", self.project]

    def call(self, *args, code=0, stdin=None, raw=False):
        p = subprocess.run([sys.executable, "-B", *map(str, args)], input=stdin, capture_output=True,
                           cwd=self.project, timeout=60, encoding="utf-8", env=self.env)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return (p.stdout + p.stderr) if raw or code else json.loads(p.stdout)

    def cfg(self):
        return json.loads((self.ws / ".codebuddy/kb-config.json").read_bytes())

    def test_inspect_and_preview_no_side_effects(self):
        self.assertFalse(self.call(*self.guide, "--inspect")["configured"])
        self.call(*self.guide, code=2)
        self.call(*self.guide, "--mode", "wiki", "--engine", "codex", "--tasks", "unknown", code=2)
        self.assertEqual(self.call(*self.guide, "--mode", "wiki", "--session", "both")["result"], "preview")
        self.assertFalse(list(self.project.iterdir()))

    def test_ask_low_budget_manual(self):
        text = self.call(*self.guide, "--ask", "--budget", "low", stdin="\n\n\n\n\n\ny\n", raw=True)
        self.assertIn("configured", text)
        self.assertEqual(self.cfg()["retrieval"]["mode"], "wiki")
        self.assertEqual(self.cfg()["automations"]["tasks"], [])
        self.assertFalse(self.db.exists())

    def test_optional_schedule_sessions_switch_and_repeat(self):
        flags = ["--mode", "wiki", "--session", "instructions", "--engine", "codex", "--tasks",
                 "daily,audit", "--time", "daily=21:15", "--sources", "codex", "--apply"]
        self.call(*self.guide, *flags)
        self.assertTrue((self.project / "AGENTS.md").exists())
        self.assertEqual(self.cfg()["diary"]["sources"], ["codex"])
        rows = self.cfg()["automations"]["tasks"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(not r["enabled"] for r in rows))
        self.assertEqual(rows[0]["time"], "21:15")
        self.assertEqual(rows[1]["policy"], "review")
        self.assertIn("codex",self.call(self.cli,"schedule","show","--task","daily")["prompt"])
        self.assertIn("不自动关闭候选",self.call(self.cli,"schedule","show","--task","audit")["prompt"])
        verified = self.call(self.cli,"schedule","plan","--engine","codex","--tasks","audit","--policy","verified")
        self.assertIn("自动新增已核实",verified["selected"][0]["prompt"])
        self.assertEqual(self.cfg()["automations"]["tasks"], rows)
        self.call(*self.guide, *flags)
        self.assertEqual(rows, self.cfg()["automations"]["tasks"])
        self.assertFalse(self.db.exists())
        self.call(self.cli, "guide", "--engine", "none", "--apply")
        self.assertEqual(self.cfg()["automations"]["tasks"], [])
        self.assertTrue((self.project / "AGENTS.md").exists())
        self.call(self.cli, "guide", "--mode", "index", "--apply")
        self.assertTrue(self.db.exists())
        stamp = self.db.stat().st_mtime_ns
        self.call(self.cli, "guide", "--mode", "wiki", "--apply")
        self.call(self.cli, "review")
        self.assertEqual(stamp, self.db.stat().st_mtime_ns)

    def test_portable_upgrade_preserves_data_and_backups(self):
        self.call(*self.guide,"--mode","wiki","--apply")
        vault = self.ws / "知识库"
        note = vault / "原记录.md"
        note.write_bytes(b"# old")
        previous = self.ws / "接力.md"
        previous.write_bytes(b"old instructions")
        for target in (self.ws / "toolkit.json",self.ws / ".codebuddy/kb-config.json"):
            item = json.loads(target.read_bytes())
            item.get("component",item)["version"] = "1.4.0"
            target.write_bytes(json.dumps(item).encode("utf-8"))
        upgrade = [KIT / "upgrade_portable.py","--workspace",self.project]
        self.call(*upgrade, raw=True)
        self.assertEqual(previous.read_bytes(), b"old instructions")
        self.call(*upgrade, "--apply", raw=True)
        self.assertEqual(self.cfg()["component"]["version"], "1.6.0")
        self.assertEqual(note.read_bytes(), b"# old")
        self.assertEqual(next((self.ws / "_automation/backups").glob("install-*/接力.md")).read_bytes(),b"old instructions")
        self.assertIn("已经", self.call(*upgrade, "--apply", raw=True))
        self.assertEqual(self.call(self.cli, "recall")["matched"],0)
        self.assertFalse(self.db.exists())

    def test_no_second_setup_beside_foreign_binding(self):
        path = self.project / ".codebuddy/hooks/kb-config-path.txt"
        path.parent.mkdir(parents=True)
        path.write_text(str(self.base / "another.json"),encoding="utf-8")
        self.call(*self.guide,"--mode","wiki","--apply",code=2)
        self.call(KIT / "start.py","--workspace",self.project,code=2)
        self.assertFalse(self.ws.exists())

    def test_scoped_codebuddy_reader_and_legacy_entry(self):
        self.call(*self.guide,"--mode","wiki","--sources","codebuddy","--apply")
        folder = self.base / "fixture"
        day = "2026-03-12"
        for name, root in (("good",self.project),("bad",self.base)):
            group = folder / "history" / name
            messages = group / "entry/messages"
            messages.mkdir(parents=True)
            (group / "index.json").write_bytes(json.dumps(dict(workspacePath=str(root),conversations=[dict(id="entry",name=name,lastMessageAt=day+"T10:00:00+08:00")])).encode())
            (messages / "m1.json").write_bytes(json.dumps(dict(role="user",message="IDE 的记录" + name,
                                                    createdAt=day+"T10:00:00+08:00")).encode())
            # 模拟未收录到索引的会话，落盘时间与消息日期一致。
            alternate = group / "unindexed/messages/m2.json"
            alternate.parent.mkdir(parents=True)
            stamp = day + "T10:15:00+08:00"
            alternate.write_bytes(json.dumps(dict(role="user", message="补录" + name, createdAt=stamp)).encode())
            os.utime(alternate, (datetime.fromisoformat(stamp).timestamp(),) * 2)
        rows = [dict(timestamp=day+"T10:00:00+08:00",role="user",content="CLI 的记录" + name,cwd=str(root))
                for name,root in (("good",self.project),("bad",self.base))]
        (folder / "session.jsonl").write_bytes(("\n".join(json.dumps(e) for e in rows)).encode())
        old = self.cfg()
        old["diary"].update(timezone="Asia/Shanghai", extraRoots=[str(folder)],extraJsonlRoots=[str(folder)])
        (self.ws / ".codebuddy/kb-config.json").write_bytes(json.dumps(old).encode())
        self.env.pop("KB_CONFIG",None)
        self.env["LOCALAPPDATA"] = str(self.base)
        info = self.call(self.ws / "_automation/collect_daily.py","--date",day,"--max-chars","100")
        raw = Path(info["file"]).read_text(encoding="utf-8")
        self.assertIn("CLI 的记录good",raw)
        self.assertIn("IDE 的记录good",raw)
        self.assertIn("补录good",raw)
        self.assertNotIn("记录bad",raw)
        self.assertNotIn("补录bad",raw)
        self.assertEqual(info["stats"]["conversations"],3)

    def test_authorized_conversation_collection(self):
        self.call(*self.guide, "--mode", "wiki", "--apply")
        self.assertEqual(self.call(self.cli,"collect","--apply")["result"],"disabled")
        self.assertFalse((self.ws / "_automation/inbox").exists())
        self.env["CODEX_HOME"] = str(self.base / "isolated-client")
        day = "2026-03-12"
        logs = self.base / "isolated-client/sessions/2026/03/12"
        logs.mkdir(parents=True)
        def message(text, role="user"):
            return dict(type="response_item", timestamp=day + "T12:00:00+08:00",
                        payload=dict(type="message", role=role, content=[dict(type="input_text", text=text)]))
        for n, root, prompt in (("a",self.project,"桥墩位置已确定"),("b",self.base,"不相关项目"),
                                ("c",None,"项目未知"),("d",self.project,"这是用户选择的项目维护任务")):
            meta = dict(type="session_meta",payload=dict(cwd=str(root) if root else None))
            lines = [meta,message(prompt),message("禁止采集系统", "system"),
                     message("<environment_context>内部注入</environment_context>"),message("密码" + "=dummy-value")]
            (logs / (n + ".jsonl")).write_bytes(("\n".join(json.dumps(e) for e in lines)).encode())
        self.call(self.cli,"guide","--sources","codex","--apply")
        plan = self.call(self.cli, "collect","--date",day)
        self.assertFalse(plan["scanned"])
        self.assertFalse((self.ws / "_automation/inbox").exists())
        info = self.call(self.cli,"collect","--date",day,"--apply")
        self.assertEqual(info["stats"]["codexConversations"],1)
        self.assertEqual(info["stats"]["userMessages"],1)
        raw = Path(info["file"]).read_text(encoding="utf-8")
        self.assertIn("桥墩位置已确定",raw)
        for other in ("不相关项目","项目未知","禁止采集系统","内部注入","dummy-value","这是用户选择的"):
            self.assertNotIn(other,raw)
        self.call(self.cli,"guide","--sources","none","--apply")
        self.assertEqual(self.call(self.cli,"collect","--date",day,"--apply")["result"],"disabled")
        self.assertEqual(Path(info["file"]).read_text(encoding="utf-8"),raw)
        self.assertFalse(self.db.exists())

    def test_verification_failure_never_enables_index(self):
        vault = self.base / "空库"
        vault.mkdir()
        self.call(*self.guide,"--mode","unsupported","--existing","--vault",vault,"--apply",code=2)
        self.assertFalse(self.db.parent.exists())
        self.assertFalse(list(vault.iterdir()))
        self.assertFalse(self.cli.exists())
        self.assertFalse(self.ws.exists())


if __name__ == "__main__":
    unittest.main()
