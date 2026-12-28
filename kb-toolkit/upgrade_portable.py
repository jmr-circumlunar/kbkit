#!/usr/bin/env python3
"""原地升级 v1.4.0 项目工具。保留知识库、调度和会话配置，默认只预览。"""
from __future__ import annotations
import argparse
from pathlib import Path
import sys
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "components/tools"))
import install
from kb_config import TOOLKIT_VERSION, validate
from kb_write import unlinked_path, WriteError


def update(root, apply):
    root = root.expanduser().resolve()
    if not root.is_dir() or root == Path(root.anchor) or root.is_relative_to(ROOT):
        raise ValueError("请指定已有的项目目录。")
    ws = unlinked_path(root, ".kb")
    if not ws.is_dir() or (root / ".codebuddy/kb-config.json").exists():
        raise ValueError("仅支持独立的 .kb 项目，请先核对绑定。")
    marker = unlinked_path(ws, "toolkit.json")
    path = unlinked_path(ws, ".codebuddy/kb-config.json")
    a, b = marker.read_bytes(), path.read_bytes()
    profile = install.parse_json(a, marker)
    cfg = install.parse_json(b, path)
    memory = cfg.get("memory") or {}
    vault = Path(profile["vault"]).resolve()
    version = profile["version"]
    if (version not in ("1.4.0", "1.5.0", TOOLKIT_VERSION) or profile["toolkit"] != "kb-toolkit"
            or cfg["component"]["version"] != version or not memory.get("portable")
            or Path(memory["root"]).resolve() != root or Path(profile["root"]).resolve() != root
            or profile["project"] != memory["project"] or profile["mode"] != cfg["retrieval"]["mode"]
            or Path(cfg["vault"]["path"]).resolve() != vault
            or profile["projects"] != cfg["vault"]["dirs"]["projects"] or not vault.is_dir()
            or (vault.is_relative_to(ws) and vault != ws / "知识库")):
        raise ValueError("版本、项目或知识库绑定不符，未改动。")
    if profile["mode"] == "index" and Path(cfg["retrieval"]["index"]["db"]).resolve() != ws / "_automation/state/kb-index/index.db":
        raise ValueError("本地索引位置不符，请先核对。")
    errors, _ = validate(cfg)
    if errors:
        raise ValueError("；".join(errors))
    if version == TOOLKIT_VERSION:
        print("当前已经是 " + TOOLKIT_VERSION + "，没有修改文件。")
        return
    args = argparse.Namespace(workspace=ws, vault=vault, vault_name=cfg["vault"]["name"],
                              project=profile["project"], force=True, tools_only=True, 
                              config_file=None, repo_root=None, model=None)
    plan = install.prepare_install(args)
    plan.add(ws / "kb.py", (ROOT / "components/quick_cli.py").read_bytes())
    plan.add(ws / "接力.md", (ROOT / "docs/接力.md").read_bytes())
    cfg["component"]["version"] = profile["version"] = TOOLKIT_VERSION
    plan.add(path, install.to_json(cfg))
    plan.add(marker, install.to_json(profile))
    if marker.read_bytes() != a or path.read_bytes() != b:
        raise ValueError("配置发生变化，请重新预览。")
    print(f"{version} → {TOOLKIT_VERSION} | {profile['project']} | {vault} | {profile['mode']}")
    plan.commit(dry_run=not apply)
    if apply:
        print("请用 .kb/kb.py validate、recall 和 session status 核对原项目。索引仅在选择本地全文时按需更新。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        update(args.workspace, args.apply)
    except (OSError, ValueError, KeyError, TypeError, WriteError) as exc:
        sys.exit("未完成升级。" + str(exc))
