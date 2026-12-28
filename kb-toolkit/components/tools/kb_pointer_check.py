#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb_pointer_check.py — 校验知识库里的「代码指针」是否仍然指向真实代码

为什么需要它
------------
知识库初始化生成（kb-bootstrap）刻意**不复制代码实现**，只写指针：
    `repo-id:相对路径#符号`
例如 `aide:src/main/java/com/bzx/aide/solon/IntentChatController.java#intentChat`。
指针的好处是不重复、不腐化；代价是**会失效**——文件被移动、类被改名、仓库被删。
本脚本把「指针是否可达」变成一条可重复执行的检查，而不是靠人肉核对。

指针语法（唯一认可的写法）
--------------------------
行内代码，三段式，缺一不可：
    `repo-id:path/to/File.java#symbol`
  * repo-id 必须在 kb-config.json 的 codeSpaces.repos[].id 里登记过；
  * path 是相对仓库根的路径，正斜杠；
  * symbol 是类名 / 方法名 / 常量名 / 表名，脚本用子串匹配（不解析 AST）。

退出码
------
  0 没有失效指针
  1 配置读不到 / 参数错误
  2 存在失效指针（可当门禁用）

用法
----
  python _automation/tools/kb_pointer_check.py
  python _automation/tools/kb_pointer_check.py --csv out.csv --json
  python _automation/tools/kb_pointer_check.py --no-symbol   # 只校验文件存在
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

def _configure_stdio() -> None:
    """控制台保持系统默认（Windows 走 Unicode API，中文不会乱码）；
    被重定向/管道时才切 UTF-8，便于 Agent 与脚本读取。"""
    try:
        if not sys.stdout.isatty():
            sys.stdout.reconfigure(encoding="utf-8")
        if not sys.stderr.isatty():
            sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass


_configure_stdio()

SCRIPT = Path(__file__).resolve()
WORKSPACE = SCRIPT.parents[2]
DEFAULT_CONFIG = WORKSPACE / ".codebuddy" / "kb-config.json"

# 行内代码：`...`（允许表格里出现，禁止跨行）
INLINE_CODE = re.compile(r"`([^`\n]+)`")
POINTER = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_-]*):([^#\s]+?)(?:#([^\s]+))?$")

SKIP_DIRS = {
    ".obsidian", ".git", ".trash", "node_modules", "_attachments",
    ".codebuddy", "_automation", "__pycache__",
}


def load_config(path: Path) -> dict:
    if not path.exists():
        print("[ERR] 找不到配置：%s" % path)
        raise SystemExit(1)
    try:
        with path.open("r", encoding="utf-8-sig") as f:
            return json.load(f)
    except json.JSONDecodeError as exc:
        print("[ERR] 配置不是合法 JSON：%s" % exc)
        raise SystemExit(1)


def repo_map(cfg: dict) -> dict:
    repos = ((cfg.get("codeSpaces") or {}).get("repos") or [])
    out = {}
    for r in repos:
        if isinstance(r, dict) and r.get("id") and r.get("path"):
            out[r["id"]] = Path(r["path"])
    return out


def iter_notes(vault: Path):
    for p in vault.rglob("*.md"):
        if any(part in SKIP_DIRS for part in p.relative_to(vault).parts):
            continue
        yield p


def check_symbol(text: str, symbol: str) -> bool:
    """符号匹配：类名/方法名/表名都用子串，大小写敏感。"""
    if not symbol:
        return True
    if symbol in text:
        return True
    # 允许 `Foo#bar` 之外写成 `Foo.bar` 的情况：最后一段单独再试一次
    tail = re.split(r"[.#]", symbol)[-1]
    return bool(tail) and tail in text


def main() -> int:
    ap = argparse.ArgumentParser(description="校验知识库代码指针可达性")
    ap.add_argument("--config", default=str(DEFAULT_CONFIG))
    ap.add_argument("--vault", help="知识库根目录（默认取配置里的 vault.path）")
    ap.add_argument("--csv", help="把失效指针写入 CSV")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--no-symbol", action="store_true", help="只校验文件存在，不校验符号")
    ap.add_argument("--max-report", type=int, default=50, help="控制台最多打印多少条失效")
    args = ap.parse_args()

    cfg = load_config(Path(args.config))
    vault = Path(args.vault or (cfg.get("vault") or {}).get("path") or "")
    if not vault or not vault.exists():
        print("[ERR] 知识库目录不存在：%s" % vault)
        return 1

    repos = repo_map(cfg)
    if not repos:
        print("[WARN] 配置里没有代码空间，指针检查无事可做（只做需求原型时属正常）")
        if args.json:
            print(json.dumps({"pointers": 0, "broken": [], "repos": 0}, ensure_ascii=False, indent=2))
        return 0

    total = 0
    checked = 0
    broken = []
    cache: dict[Path, str] = {}

    for note in iter_notes(vault):
        try:
            content = note.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for m in INLINE_CODE.finditer(content):
            raw = m.group(1).strip()
            pm = POINTER.match(raw)
            if not pm:
                continue
            rid, rel, symbol = pm.group(1), pm.group(2), pm.group(3) or ""
            if rid not in repos:
                continue  # 不是本工作区的仓库 id，视为普通文本
            total += 1
            target = repos[rid] / rel.replace("\\", "/")
            reason = ""
            if not target.exists():
                reason = "文件不存在"
            elif symbol and not args.no_symbol:
                if target not in cache:
                    try:
                        cache[target] = target.read_text(encoding="utf-8", errors="ignore")
                    except Exception:
                        cache[target] = ""
                if not check_symbol(cache[target], symbol):
                    reason = "符号未找到"
            checked += 1
            if reason:
                broken.append(
                    {
                        "note": str(note.relative_to(vault)).replace("\\", "/"),
                        "line": content[: m.start()].count("\n") + 1,
                        "pointer": raw,
                        "repo": rid,
                        "target": str(target),
                        "reason": reason,
                    }
                )

    if args.csv:
        with open(args.csv, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["note", "line", "pointer", "repo", "target", "reason"])
            w.writeheader()
            w.writerows(broken)
        print("[OK] 失效清单已写入 %s" % args.csv)

    if args.json:
        print(json.dumps(
            {
                "vault": str(vault),
                "repos": len(repos),
                "pointers": total,
                "checked": checked,
                "broken": broken,
            },
            ensure_ascii=False,
            indent=2,
        ))
    else:
        print("知识库：%s" % vault)
        print("仓库  ：%d 个（%s）" % (len(repos), ", ".join(sorted(repos))))
        print("指针  ：%d 条，失效 %d 条" % (total, len(broken)))
        if total == 0:
            print("  [WARN] 一条指针都没找到 —— kb-bootstrap 是否还没跑？")
        for b in broken[: args.max_report]:
            print("  [ERR] %s:%s  %s  → %s（%s）" % (b["note"], b["line"], b["pointer"], b["target"], b["reason"]))
        if len(broken) > args.max_report:
            print("  ... 另有 %d 条，见 --csv" % (len(broken) - args.max_report))
        if not broken:
            print("  [OK  ] 全部指针可达")

    return 2 if broken else 0


if __name__ == "__main__":
    raise SystemExit(main())
