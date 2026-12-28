"""安装与重复升级的隔离回归，不依赖现有 CodeBuddy、Obsidian 或用户级目录。"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]


def snapshot(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, p.read_bytes())
            for p in root.rglob("*") if p.is_file()}


class InstallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="kb-install-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "独立用户"
        self.home.mkdir()
        self.ws = self.root / "研发 '小组' & 产品"
        self.vault = self.ws / "新建 知识库"
        self.cfg = self.ws / ".codebuddy/kb-config.json"
        self.settings = self.ws / ".codebuddy/settings.json"
        self.auto = self.ws / "_automation"
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                        PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
        self.env.pop("KB_CONFIG", None)

    def invoke(self, *command, ok=True):
        result = subprocess.run([str(s) for s in command], cwd=self.root, env=self.env,
                                capture_output=True, encoding="utf-8", errors="replace", timeout=45)
        self.assertEqual(result.returncode == 0, ok, result.stdout + "\n" + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        return result

    def install(self, *options, ok=True):
        return self.invoke(sys.executable, PACKAGE / "install.py", "--workspace", self.ws,
                           "--vault", self.vault, "--project", "原型 '试点'", *options, ok=ok)

    def test_minimal_install_and_initialize(self):
        self.install("--tools-only", "--dry-run")
        self.assertFalse(self.ws.exists())
        self.install("--tools-only")
        self.assertFalse(self.settings.exists())
        self.assertFalse((self.ws / ".codebuddy/hooks").exists())
        self.assertFalse((self.auto / "tools/obsidian-plugin").exists())
        self.assertFalse(self.vault.exists())
        data = json.loads(self.cfg.read_bytes())
        self.assertFalse(data["initialized"])
        self.assertEqual(data["vault"]["path"], str(self.vault))
        self.assertEqual(data["automations"]["engine"], "none")
        tool = self.auto / "tools/kb_config.py"
        self.invoke(sys.executable, tool, "--config", self.cfg, "initialize", "--mode", "wiki",
                    "--layout", "lite-4")
        self.assertTrue(json.loads(self.cfg.read_bytes())["initialized"])
        before = snapshot(self.root)
        self.install("--tools-only", "--force")
        self.assertEqual(before, snapshot(self.root))

    def test_core_only_requires_existing_install_and_confirms_changes(self):
        self.install("--core-only","--dry-run",ok=False)
        self.assertFalse(self.ws.exists())
        self.install()
        before = snapshot(self.root)
        self.install("--core-only","--force",ok=False)
        self.install("--core-only","--tools-only","--force",ok=False)
        self.install("--core-only","--install-tasks","--force",ok=False)
        self.assertEqual(snapshot(self.root),before)

    def test_core_only_preserves_customizations_and_uses_private_reader(self):
        self.install()
        cli = self.auto / "tools/kb.py"
        self.invoke(sys.executable,cli,"init","--mode","wiki","--layout","lite-4")
        for path in (self.ws / ".codebuddy/hooks/load-kb.py", self.auto / "collect_daily.py",
                     self.auto / "nightly-common.ps1", self.auto / "agent-tasks/custom.md",
                     self.auto / "prompts/prompt-daily.md", self.auto / "kb-templates/00-索引/知识库架构.md"):
            path.parent.mkdir(parents=True,exist_ok=True)
            path.write_bytes(b"raise RuntimeError('unrelated custom code must not run')\n")
        day = "2026-03-12"
        legacy = self.auto / "inbox" / (day + ".json")
        legacy.parent.mkdir(exist_ok=True)
        legacy.write_bytes(b'{"custom":"unchanged"}')
        cfg = json.loads(self.cfg.read_bytes())
        cfg["diary"].update(enabled=True,crossSession=True,scope="workspace",sources=["manual"])
        self.cfg.write_bytes(json.dumps(cfg,ensure_ascii=False).encode())
        cli.write_bytes(b"# previous version")
        (self.auto / "tools/kb_history_reader.py").unlink()
        before = snapshot(self.ws)
        self.install("--core-only",ok=False)
        self.install("--core-only","--dry-run")
        self.assertEqual(snapshot(self.ws),before)
        self.install("--core-only","--force")
        after = snapshot(self.ws)
        changed = [k for k in set(before)|set(after) if before.get(k)!=after.get(k)]
        self.assertTrue(changed)
        self.assertTrue(all(k.parts[:2] in [("_automation","tools"),("_automation","backups")] for k in changed))
        self.assertEqual(cli.read_bytes(), (PACKAGE / "components/tools/kb.py").read_bytes())
        self.assertEqual(self.cfg.read_bytes(),before[self.cfg.relative_to(self.ws)][1])
        self.invoke(sys.executable,cli,"validate")
        info = json.loads(self.invoke(sys.executable,cli,"collect","--date",day,"--apply").stdout)
        self.assertEqual(info["result"],"collected")
        self.assertEqual(Path(info["file"]), legacy.parent / "collect" / legacy.name)
        self.assertEqual(legacy.read_bytes(),b'{"custom":"unchanged"}')
        self.assertFalse((self.auto / "state/kb-index").exists())
        cfg["diary"]["crossSession"] = False
        self.cfg.write_bytes(json.dumps(cfg).encode())
        denied = json.loads(self.invoke(sys.executable,cli,"collect","--date",day,"--apply").stdout)
        self.assertFalse(denied["scanned"])
        self.assertEqual(denied["result"],"disabled")

    def test_full_install_preserves_notes_and_settings(self):
        self.vault.mkdir(parents=True)
        (self.vault / "私人笔记.md").write_text("旧内容", encoding="utf-8")
        notes = snapshot(self.vault)
        self.settings.parent.mkdir()
        other = {"hooks": [{"type": "command", "command": "echo load-kb.py"}]}
        self.settings.write_text(json.dumps({"theme": "blue", "hooks": {"SessionStart": [other]}}),
                                 encoding="utf-8-sig")
        self.install()
        settings = json.loads(self.settings.read_bytes())
        self.assertEqual(settings["theme"], "blue")
        self.assertEqual(settings["hooks"]["SessionStart"][0], other)
        self.assertEqual(len(settings["hooks"]["SessionStart"]), 2)
        self.assertEqual(notes, snapshot(self.vault))
        self.assertFalse(any(self.home.iterdir()))
        self.assertTrue((self.ws / ".codebuddy/skills/kb-init/SKILL.md").is_file())
        self.assertEqual((self.auto / "kb_task.py").read_bytes(),
                         (PACKAGE / "components/automation/kb_task.py").read_bytes())
        self.assertIn("''小组''", (self.auto / "nightly-common.ps1").read_text(encoding="utf-8-sig"))
        before = snapshot(self.root)
        self.install()
        self.assertEqual(before, snapshot(self.root))

    def test_force_backs_up_changes_preserving_config(self):
        self.install()
        hook = self.ws / ".codebuddy/hooks/load-kb.py"
        tool = self.auto / "tools/kb_config.py"
        sync = self.auto / "kb-sync-config.json"
        hook.write_bytes(b"# customized hook\n")
        tool.write_bytes(b"raise RuntimeError('must not run existing scripts')\n")
        sync.write_bytes(b'{"projects":[]}')
        cfg = json.loads(self.cfg.read_bytes())
        cfg["custom"] = "preserved"
        self.cfg.write_bytes(json.dumps(cfg).encode())
        before = snapshot(self.root)
        self.install()
        self.install("--force", "--dry-run")
        self.assertEqual(before, snapshot(self.root))
        self.install("--force")
        self.assertEqual(hook.read_bytes(), (PACKAGE / "components/codebuddy/hooks/load-kb.py").read_bytes())
        backups = list((self.auto / "backups").glob("install-*/.codebuddy/hooks/load-kb.py"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b"# customized hook\n")
        self.assertEqual(sync.read_bytes(), b'{"projects":[]}')
        self.assertEqual(json.loads(self.cfg.read_bytes()), cfg)

    def test_hook_and_config_customizations(self):
        self.settings.parent.mkdir(parents=True)
        existing = {"matcher": "startup", "hooks": [
            {"type": "command", "command": "python .codebuddy/hooks/load-kb.py", "timeout": 75},
            {"type": "command", "command": "echo unrelated"}]}
        self.settings.write_text(json.dumps({"hooks": {"SessionStart": [existing]}}), encoding="utf-8")
        self.install()
        group, = json.loads(self.settings.read_bytes())["hooks"]["SessionStart"]
        self.assertEqual(group["matcher"], "startup")
        self.assertEqual(group["hooks"][0]["timeout"], 75)
        self.assertEqual(group["hooks"][1], existing["hooks"][1])
        preset = self.root / "预置.json"
        original = self.cfg.read_bytes()
        cfg = json.loads(original)
        cfg.update(initialized=True, custom="测试")
        preset.write_text(json.dumps(cfg), encoding="utf-8")
        self.install("--config-file", preset, ok=False)
        self.assertEqual(original, self.cfg.read_bytes())
        self.install("--config-file", preset, "--force")
        self.assertFalse(json.loads(self.cfg.read_bytes())["initialized"])
        self.assertEqual(json.loads(self.cfg.read_bytes())["custom"], "测试")
        backups = list((self.auto / "backups").glob("install-*/.codebuddy/kb-config.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), original)

    def test_invalid_settings_do_not_trigger_partial_install(self):
        self.settings.parent.mkdir(parents=True)
        for raw in (b'{"bad', b'{}{}', b'["x"]', b'{"hooks":{"SessionStart":true}}',
                    b'{"custom": 1, "custom": 2}'):
            with self.subTest(raw=raw):
                self.settings.write_bytes(raw)
                before = snapshot(self.root)
                self.install("--force", ok=False)
                self.assertEqual(before, snapshot(self.root))
        self.install("--no-hook")
        self.assertEqual(self.settings.read_bytes(), raw)

    def test_vault_mismatch_and_foreign_sidecar_are_refused(self):
        self.install("--tools-only")
        before = snapshot(self.root)
        self.install("--force", "--vault", self.root / "另一库", ok=False)
        self.assertEqual(before, snapshot(self.root))
        sidecar = self.ws / ".codebuddy/hooks/kb-config-path.txt"
        sidecar.parent.mkdir()
        sidecar.write_text(str(self.root / "别处配置.json"), encoding="utf-8")
        before = snapshot(self.root)
        self.install("--force", "--tools-only", ok=False)
        self.assertEqual(before, snapshot(self.root))

    def test_vault_overlap_is_refused(self):
        for target in (self.ws, self.root, self.auto / "vault", self.ws / ".codebuddy/库"):
            with self.subTest(target=target):
                self.install("--vault", target, "--tools-only", ok=False)
                self.assertFalse(self.ws.exists())

    def test_redirected_directory_is_refused(self):
        self.ws.mkdir()
        external = self.root / "其他位置"
        external.mkdir()
        try:
            self.auto.symlink_to(external, target_is_directory=True)
        except OSError:
            if os.name != "nt" or not shutil.which("powershell.exe"):
                self.skipTest("当前系统不允许创建符号链接")
            # 标准 Windows 普通账号也能在本地卷内创建目录联接。
            self.env.update(KB_TEST_LINK=str(self.auto), KB_TEST_TARGET=str(external))
            self.invoke("powershell.exe", "-NoProfile", "-Command",
                        "New-Item -ItemType Junction -Path $env:KB_TEST_LINK -Target $env:KB_TEST_TARGET")
        self.install("--force", ok=False)
        self.assertFalse(any(external.iterdir()))
        self.assertFalse(self.cfg.exists())

    @unittest.skipUnless(os.name == "nt", "Windows 包装脚本")
    def test_powershell_wrapper(self):
        self.invoke("powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", PACKAGE / "install.ps1", "-Workspace", self.ws, "-Vault", self.vault,
                    "-ToolsOnly", "-DryRun")
        self.assertFalse(self.ws.exists())
        self.invoke("powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", PACKAGE / "install.ps1", "-Workspace", self.ws, "-Vault", self.vault)
        command = json.loads(self.settings.read_bytes())["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        self.assertIn("load-kb.ps1", command)
        self.assertEqual(json.loads(self.cfg.read_bytes())["vault"]["path"], str(self.vault))

    @unittest.skipUnless(os.name != "nt" and shutil.which("bash"), "macOS 或 Linux 包装脚本")
    def test_posix_wrapper(self):
        self.invoke("bash", PACKAGE / "install.sh", "--workspace", self.ws, "--vault", self.vault,
                    "--tools-only")
        self.assertEqual(json.loads(self.cfg.read_bytes())["vault"]["path"], str(self.vault))
        self.assertFalse(self.settings.exists())


if __name__ == "__main__":
    unittest.main()
