#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""migrate_local.py — 把旧版 Obsidian MCP 配置一次性迁移到本地检索

v1.6 起组件只维护本地读写和检索（index 本地全文 / wiki 标题检索），不再包含 MCP 通道。
本工具只处理配置和提示清单，不删除自定义规则、不覆盖用户笔记：

  python _automation/tools/migrate_local.py              预览（默认转本地全文 index）
  python _automation/tools/migrate_local.py --mode wiki  预览转为标题检索
  python _automation/tools/migrate_local.py --apply      备份配置后写入，保留原库、任务与笔记

同时列出仍引用 Obsidian/MCP 的自定义入口（规则、技能、Hook、提示词）和旧工具，便于逐项确认后再改。
已在本地通道时重复执行不会改文件。退出码：0 已完成或无需迁移，1 有待迁移项，2 输入或配置错误。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import re
import sys
from pathlib import Path

from kb_config import (
    ALLOWED_RETRIEVAL,
    TOOLKIT_VERSION,
    config_hash,
    save,
    structural_view,
    validate,
)

TERMS = [
    ("mcp", re.compile(r"(?<![a-z0-9_])mcp(?![a-z0-9_])", re.I)),
    ("obsidian", re.compile(r"obsidian", re.I)),
    ("vault_tool", re.compile(r"vault_(?:patch|write|read|append|move|list|delete|get_document_map)\b", re.I)),
    ("search_tool", re.compile(r"search_(?:simple|query)\b", re.I)),
    ("endpoint", re.compile(r"127\.0\.0\.1:27123|27123/mcp", re.I)),
]
LEGACY_TOOLS = (
    "_automation/tools/kb_obsidian_setup.py",
    "_automation/tools/kb_mcp_search.py",
    "_automation/tools/kb_mcp_memory.py",
    "_automation/tools/kb_obsidian_adapter.py",
    "_automation/tools/obsidian-plugin",
    "_automation/tools/obsidian_mcp.py",
)
SCAN_TARGETS = (
    ".codebuddy/rules",
    ".codebuddy/hooks",
    ".codebuddy/skills",
    "_automation/prompts",
    "_automation/agent-tasks",
)
SCAN_FILES = ("AGENTS.md", "CLAUDE.md", "GEMINI.md")
SCAN_GLOBS = ("_automation/prompt-*.md", "_automation/*.ps1", "_automation/*.cmd")
MCP_CONFIGS = (".mcp.json", ".codebuddy/mcp.json", ".codex/mcp.json", ".cursor/mcp.json")
SKIP_DIRS = {".git", "__pycache__", "node_modules", "state", "backups", "logs", "kb-trash"}
MAX_BYTES = 512 * 1024
MAX_FILES = 400


def _workspace_of(config: Path) -> Path:
    """配置位于 <工作区>/.codebuddy/kb-config.json。"""
    parent = config.parent
    return parent.parent if parent.name == ".codebuddy" else parent


def _text_files(ws: Path) -> list[Path]:
    found: list[Path] = []
    for rel in SCAN_FILES:
        p = ws / rel
        if p.is_file():
            found.append(p)
    for rel in SCAN_TARGETS:
        base = ws / rel
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if len(found) >= MAX_FILES:
                break
            if not p.is_file():
                continue
            if any(part in SKIP_DIRS for part in p.relative_to(ws).parts):
                continue
            if p.suffix.lower() not in (".md", ".py", ".ps1", ".sh", ".cmd", ".json", ".txt"):
                continue
            found.append(p)
    for pattern in SCAN_GLOBS:
        for p in sorted(ws.glob(pattern)):
            if p.is_file() and p not in found:
                found.append(p)
    return found[:MAX_FILES]


def scan_residuals(ws: Path, config: Path) -> list[dict]:
    """列出仍含 Obsidian/MCP 指令的自定义入口。只报告路径、行号与类别，不回显内容。"""
    rows: list[dict] = []
    for p in _text_files(ws):
        if p.resolve() == config.resolve():
            continue
        try:
            if p.stat().st_size > MAX_BYTES:
                continue
            text = p.read_text(encoding="utf-8-sig", errors="strict")
        except (OSError, UnicodeDecodeError):
            continue
        labels: set[str] = set()
        lines: list[int] = []
        count = 0
        for no, line in enumerate(text.splitlines(), 1):
            hit = [label for label, rx in TERMS if rx.search(line)]
            if not hit:
                continue
            count += 1
            labels.update(hit)
            if len(lines) < 5:
                lines.append(no)
        if count:
            rows.append({"file": p.relative_to(ws).as_posix(), "count": count,
                         "terms": sorted(labels), "lines": lines})
    return rows


def plan(cfg: dict, ws: Path, config: Path, target: str | None) -> dict:
    retrieval = cfg.get("retrieval") if isinstance(cfg.get("retrieval"), dict) else {}
    current = retrieval.get("mode")
    has_mcp_block = "mcp" in retrieval
    needs = current not in ALLOWED_RETRIEVAL or has_mcp_block
    chosen = target or (current if current in ALLOWED_RETRIEVAL and not has_mcp_block else None)
    if chosen is None:
        chosen = "index"
    if chosen not in ALLOWED_RETRIEVAL:
        raise ValueError("目标通道只能是 index 或 wiki。")
    changes: list[str] = []
    if current != chosen:
        changes.append("retrieval.mode: %s → %s" % (current if current is not None else "（未设置）", chosen))
    if has_mcp_block:
        changes.append("移除 retrieval.mcp 块")
    if chosen == "index":
        idx = retrieval.get("index") if isinstance(retrieval.get("index"), dict) else {}
        if not str(idx.get("db") or "").strip():
            changes.append("补齐 retrieval.index.db")
        if not isinstance(idx.get("buildOnDemand"), bool):
            changes.append("补齐 retrieval.index.buildOnDemand")
    legacy = [rel for rel in LEGACY_TOOLS if (ws / rel).exists()]
    mcp_configs = [rel for rel in MCP_CONFIGS if (ws / rel).is_file()]
    next_steps: list[str] = []
    if chosen == "index":
        next_steps.append('python _automation/tools/kb.py build --full')
        next_steps.append('python _automation/tools/kb.py search "<原笔记里的独特词>" -k 5')
    else:
        next_steps.append('python _automation/tools/kb.py search "<笔记标题里的独特词>" -k 5')
    if changes:
        next_steps.insert(0, "核对后追加 --apply 写入配置（写前自动备份）")
    residuals = scan_residuals(ws, config)
    if legacy or mcp_configs or residuals:
        next_steps.append("逐项核对列出的残留入口；配置文件确认不再需要后再由使用者手动移除")
    return {
        "config": str(config),
        "workspace": str(ws),
        "toolkit": TOOLKIT_VERSION,
        "current": current,
        "target": chosen,
        "status": "pending" if changes else "local",
        "changes": changes,
        "legacyTools": legacy,
        "mcpConfigs": mcp_configs,
        "residuals": residuals,
        "next": next_steps,
    }


def apply(cfg: dict, ws: Path, config: Path, target: str, result: dict) -> dict:
    raw = config.read_bytes()
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup = config.with_name(config.name + ".bak-migrate-" + stamp)
    retrieval = cfg.setdefault("retrieval", {})
    current = retrieval.get("mode")
    if target == "index":
        from kb_search import probe_sqlite
        probe_sqlite()
    retrieval["mode"] = target
    retrieval.pop("mcp", None)
    if target == "index":
        idx = retrieval.get("index") if isinstance(retrieval.get("index"), dict) else {}
        if not str(idx.get("db") or "").strip():
            idx["db"] = str(ws / "_automation" / "state" / "kb-index" / "index.db")
        if not isinstance(idx.get("buildOnDemand"), bool):
            idx["buildOnDemand"] = True
        retrieval["index"] = idx
    errors, _ = validate(cfg)
    if errors:
        raise ValueError("迁移后的配置未通过校验：" + "；".join(errors))
    backup.write_bytes(raw)
    save(config, cfg)
    state_dir = ws / "_automation" / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    if cfg.get("initialized") is True:
        (state_dir / "config-reconcile.json").write_text(json.dumps({
            "reconciledHash": config_hash(cfg),
            "reconciledAt": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "snapshot": structural_view(cfg),
            "note": "migrate_local %s → %s" % (current, target),
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    receipt = {
        "migratedAt": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "config": str(config), "from": current, "to": target,
        "backup": str(backup), "changes": result["changes"],
        "residuals": len(result["residuals"]), "legacyTools": result["legacyTools"],
    }
    (state_dir / "migrate-local-receipt.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return dict(result, status="migrated", backup=str(backup), receipt=str(state_dir / "migrate-local-receipt.json"))


def render(result: dict) -> None:
    print("配置：%s" % result["config"])
    print("检索通道：%s → %s（%s）" % (result.get("current"), result["target"], result["status"]))
    for item in result["changes"]:
        print("  - %s" % item)
    if result.get("backup"):
        print("已备份配置：%s" % result["backup"])
    for label, key in (("旧工具", "legacyTools"), ("MCP 配置文件", "mcpConfigs")):
        items = result.get(key) or []
        if items:
            print("%s（%d）：" % (label, len(items)))
            for rel in items:
                print("  - %s" % rel)
    rows = result.get("residuals") or []
    if rows:
        print("仍引用 Obsidian/MCP 的自定义入口（%d 个文件，仅列位置）：" % len(rows))
        for row in rows:
            print("  - %s  行 %s（%d 处）" % (row["file"], ",".join(map(str, row["lines"])), row["count"]))
    for step in result.get("next") or []:
        print("下一步：%s" % step)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", help="kb-config.json 路径（默认按工作区定位）")
    ap.add_argument("--workspace", help="工作区根目录（默认由配置位置推断）")
    ap.add_argument("--mode", choices=list(ALLOWED_RETRIEVAL), help="迁移后的本地通道，默认 index")
    ap.add_argument("--apply", action="store_true", help="写入配置（默认只预览）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    try:
        if args.config:
            config = Path(args.config).expanduser().resolve()
        else:
            from kb_config import config_path
            config = config_path()
        if not config.is_file():
            raise ValueError("配置文件不存在：%s" % config)
        try:
            cfg = json.loads(config.read_text(encoding="utf-8-sig"))
        except ValueError as exc:
            raise ValueError("配置文件不是合法 JSON：%s" % exc)
        if not isinstance(cfg, dict):
            raise ValueError("配置根节点必须是对象。")
        ws = Path(args.workspace).expanduser().resolve() if args.workspace else _workspace_of(config)
        if not ws.is_dir():
            raise ValueError("工作区目录不存在：%s" % ws)
        result = plan(cfg, ws, config, args.mode)
        if args.apply and result["changes"]:
            result = apply(cfg, ws, config, result["target"], result)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            render(result)
        if result.get("status") == "pending":
            return 1
        return 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print("[ERR] %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
