"""只在临时工作区检查队列及处置。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

PKG = Path(__file__).resolve().parents[1]
PROJECT = "甲  组"
OTHER = "甲  组二"
NOTE = f"10-项目/{PROJECT}/方案.md"


class QueueTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="kb-queue-")
        self.addCleanup(temp.cleanup)
        self.ws = Path(temp.name).resolve() / "临时 工作区"
        self.home = self.ws.parent / "测试账户"
        self.home.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                        PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
        self.env.pop("KB_CONFIG", None)
        self.vault = self.ws / "库"
        self.vault.mkdir(parents=True)
        self.pending = self.ws / "_automation/pending"
        self.receipts = self.ws / "_automation/state/kb-queue"
        self.config = self.ws / ".codebuddy/kb-config.json"
        self.config.parent.mkdir()
        self.cfg = {"initialized": True, "vault": {"path": str(self.vault), "dirs": {"projects": "10-项目"}},
                    "retrieval": {"mode": "wiki"}, "memory": {"project": PROJECT}}
        self.update()
        self.tools = self.ws / "_automation/tools"
        self.tools.mkdir(parents=True)
        for name in ("kb_queue", "kb", "kb_config", "kb_memory", "kb_write", "kb_search"):
            shutil.copyfile(PKG / f"components/tools/{name}.py", self.tools / f"{name}.py")

    def update(self):
        self.config.write_bytes(json.dumps(self.cfg).encode())

    def invoke(self, *args, code=0):
        p = subprocess.run([sys.executable, "-B", str(self.tools / "kb.py"), *args],
                           cwd=self.ws, env=self.env, capture_output=True, timeout=30,
                           encoding="utf-8", errors="replace")
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return json.loads(p.stderr if code else p.stdout)

    def capture(self, *extra):
        return self.invoke("capture", "--summary", "上线前先备份", "--source", "会议纪要第 3 条",
                           "--type", "设计", "--project", PROJECT, *extra)

    def legacy(self, day, items):
        self.pending.mkdir(parents=True, exist_ok=True)
        filename = self.pending / f"kb-changes-{day}.json"
        filename.write_bytes(json.dumps({"date": day, "items": items}).encode())
        return filename

    def create_note(self):
        target = self.vault / NOTE
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("上线前先备份", encoding="utf-8")

    def test_preview_deduplicate_defer_adopt(self):
        preview = self.capture()
        self.assertEqual(preview["result"], "preview")
        self.assertFalse(self.pending.exists())
        key = self.capture("--apply")["id"]
        self.assertEqual(preview["id"], key)
        self.assertEqual(self.capture("--apply")["result"], "unchanged")
        self.assertEqual(len(list(self.pending.glob("*.json"))), 1)
        self.assertEqual(self.invoke("backlog", "--project", OTHER)["count"], 0)
        action = ("decide", "--project", PROJECT, "--id", key)
        defer = (*action, "--result", "deferred", "--reason", "等待上线确认")
        self.assertEqual(self.invoke(*defer)["result"], "preview")
        self.assertFalse(self.receipts.exists())
        self.invoke(*defer, "--apply")
        self.assertEqual(self.invoke(*defer, "--apply")["result"], "unchanged")
        backlog = self.invoke("backlog")
        self.assertEqual(backlog["pending"][0]["status"], "deferred")
        self.assertEqual(backlog["pending"][0]["reason"], "等待上线确认")
        adopt = (*action, "--result", "adopted", "--reason", "核对完毕", "--apply")
        self.invoke(*adopt, code=2)
        for note in (NOTE, "../库外.md", f"10-项目/{OTHER}/方案.md", "_待确认/方案.md", ".drafts/方案.md"):
            self.invoke(*adopt, "--note", note, code=2)
        self.assertEqual(self.invoke("backlog")["count"], 1)
        self.create_note()
        self.invoke(*adopt, "--note", NOTE)
        self.assertEqual(self.invoke(*adopt, "--note", NOTE)["result"], "unchanged")
        self.invoke(*defer, "--apply", code=2)
        self.assertEqual(self.invoke("backlog")["count"], 0)
        self.assertEqual(len(json.loads((self.receipts / f"{key}.json").read_bytes())["history"]), 2)

    def test_all_dates_covered_legacy_project_scope(self):
        row = dict(type="设计", target=NOTE, summary="周末发布", evidence="讨论记录 1")
        first = self.legacy("2026-12-19", [row, dict(row, summary="已同步", covered=NOTE)])
        before = first.read_bytes()
        self.legacy("2026-12-20", [row, dict(row, summary="已同步 2", covered=True),
                                   dict(row, summary="另一个项目的内容", target=f"10-项目/{OTHER}/方案.md")])
        self.legacy("2026-12-26", [dict(row, summary="夜间回滚")])
        result = self.invoke("backlog")
        self.assertTrue(result["complete"])
        self.assertEqual([r["date"] for r in result["pending"]], ["2026-12-19", "2026-12-26"])
        self.assertNotIn("另一个项目", str(result))
        key = result["pending"][0]["id"]
        reject = ("decide", "--id", key, "--result", "rejected", "--reason", "会议已取消", "--apply")
        self.invoke(*reject, "--project", OTHER, code=2)
        self.invoke(*reject)
        self.assertEqual(self.invoke("backlog")["count"], 1)
        self.assertEqual(first.read_bytes(), before)
        self.cfg.pop("memory")
        self.update()
        overview = self.invoke("backlog")
        self.assertEqual(overview["projects"], {PROJECT: 1, OTHER: 1})
        self.assertEqual(overview["pending"], [])

    def test_unassigned_must_assign_then_decide(self):
        self.legacy("2026-12-19", [dict(type="经验", target="20-经验/方法.md",
                                        summary="问题排查", evidence="会议纪要 2")])
        result = self.invoke("backlog")
        self.assertEqual(result["count"], 0)
        self.assertNotIn("问题排查", str(result))
        key = result["unassigned"][0]["id"]
        decision = ("decide", "--id", key, "--result", "rejected", "--reason", "已取消", "--apply")
        self.invoke(*decision, code=2)
        self.invoke("assign", "--id", key, "--project", PROJECT)
        self.assertFalse(self.receipts.exists())
        self.invoke("assign", "--id", key, "--project", PROJECT, "--apply")
        self.invoke("assign", "--id", key, "--project", OTHER, "--apply", code=2)
        self.assertEqual(self.invoke("backlog")["pending"][0]["summary"], "问题排查")
        self.invoke(*decision)
        self.assertEqual(self.invoke("backlog")["count"], 0)

    def test_secrets_and_invalid_files_remain_visible_as_warnings(self):
        secret = "api_key" + "=" + "example" * 2
        err = self.invoke("capture", "--summary", secret, "--source", "会议纪要", "--apply", code=2)
        self.assertNotIn(secret, str(err))
        self.assertFalse(self.pending.exists())
        self.invoke("assign", "--id", "../坏路径", "--apply", code=2)
        self.assertFalse(self.receipts.exists())
        self.legacy("2026-12-21", [dict(summary="结果", evidence=secret)])
        self.legacy("2026-12-22", []).write_bytes(b"bad")
        result = self.invoke("backlog")
        self.assertFalse(result["complete"])
        self.assertEqual(len(result["warnings"]), 2)
        self.assertNotIn(secret, str(result))

    def test_refuse_linked_queue(self):
        target = self.ws / "不应写入"
        target.mkdir()
        if os.name == "nt":
            command = "$ErrorActionPreference='Stop'; New-Item -ItemType Junction -Path $env:TEST_LINK -Target $env:TEST_DEST"
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                           env=dict(self.env, TEST_LINK=str(self.pending), TEST_DEST=str(target)),
                           capture_output=True, check=True, timeout=30)
        else:
            self.pending.symlink_to(target, target_is_directory=True)
        self.invoke("capture", "--source", "会议纪要", "--summary", "内容", "--apply", code=2)
        self.assertFalse(list(target.iterdir()))


if __name__ == "__main__":
    unittest.main()
