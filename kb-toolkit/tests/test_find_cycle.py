"""隔离的临时项目，模拟任务登记与执行日。禁止接触真实调度器和用户库。"""
import json
from datetime import date, datetime, timedelta
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

KIT = Path(__file__).resolve().parents[1]


class Trial(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="kb-eval-")
        self.addCleanup(td.cleanup)
        self.project = Path(td.name).resolve() / "展示 工程"
        self.project.mkdir()
        self.ws = self.project / ".kb"
        self.cli = self.ws / "kb.py"
        self.config = self.ws / ".codebuddy/kb-config.json"
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
                        HOME=td.name, USERPROFILE=td.name)
        self.env.pop("KB_CONFIG", None)
        self.today = date.today()
        self.db = self.ws / "_automation/state/kb-index/index.db"

    def call(self, *args, code=0):
        p = subprocess.run([sys.executable, "-B", str(args[0] if isinstance(args[0], Path) else self.cli),
                            *map(str, args[1:] if isinstance(args[0], Path) else args)],
                           cwd=self.project, encoding="utf-8", env=self.env, timeout=50, capture_output=True)
        self.assertEqual(p.returncode, code, (p.stdout + p.stderr)[:1600])
        if code == 2:
            return p.stdout + p.stderr
        return json.loads(p.stdout)

    def setup_mode(self, mode="wiki", *extra):
        self.call(KIT / "guide.py", "--workspace", self.project, "--mode", mode, *extra, "--apply")
        self.cfg = json.loads(self.config.read_bytes())
        self.vault = Path(self.cfg["vault"]["path"])
        self.folder = self.cfg["vault"]["dirs"]["projects"] + "/" + self.project.name + "/"
        self.source = "file:项目说明.md#L2"
        self.evidence = self.project / "项目说明.md"
        self.evidence.write_text("交接说明\n密码框仅支持本机离线输入。\n", encoding="utf-8")

    def save_note(self, summary="演示功能支持离线输入", title="本地录入"):
        action = ["remember", "--type", "约束", "--title", title, "--summary", summary, "--source", self.source]
        plan = self.call(*action)
        return self.call(*action, "--apply", plan["planHash"])["records"][0]["path"]

    def test_keyword_scope_evidence_and_negative_suite(self):
        self.setup_mode()
        rel = self.save_note()
        sample = self.call("find", "断网时怎么办", "--rewrite", "本地录入", "--must", "离线输入", "--current",
                           "--project", self.project.name, "--path", self.folder, "--json")
        row = sample["hits"][0]
        self.assertEqual(row["path"], rel)
        start, end = row["lines"]
        source = (self.vault / rel).read_text(encoding="utf-8-sig").splitlines()
        self.assertIn(row["text"], "\n".join(source[start-1:end]))
        bad = self.call("find", "本地录入", "--must", "AB_MISSING", "--json")
        self.assertFalse(bad["hits"])
        self.call("find", "本地录入", "--current", "--state", "已终结", code=2)
        self.call("find", "本地录入", "--include-excluded", code=2)
        self.call("find", "本地录入", "--json", "--max-bytes", "6", code=2)
        self.call("search", "本地录入", "--symbols", "ID", code=2)
        suite = [dict(id="a1", query="断网怎么办", rewrite="本地录入", current=True,
                      expect=[rel], contains="离线输入", forbid=["90-独立项目/"]),
                 dict(id="b1", query="本地录入", must=["AB_MISSING"], empty=True)]
        file = self.project / "用例.json"
        file.write_bytes(json.dumps(suite).encode())
        result = self.call("evaluate", "--file", file)
        self.assertEqual((result["passed"], result["evidenceHits"], result["negativePassed"]), (2, 1, 1))
        self.assertNotIn("本地录入", json.dumps(result, ensure_ascii=False))
        suite[0]["contains"] = "从未存在的结论"
        suite[0]["forbid"].append(self.folder)
        file.write_bytes(json.dumps(suite).encode())
        wrong = self.call("evaluate", "--file", file, code=1)
        self.assertEqual((wrong["topK"], wrong["evidenceHits"], wrong["forbiddenHits"]), (1, 0, 1))
        file.write_bytes(json.dumps([suite[0], suite[0]]).encode())
        self.call("evaluate", "--file", file, code=2)
        self.assertFalse(self.db.exists())

    def test_exact_symbol_heading_active_and_file_boundaries(self):
        self.setup_mode("index")
        for name, state in (("凭证", "生效"), ("凭证.md.复制", "生效"), ("旧凭证", "已被取代")):
            path = self.vault / self.folder / (name + ".md")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"---\nstate: {state}\n---\n# 凭证\n## 处理\nAB_1234 和 AB_123\n"
                            "## 备注\n请留存\n## 归档\nab_123\n", encoding="utf-8")
        opts = ["find", "凭证", "--current", "--json", "--must", "AB_123"]
        r = self.call(*opts, "--heading", "凭证 > 处理", "--path", self.folder+"凭证.md")
        self.assertEqual(len(r["hits"]), 1)
        self.assertEqual(r["hits"][0]["path"], self.folder+"凭证.md")
        self.assertNotIn("请留存", r["hits"][0]["text"])
        self.assertFalse(self.call(*opts, "--heading", "凭证 > 归档")["hits"])
        self.assertFalse(self.call("find", "凭证", "--must", "AB_12", "--json")["hits"])
        all_active = self.call(*opts)
        self.assertEqual(len(all_active["hits"]), 2)
        self.assertTrue(self.db.exists())

    def test_adopted_verified_drift_and_project_scope(self):
        self.setup_mode()
        data = self.call("capture", "--summary", "演示功能支持离线输入", "--source", self.source, "--apply")
        rel = self.save_note()
        wrong = self.save_note("只有管理员可以导出", "导出规则")
        decide = ["decide", "--id", data["id"], "--reason", "已核对交接材料", "--verified", "--apply"]
        self.call(*decide, "--result", "rejected", code=2)
        self.call(*decide, "--result", "adopted", "--note", wrong, code=2)
        original = self.evidence.read_bytes()
        self.evidence.write_text("交接说明\n已改用在线表单\n", encoding="utf-8")
        self.call(*decide, "--result", "adopted", "--note", rel, code=2)
        self.assertEqual(self.call("backlog")["count"], 1)
        self.evidence.write_bytes(original)
        event = self.call(*decide, "--result", "adopted", "--note", rel)
        self.assertTrue(event["decision"]["verified"])
        h = self.call("cycle", "status", "--deep")
        self.assertEqual(h["candidates"]["verifiedAdoptions"], 1)
        self.assertEqual(h["candidates"]["recheck"], [])
        self.assertEqual(h["schedule"]["expected"], 0)
        self.assertEqual(h["schedule"]["missing"], [])
        self.evidence.write_text("交接说明\n已改用在线表单\n", encoding="utf-8")
        v = self.call("cycle", "status", "--deep")["candidates"]
        self.assertEqual(v["recheck"], [data["id"]])
        self.assertGreater(v["sourceAlerts"], 0)
        self.assertFalse(self.db.exists())

    def fake_plan(self):
        self.setup_mode("wiki", "--engine", "codex", "--tasks", "daily,audit,full")
        since = self.today - timedelta(days=12)
        # 仅修改临时项目的测试夹具，不在任何客户端创建任务。
        for item in self.cfg["automations"]["tasks"]:
            item.update(status="bound", enabled=True, automationId="sim-"+item["id"],
                        verifiedAt=datetime.combine(since, datetime.min.time()).astimezone().isoformat())
        self.config.write_bytes(json.dumps(self.cfg).encode())
        self.reports = self.ws / "_automation/state/schedule-reports"
        self.reports.mkdir(exist_ok=True, parents=True)

    def test_cycle_missing_partial_receipt_drift_and_sunday(self):
        self.fake_plan()
        sunday = self.today - timedelta(days=self.today.weekday()+1)
        file = self.reports / f"{sunday}-031500-full.md"
        cmd = ["cycle", "close", "--task", "full", "--report", file.name, "--result", "done"]
        self.call(*cmd, "--apply", code=2)
        file.write_text("已完成", encoding="utf-8")
        self.call(*cmd, "--apply", code=2)
        file.write_text(f"# {self.project.name} · full · {sunday}\n## 依据\n候选登记册\n"
                        "## 结果\n有待确认事项\n## 待办\n复核周六未处理项\n", encoding="utf-8")
        self.assertEqual(self.call(*cmd)["action"], "preview")
        before = self.call("cycle", "status")["schedule"]
        self.assertEqual(before["expected"], 14)
        self.assertEqual(len(before["missing"]), 14)
        self.assertNotIn({"task": "audit", "day": str(sunday)}, before["missing"])
        self.assertEqual(self.call(*cmd, "--apply")["action"], "recorded")
        self.assertEqual(self.call(*cmd, "--apply")["action"], "unchanged")
        self.call(*cmd[:-1], "partial", "--apply", code=2)
        after = self.call("cycle", "status")["schedule"]
        self.assertEqual(after["done"], 1)
        self.assertEqual(len(after["missing"]), 13)
        file.write_text(file.read_text(encoding="utf-8") + "已修改\n", encoding="utf-8")
        changed = self.call("cycle", "status")["schedule"]
        self.assertTrue(changed["invalid"])
        self.assertEqual(changed["done"], 0)
        second = self.reports / f"{sunday}-041500-full.md"
        second.write_bytes(file.read_bytes())
        self.call("cycle","close","--task","full","--report",second.name,"--result","partial","--apply")
        self.assertEqual(len(self.call("cycle","status")["schedule"]["partial"]), 1)
        self.call("cycle","close","--task","full","--report","../"+second.name,"--result","done","--apply",code=2)

    def test_unassigned_and_weekend_survive_review(self):
        self.fake_plan()
        saturday = self.today - timedelta(days=self.today.weekday()+2)
        inbox = self.ws / "_automation/pending"
        inbox.mkdir(exist_ok=True, parents=True)
        docs = [dict(summary="确认接口", source="记录甲", project=self.project.name),
                dict(summary="未分配线索", source="记录乙"), dict(summary="另一个项目", source="记录丙", project="其他")]
        (inbox / f"kb-changes-{saturday}.json").write_bytes(json.dumps(dict(items=docs)).encode())
        row = self.call("backlog")["pending"][0]
        self.call("decide","--id",row["id"],"--result","deferred","--reason","待查来源","--apply")
        c = self.call("cycle","status")["candidates"]
        self.assertEqual((c["open"], c["deferred"], c["unassigned"], c["oldest"]), (1, 1, 1, str(saturday)))
        self.assertIn("cycle status", self.call("schedule","show","--task","full")["prompt"])
        self.assertFalse(self.db.exists())
