#!/usr/bin/env python3
"""vault 完整性巡检：识别并还原被 JSON 包裹污染的 Markdown 笔记。

背景
----
Markdown 库中的笔记若被写入方误把「工具返回的 JSON 对象」
（如 {"path": ..., "content": ...}）当作正文写入，磁盘上会变成
**单行 JSON 字符串**，换行是字面量 ``\\n`` 两字符。此时：

* 标题树和 frontmatter 解析失败
* 按标题/块定位的读写全部失效（Target not found / could not resolve heading target）
* SessionStart Hook 会把这串 JSON 原样注入每次会话

本脚本负责「发现 + 还原」，让问题当天自愈而不是积累数天。

用法
----
    python check_vault_integrity.py                # 只扫描，输出清单
    python check_vault_integrity.py --fix          # 扫描并自动还原
    python check_vault_integrity.py --vault <path> # 指定 vault 根

退出码
------
    0  vault 干净
    2  发现污染但未修复（仅扫描模式）
    3  发现污染且已全部自动还原
    4  发现污染且存在无法自动还原的文件（需人工介入）
"""

from __future__ import annotations

import argparse
import os
import stat
import json
import re
import shutil
import sys
import uuid
from datetime import datetime
from pathlib import Path

# 不参与扫描的目录名
SKIP_DIRS = {".obsidian", ".git", "node_modules", ".trash", "99-资产/_attachments"}

# vault 内的正常字符集：真实换行
REAL_LF = "\n"

# 备份根目录（还原前留底，便于回滚）
BACKUP_ROOT = Path(__file__).resolve().parent / "state" / "vault-integrity-backup"


def default_vault_path() -> Path:
    """随检索和会话钩子读取当前工作区的有效库。"""
    tools_dir = Path(__file__).resolve().parent / "tools"
    sys.path.insert(0, str(tools_dir))
    from kb_config import config_path, load

    vault = (load(config_path()).get("vault") or {}).get("path")
    if not vault:
        raise SystemExit("未配置知识库目录，请先初始化或指定 --vault")
    return Path(vault).expanduser().resolve()


def looks_polluted(raw: str) -> bool:
    """判定文件是否被 JSON 包裹污染。

    强特征：以 {"content" 开头；
    辅特征：全文没有真实换行，但含字面量 \\n 转义。
    """
    head = raw.lstrip()[:32]
    if head.startswith('{"content"'):
        return True
    if REAL_LF not in raw and "\\n" in raw:
        return True
    return False


def _unescape(text: str) -> str:
    """把 JSON 字符串字面量反转义成真实文本（容错：未转义的真实换行原样保留）。"""
    mapping = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f"}
    out: list[str] = []
    i = 0
    length = len(text)
    while i < length:
        ch = text[i]
        if ch == "\\" and i + 1 < length:
            nxt = text[i + 1]
            if nxt in mapping:
                out.append(mapping[nxt])
                i += 2
                continue
            if nxt == "u" and i + 6 <= length:
                try:
                    out.append(chr(int(text[i + 2 : i + 6], 16)))
                    i += 6
                    continue
                except ValueError:
                    pass
            out.append(nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _unwrap_once(text: str) -> str | None:
    """剥离一层 {"content": "..."}，返回其内的原始文本；结构不符返回 None。

    不依赖严格的 json.loads —— 实测存在「内层 JSON 自身含未转义字符」的样本
    （写入方把已污染内容又整体包了一层），严格解析会失败，故用容错解包。
    """
    match = re.match(r'^\s*\{\s*"content"\s*:\s*"', text)
    if not match:
        return None
    body = text[match.end() :]
    stripped = body.rstrip()
    if stripped.endswith('"}'):
        inner = stripped[:-2]
    else:
        idx = body.rfind('"')
        if idx == -1:
            return None
        inner = body[:idx]
    return _unescape(inner)


def extract_markdown(raw: str, max_depth: int = 5) -> str | None:
    """从 JSON 包裹中取出原始 markdown；取不出返回 None。

    支持**递归解包**：实测存在双层包裹（{"content":"{\\"content\\":\\"...\\"}"}），
    即写入方把「已是 JSON 串的内容」又整体包了一层。因此逐层剥离，
    直到取到像 markdown 的正文为止（最多 max_depth 层，避免异常循环）。
    """
    current = raw
    for _ in range(max_depth):
        stripped = current.lstrip()
        if not stripped.startswith("{"):
            break
        unwrapped = _unwrap_once(current)
        if unwrapped is None:
            # 严格解析作为兜底（内容完全合法时更可靠）
            try:
                obj = json.loads(current)
            except (json.JSONDecodeError, ValueError):
                return None
            if not isinstance(obj, dict):
                return None
            content = obj.get("content")
            if not isinstance(content, str) or not content.strip():
                return None
            unwrapped = content
        current = unwrapped

    # markdown 合理性校验：应以 frontmatter 分隔线或标题开头
    stripped = current.lstrip()
    if not (stripped.startswith("---") or stripped.startswith("#")):
        return None
    return current


def iter_markdown_files(vault: Path):
    def visible(p):
        if p.name.startswith(".") or p.name in SKIP_DIRS or p.relative_to(vault).as_posix() in SKIP_DIRS:
            return False
        info = p.lstat()
        return not stat.S_ISLNK(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & 0x400)
    for parent, dirs, files in os.walk(vault, followlinks=False):
        folder = Path(parent)
        dirs[:] = [d for d in dirs if visible(folder / d)]
        for name in files:
            if name.lower().endswith(".md") and visible(folder / name):
                yield folder / name


def scan(vault: Path) -> list[tuple[Path, str]]:
    """返回 [(文件, 原因)] 列表。"""
    hits: list[tuple[Path, str]] = []
    if not vault.exists():
        print(f"[ERROR] vault 不存在: {vault}", file=sys.stderr)
        return hits
    for path in iter_markdown_files(vault):
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:  # 读不出来也报出来
            hits.append((path, f"读取失败: {exc}"))
            continue
        if looks_polluted(raw):
            reason = "JSON 包裹（首字符 {）" if raw.lstrip().startswith('{"content"') else "单行无真实换行（含字面量 \\n）"
            hits.append((path, reason))
    return hits


def restore(path: Path, vault: Path) -> tuple[bool, str]:
    """还原单个文件。返回 (是否成功, 说明)。"""
    raw = path.read_text(encoding="utf-8")
    markdown = extract_markdown(raw)
    if markdown is None or looks_polluted(markdown):
        return False, "无法自动解析（JSON 结构异常或内容不像 markdown）"

    # 备份
    rel = path.relative_to(vault)
    backup_dir = BACKUP_ROOT / datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_file = backup_dir / rel
    backup_file.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, backup_file)

    # 写回：UTF-8 无 BOM、LF 换行（与 vault 既有规范一致）
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(markdown)
    return True, f"已还原（备份：{backup_file}）"


def main() -> int:
    parser = argparse.ArgumentParser(description="vault 完整性巡检与污染还原")
    parser.add_argument("--fix", action="store_true", help="发现污染时自动还原")
    parser.add_argument("--vault", type=str, default=None, help="vault 根路径")
    args = parser.parse_args()

    auto = Path(__file__).resolve().parent
    sys.path.insert(0, str(auto / "tools"))
    ws = auto.parent
    config = ws / ".codebuddy/kb-config.json"
    if (auto / "tools/kb_config.py").is_file():
        from kb_config import config_path, load
        config = config_path()
        if config.exists() or not args.vault:
            cfg = load(config)
            mode = (cfg.get("retrieval") or {}).get("mode")
            if mode not in ("wiki", "index"):
                print("检索方式未确认，停止巡检。", file=sys.stderr)
                return 4
    vault = Path(args.vault).resolve() if args.vault else default_vault_path()
    print(f"vault: {vault}")
    if not vault.is_dir():
        print("知识库目录不存在，停止巡检。", file=sys.stderr)
        return 4

    hits = scan(vault)
    if not hits:
        print("OK: 未发现 JSON 包裹污染")
        return 0

    print(f"\n发现 {len(hits)} 个被污染文件：")
    for path, reason in hits:
        print(f"  - {path.relative_to(vault)}  ({reason})")

    if not args.fix:
        print("\n提示：加 --fix 可自动还原")
        return 2

    print("\n开始还原：")
    failed = 0
    for path, _ in hits:
        try:
            ok, msg = restore(path, vault)
        except Exception as exc:  # noqa: BLE001 - 单文件失败不影响其余
            ok, msg = False, f"还原异常: {exc}"
        status = "OK " if ok else "FAIL"
        print(f"  [{status}] {path.relative_to(vault)} - {msg}")
        if not ok:
            failed += 1

    # 还原后复检
    remain = scan(vault)
    if remain:
        print(f"\n复检：仍有 {len(remain)} 个文件异常，需人工处理")
        for path, reason in remain:
            print(f"  - {path.relative_to(vault)} ({reason})")
        return 4
    print(f"\n复检通过：vault 已全部恢复为合法 markdown（失败 {failed} 个）")
    return 3 if failed == 0 else 4


if __name__ == "__main__":
    sys.exit(main())
