"""旧 MCP 配置迁移：预览、备份写入、幂等与残留清单。只在隔离目录执行。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

KIT = Path(__file__).resolve().parents[1]
CLI = KIT / "components" / "tools" / "migrate_local.py"


class MigrateTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="kb-migrate-")
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve() / "项目 甲"
        self.root.mkdir()
        self.vault = self.root / "知识库"
        for d in ("00-索引", "01-工作台", "09-业务知识", "10-项目", "20-经验", "90-独立项目", "99-资产"):
            (self.vault / d).mkdir(parents=True)
        (self.vault / "00-索引" / "工作空间上下文.md").write_text(
            "---\ntype: index\ntitle: 路由\nstate: 生效\ncreated: 2026-01-01\nupdated: 2026-01-01\n---\n\n# 路由\n",
            encoding="utf-8")
        self.config = self.root / ".codebuddy" / "kb-config.json"
        self.config.parent.mkdir()
        self.cfg = {
            "schemaVersion": "2.0.0",
            "component": {"name": "kb-toolkit", "version": "1.5.0"},
            "initialized": True,
            "initializedAt": "2026-12-28T10:00:00+08:00",
            "vault": {"path": str(self.vault), "name": "知识库", "layout": "default-7",
                      "dirs": {"index": "00-索引", "workbench": "01-工作台", "domain": "09-业务知识",
                               "projects": "10-项目", "experience": "20-经验",
                               "sandbox": "90-独立项目", "assets": "99-资产"}},
            "codeSpaces": {"enabled": False, "structure": "none", "workspaceRoot": str(self.root), "repos": []},
            "retrieval": {"mode": "mcp", "mcp": {"url": "http://127.0.0.1:27123/mcp", "tokenConfigured": False}},
            "automations": {"engine": "none", "timezone": "Asia/Shanghai", "tasks": []},
            "diary": {"enabled": False, "sources": [], "crossSession": False, "scope": "workspace",
                      "timeWindow": "day", "timezone": "Asia/Shanghai"},
            "bootstrap": {"done": False, "mode": "standard", "generatedAt": None, "domains": []},
        }
        self.write_cfg()
        rules = self.root / ".codebuddy" / "rules" / "project-context.md"
        rules.parent.mkdir(parents=True)
        rules.write_text("写入：优先 Obsidian MCP —— vault_patch / vault_read；端点 127.0.0.1:27123\n",
                         encoding="utf-8")
        (self.root / ".mcp.json").write_text('{"mcpServers":{"obsidian":{"url":"http://127.0.0.1:27123/mcp"}}}\n',
                                             encoding="utf-8")
        tool = self.root / "_automation" / "tools" / "kb_obsidian_setup.py"
        tool.parent.mkdir(parents=True)
        tool.write_text("# legacy\n", encoding="utf-8")

    def write_cfg(self):
        self.config.write_text(json.dumps(self.cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def call(self, *args, code=0):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
        env.pop("KB_CONFIG", None)
        p = subprocess.run([sys.executable, "-B", str(CLI), "--config", str(self.config), *args],
                           encoding="utf-8", capture_output=True, env=env, timeout=50)
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        return p.stdout if code != 2 else p.stdout + p.stderr

    def test_preview_reports_plan_and_residuals_without_writing(self):
        before = self.config.read_bytes()
        data = json.loads(self.call("--json", code=1))
        self.assertEqual(data["status"], "pending")
        self.assertEqual(data["current"], "mcp")
        self.assertEqual(data["target"], "index")
        self.assertTrue(any("retrieval.mcp" in c for c in data["changes"]))
        self.assertEqual(data["legacyTools"], ["_automation/tools/kb_obsidian_setup.py"])
        self.assertEqual(data["mcpConfigs"], [".mcp.json"])
        rows = {row["file"]: row for row in data["residuals"]}
        self.assertIn(".codebuddy/rules/project-context.md", rows)
        self.assertEqual(rows[".codebuddy/rules/project-context.md"]["count"], 1)
        self.assertEqual(rows[".codebuddy/rules/project-context.md"]["lines"], [1])
        self.assertNotIn("vault_patch", json.dumps(data, ensure_ascii=False))
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse(list(self.config.parent.glob("kb-config.json.bak-migrate-*")))

    def test_apply_writes_local_channel_with_backup_and_is_idempotent(self):
        rules = self.root / ".codebuddy" / "rules" / "project-context.md"
        rules_before = rules.read_bytes()
        data = json.loads(self.call("--mode", "wiki", "--apply", "--json"))
        self.assertEqual(data["status"], "migrated")
        cfg = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(cfg["retrieval"]["mode"], "wiki")
        self.assertNotIn("mcp", cfg["retrieval"])
        backup = Path(data["backup"])
        self.assertTrue(backup.is_file())
        self.assertEqual(json.loads(backup.read_text(encoding="utf-8"))["retrieval"]["mode"], "mcp")
        self.assertTrue(Path(data["receipt"]).is_file())
        state = json.loads((self.root / "_automation" / "state" / "config-reconcile.json").read_text(encoding="utf-8"))
        self.assertTrue(state["reconciledHash"])
        self.assertEqual(rules.read_bytes(), rules_before)
        again = json.loads(self.call("--json"))
        self.assertEqual(again["status"], "local")
        self.assertEqual(again["changes"], [])
        self.assertEqual(len(list(self.config.parent.glob("kb-config.json.bak-migrate-*"))), 1)

    def test_index_default_fills_db_and_passes_validation(self):
        data = json.loads(self.call("--apply", "--json"))
        cfg = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual(cfg["retrieval"]["mode"], "index")
        self.assertTrue(cfg["retrieval"]["index"]["db"].endswith("_automation\\state\\kb-index\\index.db")
                        or cfg["retrieval"]["index"]["db"].endswith("_automation/state/kb-index/index.db"))
        self.assertTrue(cfg["retrieval"]["index"]["buildOnDemand"])
        self.assertTrue(any("index.db" in c for c in data["changes"]))

    def test_invalid_json_and_missing_config_fail_closed(self):
        self.config.write_text("{bad", encoding="utf-8")
        self.assertIn("[ERR]", self.call(code=2))
        self.config.unlink()
        self.assertIn("[ERR]", self.call(code=2))


if __name__ == "__main__":
    unittest.main()
