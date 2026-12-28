"""只在临时工作区测试会话入口，不调用用户客户端、真实库和真实钩子。"""
import codecs
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

PKG = Path(__file__).resolve().parents[1]


class SessionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="kb-session-")
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve() / "样例 空间"
        self.work = self.project / ".kb"
        self.tools = self.work / "_automation/tools"
        self.home = self.project.parent / "专用用户"
        self.home.mkdir()
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home), PYTHONUTF8="1",
                        PYTHONDONTWRITEBYTECODE="1")
        self.env.pop("KB_CONFIG", None)
        self.vault = self.work / "资料"
        self.route = self.vault / "00-索引/工作空间上下文.md"
        self.route.parent.mkdir(parents=True)
        self.route.write_text("# 路由\n查阅项目手册\n", encoding="utf-8")
        self.tools.mkdir(parents=True)
        for name in ("kb_session", "kb", "kb_config", "kb_search", "kb_write", "kb_memory"):
            shutil.copyfile(PKG / f"components/tools/{name}.py", self.tools / f"{name}.py")
        self.agents = self.project / "AGENTS.md"
        self.settings = self.project / ".codebuddy/settings.json"
        self.config = self.work / ".codebuddy/kb-config.json"
        self.state = self.work / "_automation/state/kb-session.json"
        self.config.parent.mkdir()
        self.cfg = json.loads((PKG / "components/codebuddy/kb-config.template.json").read_bytes())
        self.cfg["vault"].update(path=str(self.vault), name="资料")
        self.cfg["retrieval"]["mode"] = "wiki"
        self.cfg.update(initialized=True, memory={"root": str(self.project), "project": "展览", "portable": True})
        self.config.write_bytes(json.dumps(self.cfg).encode())
        (self.work / "kb.py").touch()

    def invoke(self, *args, code=0, tool="kb_session"):
        r = subprocess.run([sys.executable, "-B", str(self.tools / f"{tool}.py"), *args],
                           env=self.env, cwd=self.project, capture_output=True, timeout=30,
                           encoding="utf-8", errors="replace")
        self.assertEqual(r.returncode, code, r.stdout+r.stderr)
        return json.loads(r.stdout)

    def configure(self, mode, *args, code=0):
        return self.invoke("configure", "--mode", mode, *args, code=code)

    def test_preview_no_writes_roundtrip_idempotence(self):
        result = self.configure("both")
        self.assertEqual(result["result"], "preview")
        self.assertFalse(any(x.exists() for x in (self.agents, self.settings, self.state)))
        self.assertEqual(self.invoke("status")["mode"], "none")
        self.configure("both", "--apply")
        first = self.invoke("status")
        self.assertEqual(first["mode"], "both")
        self.assertEqual(self.configure("both", "--apply")["changes"], [])
        self.assertEqual(len(json.loads(self.settings.read_bytes())["hooks"]["SessionStart"]), 1)
        self.configure("none", "--apply")
        self.assertFalse(self.agents.exists() or self.settings.exists())
        self.assertEqual(self.invoke("status")["mode"], "none")

    def test_project_rules_and_other_settings_preserved(self):
        raw = codecs.BOM_UTF8 + "第一行\r\n# 本项目原有规则".encode()
        self.agents.write_bytes(raw)
        unrelated = {"type": "command", "command": "echo existing"}
        settings = {"appearance": "light", "hooks": {"SessionStart": [{"matcher": "open", "hooks": [unrelated]}]}}
        self.settings.parent.mkdir()
        self.settings.write_bytes(json.dumps(settings).encode())
        self.configure("both", "--apply")
        self.assertTrue(self.agents.read_bytes().startswith(raw))
        self.assertEqual(self.configure("instructions", "--apply")["mode"], "instructions")
        self.assertEqual(json.loads(self.settings.read_bytes()), settings)
        self.configure("none", "--apply")
        self.assertEqual(self.agents.read_bytes(), raw)

    def test_legacy_hook_and_unmanaged_instructions_never_removed(self):
        self.settings.parent.mkdir()
        old = {"type": "command", "command": "python .codebuddy/hooks/load-kb.py", "timeout": 41}
        raw = json.dumps({"hooks": {"SessionStart": [{"hooks": [old]}]}}).encode()
        self.settings.write_bytes(raw)
        self.agents.write_text("旧入口 .kb/接力.md", encoding="utf-8")
        state = self.configure("both", "--apply")
        self.assertEqual(state["existing"], ["instructions", "codebuddy"])
        self.assertFalse(state["managed"])
        self.assertEqual(self.configure("none", "--apply")["mode"], "both")
        self.assertEqual(self.settings.read_bytes(), raw)
        self.assertEqual(self.agents.read_text(encoding="utf-8"), "旧入口 .kb/接力.md")

    def test_bad_settings_or_edited_block_prevent_partial_change(self):
        self.settings.parent.mkdir()
        self.settings.write_text('{"hooks": [], "hooks": {}}', encoding="utf-8")
        self.configure("both", "--apply", code=2)
        self.assertFalse(self.agents.exists() or self.state.exists())
        self.settings.write_text("{}", encoding="utf-8")
        self.configure("instructions", "--apply")
        edited = self.agents.read_bytes().replace(b"recall", b"my-override")
        self.agents.write_bytes(edited)
        self.configure("none", "--apply", code=2)
        self.assertEqual(self.agents.read_bytes(), edited)

    def test_context_scoped_and_no_draft_leak(self):
        def save(title, status):
            args = ("remember", "--type", "进展", "--title", title, "--status", status, "--summary", title,
                    "--source", "会议纪要第 2 项")
            p = self.invoke(*args, tool="kb_memory")
            self.invoke(*args, "--apply", p["planHash"], tool="kb_memory")
        save("已确认展期", "生效")
        save("未公开早鸟价", "待确认")
        context = self.invoke("context")["hookSpecificOutput"]
        self.assertEqual(context["hookEventName"], "SessionStart")
        text = context["additionalContext"]
        self.assertIn("查阅项目手册", text)
        self.assertIn("已确认展期", text)
        self.assertIn("待确认 1 条", text)
        self.assertNotIn("未公开早鸟价", text)
        self.assertNotIn("已确认展期", self.invoke("context", "--project", "备选项目")["hookSpecificOutput"]["additionalContext"])

    def test_full_workspace_registers_at_project_root(self):
        self.cfg.pop("memory")
        self.config.write_bytes(json.dumps(self.cfg).encode())
        result = self.configure("codebuddy", "--project", "工程", "--apply")
        self.assertEqual(Path(result["root"]), self.work)
        entry = json.loads((self.work / ".codebuddy/settings.json").read_bytes())
        command = entry["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        self.assertIn(str(self.work / "_automation/tools/kb.py"), command)
        self.assertTrue(command.endswith(" session context"))
        self.assertEqual(self.invoke("status")["project"], "工程")
        self.assertFalse(self.settings.exists())


if __name__ == "__main__":
    unittest.main()
