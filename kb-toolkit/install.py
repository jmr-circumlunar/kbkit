#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""在工作区部署工具。安装阶段不创建、不扫描、不改写目标知识库。

普通部署：python install.py --workspace 工作区 --vault 工作区/知识库
轻量部署：加 --tools-only，只写本地配置、模板和 Python 工具。
原地升级：先 --force --dry-run，确认路径后 --force；被替换的文件自动备份。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import runpy
import shlex
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

PKG_ROOT = Path(__file__).resolve().parent
COMPONENTS = PKG_ROOT / "components"


def say(tag: str, msg: str) -> None:
    print(f"[{tag}] {msg}")


def tokens_for(args) -> dict:
    ws = args.workspace
    return {
        "{{WORKSPACE}}": str(ws), "{{VAULT}}": str(args.vault),
        "{{VAULT_NAME}}": args.vault_name, "{{PROJECT}}": args.project,
        **{"{{PROJECT_" + letter + "}}": "项目" + letter for letter in "BCDEFGH"},
        "{{REPO_ROOT}}": args.repo_root or str(ws / "repos"),
        "{{LAB_ROOT}}": str(ws / "labs"), "{{CODE_ROOT}}": str(ws / "code"),
        "{{SKILLPACK_ROOT}}": str(ws / "skill-pack"),
        "{{SERVICE_NAME}}": "backend-service", "{{WEB_APP_NAME}}": "frontend-web",
        "{{COMMON_LIB}}": "common-lib", "{{BRANCH_FEATURE}}": "feature/main",
        "{{BRANCH_HOTFIX}}": "hotfix", "{{MODEL}}": args.model or "{{MODEL}}",
        "{{当前用户}}": "<当前用户>",
        "{{上级}}": "<直属上级>", "{{示例用户}}": "<示例用户>",
    }


def expand(text: str, tokens: dict, json_mode: bool = False) -> str:
    # 单次展开，项目名称中即便含占位符字样也不会再被替换。
    def replace(match):
        value = tokens.get(match[0], match[0])
        return json.dumps(value, ensure_ascii=False)[1:-1] if json_mode else value
    return re.sub(r"\{\{[\w]+\}\}", replace, text)


def render(src: Path, tokens: dict) -> bytes:
    ext = src.suffix.lower()
    # Python 工具含运行时占位符。安装时替换会破坏 Windows 反斜杠、引号和换库逻辑。
    if ext not in {".md", ".txt", ".json", ".template", ".ps1"}:
        return src.read_bytes()
    text = src.read_text(encoding="utf-8-sig")
    if ext == ".ps1":
        # 将脚本中的模型参数统一为单引号字面量，按 PowerShell 规则转义。
        text = text.replace('"{{MODEL}}"', "'{{MODEL}}'")
        tokens = {k: v.replace("'", "''") for k, v in tokens.items()}
    result = expand(text, tokens, ext == ".json" or src.name.endswith(".json.template"))
    return result.encode("utf-8-sig" if ext == ".ps1" else "utf-8")


def parse_json(raw: bytes, path: Path) -> dict:
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("JSON 包含重名键")
            obj[key] = value
        return obj
    try:
        obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique)
    except ValueError as exc:
        raise ValueError(f"{path} 不是有效的 UTF-8 JSON，已保留原文件。{exc}") from exc
    if not isinstance(obj, dict):
        raise ValueError(f"{path} 必须是 JSON 对象，已保留原文件")
    return obj


def to_json(obj: dict) -> bytes:
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def guard(root: Path, path: Path) -> None:
    """只写 root 下的普通路径，不跟随符号链接和 Windows 联接点。"""
    current = root
    for part in path.relative_to(root).parts:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)):
            raise ValueError(f"安装路径含链接或重解析点，请使用独立目录。{current}")
        if current != path and not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"上级路径不是目录。{current}")


def existing(path: Path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"安装目标不是普通文件。{path}")
    return path.read_bytes()


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fp:
        tmp = Path(fp.name)
        try:
            fp.write(data)
            fp.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


class InstallPlan:
    """先检查冲突和内容，再备份并逐文件替换。原有配置仅按明确选项合并。"""

    def __init__(self, args):
        self.ws = args.workspace
        self.force = args.force
        self.changes = {}
        self.dirs = set()
        self.kept = []
        self.initialized = False

    def read(self, path: Path):
        guard(self.ws, path)
        return existing(path)

    def add(self, dst: Path, content: bytes, *, replace=None):
        before = self.read(dst)
        if before == content:
            return
        if before is not None and not (self.force if replace is None else replace):
            self.kept.append(dst)
            return
        self.changes[dst] = (before, content)

    def tree(self, source: str, target: Path, tokens: dict, *, python_only=False):
        root = COMPONENTS / source
        if not root.is_dir():
            raise ValueError(f"缺少组件目录。{root}")
        for src in sorted(root.rglob("*")):
            if "__pycache__" in src.parts or src.name.startswith(".") or src.suffix == ".pyc":
                continue
            if src.is_file() and (not python_only or src.suffix == ".py"):
                self.add(target / src.relative_to(root), render(src, tokens))

    def commit(self, dry_run: bool):
        for directory in self.dirs:
            guard(self.ws, directory)
            if directory.exists() and not directory.is_dir():
                raise ValueError(f"目标目录被同名文件占用。{directory}")
        replaced = [p for p, (old, _) in self.changes.items() if old is not None]
        if replaced:
            backup_root = self.ws / "_automation/backups"
            guard(self.ws, backup_root)
        for p in self.kept:
            say("保留", f"{p.relative_to(self.ws)} 与包内不同，未覆盖")
        say("预览" if dry_run else "安装",
            f"新增 {len(self.changes) - len(replaced)} 个文件，替换 {len(replaced)} 个，保留差异 {len(self.kept)} 个")
        if dry_run:
            for path, (before, _) in self.changes.items():
                if before is None:
                    say("将新增", str(path))
            for path in replaced:
                say("将备份并替换", str(path))
            return
        if replaced:
            backup_root.mkdir(parents=True, exist_ok=True)
            backup = Path(tempfile.mkdtemp(prefix="install-", dir=backup_root))
            for path in replaced:
                atomic_write(backup / path.relative_to(self.ws), self.changes[path][0])
            say("备份", str(backup))
        for directory in self.dirs:
            directory.mkdir(parents=True, exist_ok=True)
        done = []
        try:
            for path, (before, after) in self.changes.items():
                if self.read(path) != before:
                    raise ValueError(f"安装期间文件有变动，请重新检查。{path}")
                atomic_write(path, after)
                done.append(path)
        except Exception:
            for path in reversed(done):
                before, after = self.changes[path]
                if self.read(path) == after:
                    if before is None:
                        path.unlink()
                    else:
                        atomic_write(path, before)
            raise


def hook_command(windows_ps_hook: bool) -> str:
    if windows_ps_hook:
        return "powershell.exe -NoProfile -ExecutionPolicy Bypass -File .codebuddy/hooks/load-kb.ps1"
    if os.name == "nt":
        return subprocess.list2cmdline([sys.executable, ".codebuddy/hooks/load-kb.py"])
    return f"{shlex.quote(sys.executable)} .codebuddy/hooks/load-kb.py"


def register_hook(plan, windows_ps_hook: bool) -> None:
    path = plan.ws / ".codebuddy/settings.json"
    raw = plan.read(path)
    data = parse_json(raw, path) if raw is not None else {}
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict) or not isinstance(hooks.setdefault("SessionStart", []), list):
        raise ValueError(f"{path} 的 hooks / SessionStart 格式异常，请检查或使用 --no-hook")
    desired = hook_command(windows_ps_hook)
    known = {hook_command(True), hook_command(False), "python .codebuddy/hooks/load-kb.py",
             "python3 .codebuddy/hooks/load-kb.py"}
    retained = []
    registered = False
    for group in hooks["SessionStart"]:
        if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
            retained.append(group)
            continue
        updated = []
        for hook in group["hooks"]:
            if (isinstance(hook, dict) and hook.get("type") == "command"
                    and isinstance(hook.get("command"), str) and hook["command"] in known):
                if not registered:
                    # 保留原顺序、匹配规则、超时参数和其他用户字段。
                    updated.append({**hook, "command": desired})
                    registered = True
            else:
                updated.append(hook)
        if updated or not group["hooks"]:
            retained.append({**group, "hooks": updated})
    if not registered:
        retained.append({"hooks": [{"type": "command", "command": desired, "timeout": 30}]})
    if hooks["SessionStart"] != retained:
        hooks["SessionStart"] = retained
        plan.add(path, to_json(data), replace=True)


def check_target(value, target: Path, source: Path):
    if (not isinstance(value, str) or not value.strip()
            or Path(value).expanduser().resolve() != target):
        raise ValueError(f"{source} 与本次目标不一致。请核对路径或改用独立工作区，--force 不能换库")


def prepare_config(plan, args, tokens):
    cb = args.workspace / ".codebuddy"
    cfg_path = cb / "kb-config.json"
    sidecar = cb / "hooks/kb-config-path.txt"
    for path, expected in ((sidecar, cfg_path), (cb / "kb-path.txt", args.vault)):
        raw = plan.read(path)
        if raw is not None:
            check_target(raw.decode("utf-8-sig").strip(), expected, path)
        elif not getattr(args, "core_only", False) and (path != sidecar or not args.tools_only):
            plan.add(path, (str(expected) + "\n").encode("utf-8"), replace=False)

    raw = plan.read(cfg_path)
    if raw is not None:
        cfg = parse_json(raw, cfg_path)
        vault = cfg.get("vault")
        check_target(vault.get("path") if isinstance(vault, dict) else None, args.vault, cfg_path)
        if not args.config_file:
            plan.initialized = cfg.get("initialized") is True
            say("保留", "已有 kb-config.json，保留原配置和初始化状态")
            return
        if not args.force:
            raise ValueError("已有配置。载入新草稿需要显式指定 --config-file 与 --force")

    if getattr(args, "core_only", False):
        raise ValueError("仅更新核心要求原工作区已有配置，不生成或替换草稿。")
    src = (Path(args.config_file).expanduser() if args.config_file
           else COMPONENTS / "codebuddy/kb-config.template.json")
    cfg = parse_json(expand(src.read_text(encoding="utf-8-sig"), tokens, True).encode("utf-8"), src)
    vault = cfg.get("vault")
    check_target(vault.get("path") if isinstance(vault, dict) else None, args.vault, src)
    cfg["vault"]["path"] = str(args.vault)
    cfg.update(initialized=False, initializedAt=None)
    if args.tools_only and not args.config_file:
        cfg["automations"]["engine"] = "none"
    # 校验使用随包代码，绝不运行工作区中已有的同名脚本。
    validate = runpy.run_path(str(COMPONENTS / "tools/kb_config.py"))["validate"]
    errors, _ = validate(cfg, draft=True)
    if errors:
        raise ValueError("配置草稿无效。\n" + "\n".join(errors))
    plan.add(cfg_path, to_json(cfg), replace=True)


def prepare_install(args):
    ws, vault = args.workspace, args.vault
    cb, auto = ws / ".codebuddy", ws / "_automation"
    if ws == Path(ws.anchor) or vault == Path(vault.anchor):
        raise ValueError("工作区与知识库不能是磁盘根目录")
    if ws.is_relative_to(vault) or vault.is_relative_to(cb) or vault.is_relative_to(auto):
        raise ValueError("工作区不能位于库内，知识库也不能放在 .codebuddy 或 _automation 内")
    if ws.is_relative_to(COMPONENTS) or vault.is_relative_to(COMPONENTS):
        raise ValueError("请使用工具包 components 目录以外的工作区和知识库")
    if any(p.exists() and not p.is_dir() for p in (ws, vault)):
        raise ValueError("工作区、知识库路径必须指向目录")
    sources = ["tools/kb.py", "tools/kb_config.py", "tools/kb_initialize.py", "tools/kb_search.py",
               "tools/kb_memory.py", "tools/kb_upgrade.py", "tools/kb_selftest.py",
               "tools/kb_write.py", "tools/kb_backup.py", "vault/00-索引/工作空间上下文.md",
               "tools/kb_guide.py", "tools/kb_session.py", "tools/kb_schedule.py", "tools/kb_queue.py",
               "tools/kb_cycle.py", "tools/kb_find.py", "tools/kb_eval.py", "tools/migrate_local.py",
               "tools/kb_collect.py", "automation/collect_daily.py"]
    core = getattr(args, "core_only", False)
    if not args.tools_only and not core:
        sources += ["skills/kb-init/SKILL.md", "skills/kb-bootstrap/SKILL.md",
                    "automation/register-scheduled-tasks.ps1"]
    missing = [name for name in sources if not (COMPONENTS / name).is_file()]
    if missing:
        raise ValueError("工具包不完整，请重新解压。缺少 " + "、".join(missing))

    tokens = tokens_for(args)
    plan = InstallPlan(args)
    prepare_config(plan, args, tokens)
    if core:
        if (not plan.initialized or not vault.is_dir() or plan.read(auto / "tools/kb.py") is None or
                ws.name == ".kb" or plan.read(ws / ".kb/toolkit.json") is not None):
            raise ValueError("仅更新核心限已初始化的完整工作区及原库。轻量版请用 upgrade_portable.py。")
        if not args.dry_run and not args.force:
            raise ValueError("请先用 --core-only --dry-run 检查路径，再加 --force 更新核心。")
        plan.force = True
        say("限定范围", "仅升级 _automation/tools 下的 Python 工具。保留所有原入口、模板、采集程序和任务。")
    # 新版采集使用同版本的独立读取器，不能让旧定时脚本绕过来源与项目过滤。
    plan.add(auto / "tools/kb_history_reader.py", (COMPONENTS / "automation/collect_daily.py").read_bytes())
    if core:
        plan.tree("tools", auto / "tools", tokens, python_only=True)
        return plan
    plan.tree("vault", auto / "kb-templates", {**tokens, "{{VAULT_NAME}}": "{{VAULT_NAME}}"})
    plan.tree("tools", auto / "tools", tokens, python_only=args.tools_only)
    plan.dirs.add(auto / "state")
    if args.tools_only:
        plan.add(auto / "collect_daily.py", (COMPONENTS / "automation/collect_daily.py").read_bytes())
        return plan
    for rel in ("hooks/load-kb.py", "hooks/load-kb.ps1", "hooks/kb-context-path.txt", "rules/kb-usage.md"):
        plan.add(cb / rel, render(COMPONENTS / "codebuddy" / rel, tokens),
                 replace=False if rel.endswith(".txt") else args.force)
    plan.tree("skills", cb / "skills", tokens)
    plan.tree("automation", auto, tokens)
    plan.dirs.update({auto / "logs", auto / "pending"})
    sync = auto / "kb-sync-config.json"
    template = auto / "kb-sync-config.json.template"
    if plan.read(sync) is None:
        content = plan.changes[template][1] if template in plan.changes else plan.read(template)
        if content is None:
            raise ValueError("缺少同步配置模板")
        parse_json(content, template)
        plan.add(sync, content, replace=False)
    if not args.no_hook:
        register_hook(plan, args.windows_ps_hook)
    return plan


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="部署到工作区。不会创建或修改目标库中的笔记")
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--vault", required=True)
    ap.add_argument("--vault-name", default="")
    ap.add_argument("--project", default="我的项目")
    ap.add_argument("--model", default="")
    ap.add_argument("--repo-root", default="")
    ap.add_argument("--config-file", default="", help="同一目标库的预置配置草稿")
    ap.add_argument("--skip-vault", action="store_true", help="兼容旧命令，默认不改知识库")
    ap.add_argument("--install-tasks", action="store_true", help="显式注册 Windows 任务，会替换同名任务")
    ap.add_argument("--force", action="store_true", help="备份并更新组件，保留用户配置")
    ap.add_argument("--dry-run", action="store_true", help="检查路径、配置和待替换文件，不写入")
    ap.add_argument("--core-only", action="store_true", help="升级已初始化的完整工作区，只更新 _automation/tools 的 Python 工具，不改已有集成")
    ap.add_argument("--tools-only", action="store_true", help="只安装本地配置、骨架模板及 Python 工具")
    ap.add_argument("--no-hook", action="store_true", help="完整部署但不修改 settings.json")
    ap.add_argument("--windows-ps-hook", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    if sys.version_info < (3, 9):
        ap.error("需要 Python 3.9+")
    if args.core_only and (args.install_tasks or args.config_file or args.tools_only):
        ap.error("--core-only 不与安装任务、配置草稿或 --tools-only 混用")
    if args.tools_only and args.install_tasks:
        ap.error("--tools-only 不启用任务，请分开部署")
    if args.install_tasks and os.name != "nt":
        ap.error("--install-tasks 仅支持 Windows")
    if not args.workspace.strip() or not args.vault.strip() or not args.project.strip():
        ap.error("工作区、知识库和项目名不能为空")
    if any("\n" in v or "\r" in v for v in vars(args).values() if isinstance(v, str)):
        ap.error("参数不能包含换行")
    args.workspace = Path(args.workspace).expanduser().resolve()
    args.vault = Path(args.vault).expanduser().resolve()
    args.vault_name = args.vault_name or args.vault.name
    say("工作区", str(args.workspace))
    say("目标库", str(args.vault))
    plan = prepare_install(args)
    plan.commit(args.dry_run)
    if args.dry_run:
        return 0
    if args.install_tasks:
        auto = args.workspace / "_automation"
        reg = auto / "register-scheduled-tasks.ps1"
        if existing(reg) != render(COMPONENTS / "automation" / reg.name, tokens_for(args)):
            raise ValueError("工作区已有自定义任务注册脚本，未执行。请先核对脚本")
        subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", str(reg), "-BaseDir", str(auto), "-Vault", str(args.vault)], check=True)
    say("完成", "部署完成。安装阶段未修改目标库")
    if plan.initialized:
        say("下一步", "在原工作区运行 _automation/tools/kb.py upgrade --json 检查版本，再运行 validate")
    elif args.tools_only or args.no_hook:
        say("下一步", "首次使用请从工作区运行 _automation/tools/kb.py init，传入所选 --mode 与 --layout")
    else:
        say("下一步", "首次使用请在 CodeBuddy 打开工作区，开启新会话并执行 /kb-init")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.CalledProcessError) as exc:
        print(f"[错误] {exc}", file=sys.stderr)
        raise SystemExit(2)

