"""可选任务测试。仅写临时项目，系统注册、登录和模型调用全部模拟。"""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from unittest.mock import patch

PACKAGE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACKAGE / "components/tools"))
import kb_config
import kb_schedule as sch


class ScheduleCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="kb-schedule-")
        self.addCleanup(tmp.cleanup)
        self.root = (Path(tmp.name) / "测试 项目").resolve()
        self.ws = self.root / ".kb"
        self.config = self.ws / ".codebuddy/kb-config.json"
        self.vault = self.ws / "知识库"
        self.vault.mkdir(parents=True)
        cfg = json.loads((PACKAGE / "components/codebuddy/kb-config.template.json").read_text(encoding="utf-8-sig"))
        cfg["memory"] = {"root": str(self.root), "project": "示例", "portable": True}
        cfg["vault"].update(name="示例", path=str(self.vault), attachOnly=True)
        cfg["retrieval"]["mode"] = "wiki"
        cfg["initialized"] = True
        cfg["automations"] = {"engine": "none", "tasks": [], "timezone": "Asia/Shanghai"}
        kb_config.save(self.config, cfg)
        for obj, name, value in ((sch, "workspace_root", self.ws), (sch, "config_path", self.config),
                                 (kb_config, "workspace_root", self.ws)):
            mock = patch.object(obj, name, return_value=value)
            mock.start()
            self.addCleanup(mock.stop)
        kb_config.mark_reconciled(cfg)
        self.os_api = self.replace(sch, "windows", side_effect=AssertionError("不得操作真实计划任务"))
        self.process = self.replace(sch.subprocess, "run", side_effect=AssertionError("不得执行真实 CLI"))

    def replace(self, module, name, **kw):
        change = patch.object(module, name, **kw)
        result = change.start()
        self.addCleanup(change.stop)
        return result

    def cli(self, *args, code=0):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["schedule", *args]), redirect_stdout(out), redirect_stderr(err):
            rc = sch.main()
        self.assertEqual(rc, code, out.getvalue() + err.getvalue())
        return json.loads(out.getvalue() or err.getvalue())

    def cfg(self):
        return json.loads(self.config.read_bytes())

    def test_off_default_and_schedule_preview(self):
        before = self.config.read_bytes()
        self.cli("plan", "--engine", "none")
        self.cli("plan", "--engine", "none", "--tasks", "audit", code=2)
        self.cli("plan", "--engine", "windows", "--tasks", "sync,sync", code=2)
        self.cli("plan", "--engine", "codex", "--tasks", "audit", "--time", "audit=24:61", code=2)
        self.cli("plan", "--engine", "codex", "--tasks", "audit", "--time", "daily=09:00", code=2)
        self.cli("plan", "--engine", "codex", "--tasks", "audit", "--runner", "codex", code=2)
        self.assertEqual(before, self.config.read_bytes())
        self.cli("plan", "--engine", "none", "--apply")
        self.assertFalse(self.cfg()["automations"]["tasks"])
        self.assertIsNone(kb_config.pending_summary(self.cfg()))

    def test_client_proposal_binding_and_switch(self):
        argv = ["plan", "--engine", "codex", "--tasks", "daily,audit", "--time", "daily=23:40", "--apply"]
        result = self.cli(*argv)
        daily, audit = result["selected"]
        self.assertEqual(daily["time"], "23:40")
        self.assertEqual(daily["schedule"], "RRULE:FREQ=DAILY;BYHOUR=23;BYMINUTE=40")
        self.assertIn("capture --project", daily["prompt"])
        self.assertIn("backlog --project", audit["prompt"])
        self.assertIn("周末", audit["prompt"])
        self.assertIn("不得自动扫描全局", daily["prompt"])
        self.assertIn(str(self.ws / "kb.py"), audit["prompt"])
        self.assertFalse(daily["enabled"])
        bind = ["bind", "--task", "daily", "--id", "host-42"]
        self.assertFalse(self.cli(*bind)["task"]["enabled"])
        self.cli(*bind, "--apply", code=2)
        self.assertFalse(self.cfg()["automations"]["tasks"][0]["enabled"])
        self.cli(*bind, "--verified", "--apply")
        self.assertTrue(self.cli(*argv)["selected"][0]["enabled"])
        self.cli("bind", "--task", "audit", "--id", "host-42", "--verified", "--apply", code=2)
        self.cli("plan", "--engine", "none", "--apply", code=2)
        self.cli("disable", "--task", "daily", "--apply", code=2)
        self.cli("disable", "--task", "daily", "--confirmed-id", "host-42", "--apply")
        self.cli("plan", "--engine", "none", "--apply")
        self.assertFalse(self.cli("status")["tasks"])


    def test_channel_switch_blocks_execution_but_permits_disabling(self):
        self.replace(sch, "machine_cli", return_value="codex.exe")
        self.cli("plan", "--engine", "windows", "--tasks", "daily", "--apply")
        cfg = self.cfg()
        cfg["retrieval"].update(mode="index", index={"db":str(self.ws / "_automation/state/index.db")})
        kb_config.save(self.config, cfg)
        self.assertTrue(self.cli("status")["tasks"][0]["channelChanged"])
        self.cli("register", "--task", "daily", "--apply", code=2)
        self.cli("run", "--task", "daily", "--apply", code=2)
        self.process.assert_not_called()
        self.os_api.assert_not_called()
        self.os_api.side_effect = [[]]
        self.assertEqual(self.cli("disable", "--task", "daily", "--apply")["task"]["status"], "disabled")

    def test_missing_cli_gives_preview_without_start(self):
        self.replace(sch, "machine_cli", return_value=None)
        argv = ["plan", "--engine", "windows", "--tasks", "sync", "--runner", "codebuddy", "--apply"]
        self.assertFalse(self.cli(*argv)["selected"][0]["runnerReady"])
        preview = self.cli("run", "--task", "sync", "--dry-run")["request"]
        self.assertFalse(preview["runnerReady"])
        self.assertEqual(Path(preview["receipt"]).name, "schedule-sync.json")
        self.assertFalse(Path(preview["receipt"]).exists())
        self.assertFalse(Path(preview["reportDirectory"]).exists())
        self.cli("register", "--task", "sync", "--apply", code=2)
        self.cli("run", "--task", "sync", "--apply", code=2)
        self.process.assert_not_called()
        self.os_api.assert_not_called()

    def test_combined_audit_keeps_sunday_for_full_check(self):
        for provider in ("codex", "windows"):
            result = self.cli("plan","--engine",provider,"--tasks","daily,audit,full")
            self.assertEqual(result["plannedRunsPerWeek"],14)
            _, audit, full = result["selected"]
            self.assertEqual(audit["frequency"], "周一至周六")
            self.assertIn("BYDAY=MO,TU,WE,TH,FR,SA;",audit["schedule"])
            self.assertIn("BYDAY=SU;",full["schedule"])
            self.assertIn("backlog",full["prompt"])
            single = self.cli("plan","--engine",provider,"--tasks","audit")
            self.assertEqual(single["plannedRunsPerWeek"],7)
            self.assertIn("FREQ=DAILY;",single["selected"][0]["schedule"])

    def test_worklog_standalone_authorized_draft(self):
        result = self.cli("plan", "--engine", "codex", "--tasks", "worklog")
        (job,) = result["selected"]
        self.assertEqual(job["time"], "23:30")
        self.assertEqual(job["frequency"], "每天")
        text = job["prompt"]
        for part in ("## 工作明细", "不生成空工时", "禁止登录外部系统", "不要重跑会话采集", "不猜测", "不得改写日记"):
            self.assertIn(part, text)
        self.assertNotIn("capture --project", text)
        daily = self.cli("plan", "--engine", "codex", "--tasks", "daily")["selected"][0]
        self.assertIn("## 工作明细", daily["prompt"])
        self.assertIn("不计算工时", daily["prompt"])
        self.assertFalse(self.cfg()["automations"]["tasks"])
        self.process.assert_not_called()
        self.os_api.assert_not_called()

    @unittest.skipUnless(os.name == "nt", "Windows 调度器模拟")
    def test_unrecorded_legacy_schedule_is_still_reported(self):
        old = dict(name="KB-工时草稿(23-30)", kind="worklog", enabled=True, owned=False)
        self.os_api.side_effect = [[old]]
        actual = self.cli("status", "--live")
        self.assertEqual(actual["tasks"], [])
        self.assertEqual(actual["windowsTasks"], [old])
        self.os_api.assert_called_once_with(self.ws, self.root)
        self.assertFalse(self.cfg()["automations"]["tasks"])

    def test_windows_register_conflicts_retry_and_disable(self):
        self.replace(sch, "machine_cli", return_value="codex.exe")
        self.cli("plan", "--engine", "windows", "--tasks", "daily", "--runner", "codex", "--apply")
        item = self.cli("status")["tasks"][0]
        argv = ["register", "--task", "daily"]
        self.assertEqual(self.cli(*argv)["action"], "preview")
        self.os_api.assert_not_called()
        old = dict(name="old", kind="daily", enabled=True, owned=False)
        own = dict(name=item["name"], kind="daily", enabled=True, owned=True, state="Ready")
        self.os_api.side_effect = [[old], [], [own], [own], [{**own, "enabled": False}]]
        self.cli(*argv, "--apply", code=2)
        self.assertFalse(self.cli("status")["tasks"][0]["enabled"])
        self.assertTrue(self.cli(*argv, "--apply")["task"]["enabled"])
        self.assertEqual(self.cli(*argv, "--apply")["action"], "already-registered")
        self.assertFalse(self.cli("disable", "--task", "daily", "--apply")["task"]["enabled"])
        self.assertEqual(self.os_api.call_count, 5)
        self.process.assert_not_called()

    def test_old_config_and_colocated_profile_protected(self):
        cfg = self.cfg()
        cfg["automations"].update(engine="cli", tasks=[dict(id="original", enabled=True, schedule="daily")])
        kb_config.save(self.config, cfg)
        old = self.config.read_bytes()
        self.cli("plan", "--engine", "none", "--apply", code=2)
        self.assertEqual(self.cli("status")["unmanaged"][0]["id"], "original")
        self.assertEqual(old, self.config.read_bytes())
        with patch.object(sch, "config_path", return_value=self.root / "other.json"):
            self.cli("plan", "--engine", "none", "--apply", code=2)

    @unittest.skipUnless(os.name == "nt", "Windows 调度器模拟")
    def test_windows_live_reporting_and_cli_result(self):
        self.replace(sch, "machine_cli", return_value="codebuddy.cmd")
        self.cli("plan", "--engine", "windows", "--tasks", "full", "--runner", "codebuddy", "--apply")
        item = self.cli("status")["tasks"][0]
        own = dict(name=item["name"], kind="full", enabled=True, owned=True, state="Ready")
        self.os_api.side_effect = [[], [own], [], [{"name": "已有日记", "owned": False}]]
        self.cli("register", "--task", "full", "--apply")
        self.assertTrue(self.cli("status", "--live")["tasks"][0]["mismatch"])
        self.assertFalse(self.cli("status", "--live")["windowsTasks"][0]["owned"])
        self.process.side_effect = [subprocess.CompletedProcess([], 0, stdout="ok", stderr=""),
                                    subprocess.CompletedProcess([], 8, stdout="", stderr="error")]
        self.assertEqual(self.cli("run", "--task", "full", "--apply", code=5)["status"], "cli-unverified")
        self.assertEqual(self.cli("run", "--task", "full", "--apply", code=4)["status"], "cli-failed")
        self.assertNotIn("bypassPermissions", self.process.call_args.args[0])
        self.assertEqual(self.cli("status")["tasks"][0]["lastRun"]["cliExit"], 8)


if __name__ == "__main__":
    unittest.main()
