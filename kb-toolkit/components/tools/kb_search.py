#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb_search.py — 知识库检索入口。按配置选择 Wiki 或 SQLite 全文索引。

设计要点
--------
1. 检索单元是「块（chunk）」而不是「文件」：按 markdown 标题切块，命中直接给
   路径 + 面包屑 + 行号 + 原文片段，Agent 不需要为了一个字段去扫多篇 md。
2. 中文用 bigram 预分词后写入 SQLite FTS5（unicode61 + tokenchars '_'），
   标识符（{{TABLE_NAME}} / ACC_ID）整体保留为单个 token，符号查询零歧义。
3. 只有 index 模式维护本地全文索引。独立使用时 --vault 默认按 Wiki 查找，显式给出 --index 或 build 才建立索引。

子命令
------
  build            构建 / 增量刷新索引
  search <query>   块级检索，返回命中块与原文片段
  show <path>      按路径 + 行区间输出原文
  list [prefix]    按路径前缀列出笔记
  stats            索引概况
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path, PureWindowsPath
from unicodedata import normalize

from kb_config import config_path, load, workspace_root

try:
    import sqlite3
except ImportError:
    sqlite3 = None

SQLiteError = sqlite3.Error if sqlite3 else RuntimeError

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

DEFAULT_INDEX = workspace_root() / "_automation/state/kb-index/index.db"

# 默认检索排除区（与 00-索引/工作空间上下文.md 硬规则第 2 条一致）
EXCLUDED_PREFIXES = (
    "01-工作台/日记/",
    "01-工作台/知识库审核/",
    "01-工作台/暂缓/",
    "01-工作台/已终结/",
    "90-独立项目/",
)
EXCLUDED_FILES = ("01-工作台/自动化任务日志.md",)

# ---------------------------------------------------------------- 分词

RE_TOKEN = re.compile(r"(?P<han>[\u3400-\u4dbf\u4e00-\u9fff]+)|[A-Za-z_][A-Za-z0-9_]*|\d+(?:\.\d+)*")


def tokenize(text: str) -> list[str]:
    """保留原文中的词序，混合中文、标识符和数字的短语才能按相邻关系命中。"""
    out = []
    for m in RE_TOKEN.finditer(normalize("NFC", text)):
        s = m.group(0)
        if not m.lastgroup or len(s) == 1:
            out.append(s.lower())
        else:
            out.extend(s[i:i + 2] for i in range(len(s) - 1))
    return out


# ---------------------------------------------------------------- 分块

RE_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
MAX_BLOCK_CHARS = 1800


def parse_frontmatter(lines: list[str]) -> tuple[dict, int]:
    """返回 (frontmatter dict, 正文起始行号 index)。"""
    if not lines or lines[0].strip() != "---":
        return {}, 0
    for i in range(1, min(len(lines), 60)):
        if lines[i].strip() == "---":
            raw = "\n".join(lines[1:i])
            data = {}
            try:
                import yaml  # 可选依赖

                data = yaml.safe_load(raw) or {}
                if not isinstance(data, dict):
                    data = {}
            except Exception:
                list_key = None
                for ln in raw.splitlines():
                    if list_key and ln.strip().startswith("- "):
                        data[list_key].append(ln.strip()[2:].strip().strip("'\""))
                    elif ":" in ln and ln[:1].isalpha():
                        k, _, v = ln.partition(":")
                        list_key = k.strip() if k.strip() == "tags" and not v.strip() else None
                        data[k.strip()] = [] if list_key else v.strip().strip("'\"")
            return data, i + 1
    return {}, 0


def _tags(value):
    if isinstance(value, str):
        value = value.strip().strip("[]").split(",")
    if not isinstance(value, (list, tuple)):
        return []
    return [str(t).strip().strip("'\"") for t in value if str(t).strip()]


def split_blocks(lines: list[str], offset: int) -> list[dict]:
    """按标题切块；超大块按空行二次切分。返回块列表。"""
    blocks: list[dict] = []
    stack: list[tuple[int, str]] = []
    cur_head: str | None = None
    cur_stack: list[str] = []
    cur: list[tuple[int, str]] = []

    def flush():
        nonlocal cur
        if not cur:
            return
        text = "\n".join(t for _, t in cur)
        if text.strip():
            blocks.append(
                {
                    "heading": cur_head,
                    "breadcrumb": " > ".join(cur_stack) if cur_stack else "",
                    "start": cur[0][0],
                    "end": cur[-1][0],
                    "lines": list(cur),
                    "text": text,
                }
            )
        cur = []

    for idx in range(offset, len(lines)):
        raw = lines[idx]
        m = RE_HEADING.match(raw)
        if m:
            flush()
            level = len(m.group(1))
            title = m.group(2).strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, title))
            cur_head = title
            cur_stack = [t for _, t in stack]
            cur = [(idx + 1, raw)]
        else:
            cur.append((idx + 1, raw))
    flush()

    # 超长块按空行二次切分
    out: list[dict] = []
    for b in blocks:
        if len(b["text"]) <= MAX_BLOCK_CHARS:
            out.append(b)
            continue
        buf: list[tuple[int, str]] = []
        size = 0
        for item in b["lines"]:
            if size > MAX_BLOCK_CHARS and not item[1].strip():
                out.append(_mk_block(b, buf))
                buf, size = [], 0
            buf.append(item)
            size += len(item[1]) + 1
        if buf:
            out.append(_mk_block(b, buf))
    return out


def _mk_block(b: dict, buf: list[tuple[int, str]]) -> dict:
    return {
        "heading": b["heading"],
        "breadcrumb": b["breadcrumb"],
        "start": buf[0][0],
        "end": buf[-1][0],
        "lines": list(buf),
        "text": "\n".join(t for _, t in buf),
    }


def summarize(text: str, limit: int = 140) -> str:
    for ln in text.splitlines():
        s = ln.strip().lstrip("#> ").strip()
        if s and not s.startswith("|") and not s.startswith("```"):
            return s[:limit]
    return text.strip()[:limit]


# ---------------------------------------------------------------- 存储

SCHEMA_VERSION = "5"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS chunks(
  id INTEGER PRIMARY KEY,
  path TEXT, path_nfc TEXT, h1 TEXT, breadcrumb TEXT, kind TEXT, state TEXT, tags TEXT,
  project TEXT, start_line INTEGER, end_line INTEGER,
  summary TEXT, tok TEXT, mtime REAL, size INTEGER);
CREATE INDEX IF NOT EXISTS idx_chunks_path ON chunks(path);
CREATE INDEX IF NOT EXISTS idx_chunks_kind ON chunks(kind);
CREATE INDEX IF NOT EXISTS idx_chunks_project ON chunks(project);
CREATE TABLE IF NOT EXISTS files(path TEXT PRIMARY KEY, mtime INTEGER, size INTEGER, identity TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
  title, tok,
  tokenize="unicode61 tokenchars '_'");
"""


def index_metadata(conn: sqlite3.Connection) -> dict:
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone():
        return {}
    return dict(conn.execute("SELECT k, v FROM meta"))


def init_schema(conn: sqlite3.Connection, vault: Path, full: bool) -> None:
    """索引只能对应一个库。换库或升级时在当前事务中重建。"""
    conn.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
    meta = index_metadata(conn)
    if not full and meta.get("schema_version") == SCHEMA_VERSION and meta.get("vault") == str(vault):
        return
    for table in ("fts", "chunks", "files"):
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    for statement in SCHEMA.split(";"):
        if statement.strip():
            conn.execute(statement)
    conn.executemany(
        "INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)",
        (("schema_version", SCHEMA_VERSION), ("vault", str(vault))),
    )


def connect(index: Path) -> sqlite3.Connection:
    if sqlite3 is None:
        raise ValueError("此 Python 缺少 SQLite 模块。请使用带 SQLite FTS5 的 Python，或选择 Wiki")
    conn = sqlite3.connect(str(index), timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def probe_sqlite() -> str:
    if sqlite3 is None:
        raise ValueError("当前 Python 未提供 sqlite3。请更新或更换为带 SQLite FTS5 的 Python，或选择 Wiki")
    version = sqlite3.sqlite_version
    try:
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("CREATE VIRTUAL TABLE probe USING fts5(value, tokenize=\"unicode61 tokenchars '_'\")")
            conn.execute("INSERT INTO probe VALUES (?)", ("KB_PROBE",))
            if conn.execute("SELECT 1 FROM probe WHERE probe MATCH 'KB_PROBE'").fetchone() is None:
                raise ValueError("FTS5 检索探测未命中")
    except (SQLiteError, ValueError) as exc:
        raise ValueError(f"当前 Python 的 SQLite {version} 未通过 FTS5 检测。"
                         "请更新或更换为带 SQLite FTS5 的 Python，或选择 Wiki") from exc
    return version


def rel_path(vault: Path, p: Path) -> str:
    return p.relative_to(vault).as_posix()


def _path_key(value) -> str:
    """macOS 文件名可能以分解形式返回。比较用 NFC，打开文件仍用磁盘上的原名。"""
    return normalize("NFC", str(value).replace("\\", "/"))


def _note_file(vault: Path, path: str) -> Path:
    """定向读、片段回源都只允许库内相对路径，包括遇到目录联接时。"""
    value = str(path).replace("\\", "/")
    if not value or value.startswith("/") or PureWindowsPath(value).drive or ".." in value.split("/"):
        raise ValueError("请使用库内相对路径")
    p = vault / value
    if not p.resolve().is_relative_to(vault.resolve()):
        raise ValueError("笔记路径指向知识库外")
    return p


def index_exclusions(dirs=None, settings=None):
    """默认排除区 = 固定清单 + 目录映射；可用 retrieval.index.exclude / allow 覆盖。

    allow 接受完整目录或单个 Markdown 文件，避免放行同名前缀的其他项目。
    """
    dirs = dirs or {}
    settings = settings if isinstance(settings, dict) else {}
    if isinstance(settings.get("exclude"), list):
        prefixes = [str(p).replace("\\", "/") for p in settings["exclude"] if str(p).strip()]
        files = []
    else:
        prefixes, files = list(EXCLUDED_PREFIXES), list(EXCLUDED_FILES)
        workbench = dirs.get("workbench")
        sandbox = dirs.get("sandbox")
        if workbench and workbench != "01-工作台":
            prefixes.extend(p.replace("01-工作台", workbench, 1) for p in EXCLUDED_PREFIXES if p.startswith("01-工作台/"))
            files.append(f"{workbench}/自动化任务日志.md")
        if sandbox and sandbox != "90-独立项目":
            prefixes.append(f"{sandbox}/")
    files.extend(str(f) for f in (settings.get("excludeFiles") or []) if str(f).strip())
    allow = []
    for p in settings.get("allow") or []:
        key = _path_key(p).strip().rstrip("/")
        if key:
            allow.append(key if key.lower().endswith(".md") else key + "/")
    return tuple(map(_path_key, prefixes)), tuple(map(_path_key, files)), tuple(allow)


def _is_allowed(rel: str, allow) -> bool:
    return any(rel.startswith(p) if p.endswith("/") else rel == p for p in allow)


# ---------------------------------------------------------------- build

def markdown_files(vault, include_excluded, dirs, settings=None):
    prefixes, excluded_files, allow = index_exclusions(dirs, settings)
    # 不遍历隐藏目录、符号链接或 Windows 目录联接。即使显式检索冷区，
    # 草稿、版本历史、应用配置和回收站也不会混入正式笔记。
    root = vault.resolve()
    for current, folders, names in os.walk(vault, followlinks=False):
        parent = Path(current)
        folders[:] = [d for d in folders if not d.startswith(".")
                      and not (parent.name == "项目记忆" and d in ("_待确认", "_历史版本"))
                      and not (parent / d).is_symlink()
                      and (parent / d).resolve() == root / (parent / d).relative_to(vault)]
        for name in names:
            if name.startswith(".") or not name.lower().endswith(".md"):
                continue
            file = parent / name
            if file.is_symlink() or not file.is_file():
                continue
            rel = rel_path(vault, file)
            key = _path_key(rel)
            excluded = key in excluded_files or key.startswith(prefixes)
            if include_excluded or not excluded or _is_allowed(key, allow):
                yield rel, file


def update_index(conn, vault, include_excluded, dirs, settings=None):
    files = dict(sorted(markdown_files(vault, include_excluded, dirs, settings)))
    known = {r["path"]: (r["mtime"], r["size"], r["identity"])
             for r in conn.execute("SELECT path,mtime,size,identity FROM files")}
    removed = known.keys() - files.keys()
    for rel in removed:
        remove_note(conn, rel)

    added = updated = skipped = 0
    for rel, f in files.items():
        try:
            st = f.stat()
            # 原子替换和同步工具可能保留旧 mtime 及长度，但文件身份已经改变。
            identity = f"{st.st_dev}:{st.st_ino}:{st.st_ctime_ns}"
            if known.get(rel) == (st.st_mtime_ns, st.st_size, identity):
                skipped += 1
                continue
            text = f.read_text(encoding="utf-8-sig")
        except (OSError, UnicodeError) as e:
            print(f"  ! 跳过 {rel}: {e}", file=sys.stderr)
            remove_note(conn, rel)
            continue
        lines = text.splitlines()
        fm, body_at = parse_frontmatter(lines)
        description = wiki_description(fm, lines[1:body_at - 1])
        blocks = split_blocks(lines, body_at)
        if not blocks and (fm.get("title") or description):
            blocks = [{"heading": "", "breadcrumb": "", "start": 1, "end": body_at, "text": ""}]
        h1 = ""
        for block_index, b in enumerate(blocks):
            if b["heading"] and b["breadcrumb"].count(" > ") == 0:
                h1 = b["heading"]
                break
        if not h1:
            h1 = str(fm.get("title") or f.stem)

        remove_note(conn, rel)

        for b in blocks:
            tags = " ".join(_tags(fm.get("tags")))
            kind = str(fm.get("kind") or "")
            state = str(fm.get("state") or "")
            project = normalize("NFC", str(fm.get("project") or ""))
            raw = b["text"]
            # 文件名、标题与作者描述只在首块索引一次，其余块保留标题与正文命中。
            tok_src = f"{h1} {b['breadcrumb']} {raw}"
            summary = summarize(raw)
            if block_index == 0:
                tok_src += f" {f.stem} {fm.get('title') or ''} {description}"
                summary = summarize(description) if description else summary
            toks = tokenize(tok_src)
            cur = conn.execute(
                "INSERT INTO chunks(path,path_nfc,h1,breadcrumb,kind,state,tags,project,start_line,end_line,"
                "summary,tok,mtime,size) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    rel, _path_key(rel), h1, b["breadcrumb"], kind, state, tags, project,
                    b["start"], b["end"], summary, " ".join(toks),
                    st.st_mtime, st.st_size,
                ),
            )
            cid = cur.lastrowid
            conn.execute(
                "INSERT INTO fts(rowid,title,tok) VALUES(?,?,?)",
                (cid, h1, " ".join(toks)),
            )
        conn.execute(
            "INSERT INTO files(path,mtime,size,identity) VALUES(?,?,?,?)", (rel, st.st_mtime_ns, st.st_size, identity)
        )
        if rel in known:
            updated += 1
        else:
            added += 1
    return added, updated, len(removed), skipped


def remove_note(conn, rel):
    conn.execute("DELETE FROM fts WHERE rowid IN (SELECT id FROM chunks WHERE path=?)", (rel,))
    conn.execute("DELETE FROM chunks WHERE path=?", (rel,))
    conn.execute("DELETE FROM files WHERE path=?", (rel,))


def write_index(vault, index, full, include_excluded, dirs, settings=None):
    with closing(connect(index)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        init_schema(conn, vault, full)
        counts = update_index(conn, vault, include_excluded, dirs, settings)
        total = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    return (*counts, total)


def build_index(vault: Path, index: Path, *, full=False, include_excluded=False, dirs=None, settings=None):
    if sqlite3 is None:
        raise ValueError("此 Python 缺少 SQLite 模块。请使用带 SQLite FTS5 的 Python，或选择 Wiki")
    if not vault.is_dir():
        raise ValueError(f"知识库目录不存在：{vault}")
    index.parent.mkdir(parents=True, exist_ok=True)
    try:
        return write_index(vault, index, full, include_excluded, dirs, settings)
    except sqlite3.OperationalError as exc:
        if "no such module: fts5" in str(exc):
            raise ValueError("当前 Python 的 SQLite 未启用 FTS5，请选择带 FTS5 的 Python") from exc
        if "unrecognized option" not in str(exc) or "contentless_delete" not in str(exc):
            raise
        with closing(connect(index)) as conn:
            if index_metadata(conn).get("schema_version") != "2":
                raise
        # 较旧的 SQLite 无法 DROP v2 的 FTS 表。先生成新索引，再替换派生文件。
        with tempfile.TemporaryDirectory(prefix="kb-index-", dir=index.parent) as tmp_dir:
            replacement = Path(tmp_dir) / "index.db"
            counts = write_index(vault, replacement, True, include_excluded, dirs, settings)
            replacement.replace(index)
        return counts


def cmd_build(args) -> int:
    t0 = time.time()
    vault, index = args.vault, args.index
    added, updated, removed, skipped, total = build_index(
        vault, index, full=args.full, include_excluded=args.include_excluded, dirs=args.dirs,
        settings=getattr(args, "settings", None),
    )
    print(f"索引完成：新增 {added} 篇 / 更新 {updated} 篇 / 删除 {removed} 篇 / 未变跳过 {skipped} 篇")
    print(f"块总数 {total} · 耗时 {time.time() - t0:.1f}s · 索引文件 {index}")
    print(f"大小 {index.stat().st_size / 1024 / 1024:.1f} MB")
    return 0


def open_index(args, *, refresh=False):
    if refresh and args.build_on_demand:
        build_index(args.vault, args.index, include_excluded=args.include_excluded, dirs=args.dirs,
                    settings=getattr(args, "settings", None))
    if not args.index.is_file():
        raise ValueError(f"索引不存在：{args.index}。请先执行 kb_search.py build")
    conn = connect(args.index)
    try:
        conn.execute("BEGIN")
        meta = index_metadata(conn)
        if meta.get("schema_version") != SCHEMA_VERSION or meta.get("vault") != str(args.vault):
            raise ValueError("索引版本或知识库路径已变更，请先执行 kb_search.py build")
    except Exception:
        conn.close()
        raise
    return conn


def verify_index(index: Path, note: str, query: str) -> bool:
    """核对指定笔记是否含有短语。调用方在写入后先调用 build_index 刷新。"""
    tokens = tokenize(query)
    if not tokens or not index.is_file():
        return False
    with closing(connect(index)) as conn:
        if len(tokens) == 1 and re.fullmatch(r"[\u3400-\u4dbf\u4e00-\u9fff]", tokens[0]):
            return conn.execute("SELECT 1 FROM chunks WHERE path_nfc=? AND instr(tok, ?) > 0",
                                (_path_key(note), tokens[0])).fetchone() is not None
        return conn.execute(
            "SELECT 1 FROM fts JOIN chunks c ON c.id=fts.rowid WHERE fts MATCH ? AND c.path_nfc=?",
            ('"' + ' '.join(tokens) + '"', _path_key(note)),
        ).fetchone() is not None


# ---------------------------------------------------------------- search

def build_where(args) -> tuple[str, list]:
    sql_where = ["1=1"]
    params: list = []
    if not getattr(args, "include_excluded", False):
        prefixes, files, allow = index_exclusions(getattr(args, "dirs", None), getattr(args, "settings", None))
        allow_clause = " OR ".join("instr(c.path_nfc, ?) = 1" if p.endswith("/") else "c.path_nfc = ?"
                                   for p in allow)
        for pre in prefixes:
            if allow:
                sql_where.append(f"(instr(c.path_nfc, ?) <> 1 OR {allow_clause})")
                params.append(pre)
                params.extend(allow)
            else:
                sql_where.append("instr(c.path_nfc, ?) <> 1")
                params.append(pre)
        for ex in files:
            if allow:
                sql_where.append(f"(c.path_nfc <> ? OR {allow_clause})")
                params.append(ex)
                params.extend(allow)
            else:
                sql_where.append("c.path_nfc <> ?")
                params.append(ex)
    if getattr(args, "path", None):
        sql_where.append("instr(c.path_nfc, ?) = 1")
        params.append(_path_key(args.path))
    if getattr(args, "project", None):
        sql_where.append("c.project = ?")
        params.append(normalize("NFC", str(args.project)))
    if getattr(args, "kind", None):
        sql_where.append("c.kind = ?")
        params.append(args.kind)
    if getattr(args, "state", None):
        sql_where.append("c.state = ?")
        params.append(args.state)
    if getattr(args, "tag", None):
        # 精确匹配单个 tag（tags 列以空格分隔存储），避免 LIKE 子串假阳性
        sql_where.append("instr(' ' || COALESCE(c.tags, '') || ' ', ?) > 0")
        params.append(" " + str(args.tag) + " ")
    return " AND ".join(sql_where), params


def parse_symbols(args) -> list:
    out: list[str] = []
    for item in (getattr(args, "symbols", None) or []):
        for part in str(item).split(","):
            part = part.strip()
            if part and part not in out:
                out.append(part)
    return out


def _chunk_text(vault: Path, path: str, start: int, end: int) -> str:
    try:
        lines = _note_file(vault, path).read_text(encoding="utf-8-sig").splitlines()
    except (OSError, ValueError):
        return ""
    return "\n".join(lines[max(0, start - 1): min(end, len(lines))])


def _has_symbol(text: str, symbol: str) -> bool:
    return re.search(r"(?<![A-Za-z0-9_])" + re.escape(symbol) + r"(?![A-Za-z0-9_])", text) is not None


def _symbol_match_expr(symbol: str) -> str:
    """FTS 候选表达式：标识符整体成 token，中文按 bigram 短语（与 tokenize 一致）。"""
    toks = tokenize(symbol) or [symbol.lower()]
    return '"' + " ".join(t.replace('"', '""') for t in toks) + '"'


def read_snippet(vault: Path, path: str, start: int, end: int, terms: list[str], max_chars: int) -> tuple[str, int]:
    """回源读取命中块片段：定位含关键词的行，返回片段与命中行号。"""
    # DB 里统一存 POSIX 风格相对路径（as_posix），两种平台都用 / 还原
    try:
        lines = _note_file(vault, path).read_text(encoding="utf-8-sig").splitlines()
    except (OSError, ValueError):
        return "", 0
    seg = lines[max(0, start - 1): min(end, len(lines))]
    hit = None
    # 先定位完整词，再回退到检索实际用到的 bigram，避免返回不含匹配内容的前八行。
    folded = [ln.casefold() for ln in seg]
    needles = [t.casefold() for t in terms if t]
    for candidates in (needles, list(dict.fromkeys(tokenize(" ".join(terms))))):
        if not candidates:
            continue
        counts = [sum(t in ln for t in candidates) for ln in folded]
        if any(counts):
            hit = counts.index(max(counts))
            break
    if hit is None:
        out = seg[:8]
        hit_line = start
    else:
        left = max(0, hit - 2)
        out = seg[left: min(len(seg), hit + 5)]
        hit_line = start + hit
    text = "\n".join(out)
    if len(text) > max_chars:
        at = 0
        if hit is not None:
            pos = min(folded[hit].find(t) for t in candidates if t in folded[hit])
            at = sum(len(ln) + 1 for ln in seg[left:hit]) + pos
        first = max(0, min(len(text) - max_chars, at - max_chars // 3))
        text = ("…" if first else "") + text[first:first + max_chars] + "\n…（截断，用 `show` 取完整行区间）"
    return text, hit_line


def route_first(rows, query):
    """简短主题词给同一主题的概览与导航各一块，其余保留 BM25 顺序。"""
    term = _path_key(query).casefold()
    candidates = []
    for n, row in enumerate(rows[:120]):
        if row["state"] not in ("", "生效"):
            continue
        rel = _path_key(row["path"])
        name = re.sub(r"^\d+[. _-]+", "", Path(rel).stem.casefold())
        topic = re.sub(r"[ _-]*(?:总览|概览|索引|总述|概述|入口|导航|overview|index)$", "", name)
        if topic == name or not topic.startswith(term):
            continue
        # 与主题精确相同的总览优先。相同前缀看主题长度、目录层次和原排名。
        candidates.append((len(topic) - len(term), rel.count("/"), n, topic, Path(rel).parent,
                           name.endswith(("索引", "导航", "入口", "index"))))
    if not candidates:
        return rows
    # 同目录的概览回答“是什么”，索引回答“从哪里继续”。每类保留一条，避免同页挤占前排。
    best = min(candidates)
    selected = {}
    for _, _, i, topic, parent, is_index in candidates:
        if (topic, parent) == best[3:5]:
            selected.setdefault(is_index, i)
    order = [selected[k] for k in sorted(selected)]
    return [rows[i] for i in order] + [r for i, r in enumerate(rows) if i not in order]


def print_search_json(rows, budget):
    # 按最终序列化后的 UTF-8 字节计费。预算过小时给出明确错误，避免伪装成未命中。
    if not budget:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    parts, used = [], 2
    for row in rows:
        piece = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
        size = len(piece.encode("utf-8")) + int(bool(parts))
        if used + size > budget:
            if not parts:
                raise ValueError(f"首条结果超出字节预算，至少需要 {size + 2} 字节。请调高 --max-bytes 或缩短 --max-chars")
            break
        parts.append(piece)
        used += size
    if budget < 2:
        raise ValueError("JSON 数组至少需要 2 字节")
    sys.stdout.write("[" + ",".join(parts) + "]")
    return 0


def cmd_search(args) -> int:
    if args.mode == "wiki":
        return cmd_wiki_search(args)
    index = args.index
    symbols = parse_symbols(args)
    query = (args.query or "").strip()
    toks = tokenize(query)
    if not args.phrase:
        toks = list(dict.fromkeys(toks))
    if not toks and not symbols:
        print("查询无法分词（需含中文或标识符），或请给出 --symbols", file=sys.stderr)
        return 2

    where, params = build_where(args)
    if len(toks) == 1 and re.fullmatch(r"[\u3400-\u4dbf\u4e00-\u9fff]", toks[0]):
        # 单字也能在多字中文词中命中，不改变普通 bigram 的 BM25 权重。
        where += " AND instr(c.tok, ?) > 0"
        params.append(toks.pop())
    if symbols:
        for sym in symbols:
            where += " AND c.id IN (SELECT rowid FROM fts WHERE fts MATCH ?)"
            params.append(_symbol_match_expr(sym))

    limit = max(0, args.k)
    offset = max(0, getattr(args, "offset", 0) or 0)
    use_route = (getattr(args, "rank", "auto") == "auto" and not symbols and not args.phrase
                 and bool(re.fullmatch(r"[\u3400-\u9fff]{2,8}|[A-Za-z]{3,16}", query)))
    if symbols:
        fetch_limit, fetch_offset = (max(64, (limit + offset) * 4) if toks else 100000), 0
    else:
        fetch_limit, fetch_offset = (max(120, limit + offset), 0) if use_route else (limit, offset)

    with closing(open_index(args, refresh=True)) as conn:
        if toks:
            if args.phrase:
                match = '"' + " ".join(toks) + '"'
            else:
                match = " OR ".join('"' + t.replace('"', '""') + '"' for t in toks)
            sql = (
                "SELECT c.id, c.path, c.h1, c.breadcrumb, c.kind, c.state, c.tags, c.project, "
                "       c.start_line, c.end_line, c.summary, "
                "       bm25(fts, 1.0, 0.7) AS score "
                "FROM fts JOIN chunks c ON c.id = fts.rowid "
                f"WHERE fts MATCH ? AND {where} "
                "ORDER BY score, c.path, c.start_line LIMIT ? OFFSET ?"
            )
            rows = conn.execute(sql, [match] + params + [fetch_limit, fetch_offset]).fetchall()
        else:
            sql = (
                "SELECT c.id, c.path, c.h1, c.breadcrumb, c.kind, c.state, c.tags, c.project, "
                "       c.start_line, c.end_line, c.summary, 0.0 AS score "
                "FROM chunks c "
                f"WHERE {where} "
                "ORDER BY c.path, c.start_line LIMIT ? OFFSET ?"
            )
            rows = conn.execute(sql, params + [fetch_limit, fetch_offset]).fetchall()

    vault = Path(args.vault)
    sym_scores: list[float] = []
    if symbols:
        ranked = []
        for r in rows:
            text = _chunk_text(vault, r["path"], r["start_line"], r["end_line"])
            if not all(_has_symbol(text, sym) for sym in symbols):
                continue
            score = 0.0
            for sym in symbols:
                pattern = r"(?<![A-Za-z0-9_])" + re.escape(sym) + r"(?![A-Za-z0-9_])"
                score += 2 * len(re.findall(pattern, text))
                if sym.lower() in r["path"].lower():
                    score += 20
            ranked.append((score, r))
        if not toks:
            ranked.sort(key=lambda item: (-item[0], item[1]["path"], item[1]["start_line"]))
        ranked = ranked[offset: offset + limit]
        sym_scores = [s for s, _ in ranked]
        rows = [r for _, r in ranked]
    else:
        rows = list(rows)
        if use_route:
            rows = route_first(rows, query)[offset:offset+limit]

    terms = [t for t in query.split() if t] + symbols
    budget = int(getattr(args, "max_bytes", 0) or 0)
    items = []
    used = 0
    truncated = False
    for idx_r, r in enumerate(rows):
        text, hit_line = read_snippet(vault, r["path"], r["start_line"], r["end_line"], terms, max(0, args.max_chars))
        if not hit_line:
            continue
        item = {
            "score": round(sym_scores[idx_r] if symbols else r["score"], 3),
            "path": r["path"],
            "breadcrumb": r["breadcrumb"],
            "kind": r["kind"],
            "state": r["state"],
            "tags": r["tags"],
            "project": r["project"],
            "lines": [r["start_line"], r["end_line"]],
            "hit_line": hit_line,
            "summary": r["summary"],
            "text": text,
        }
        size = len(json.dumps(item, ensure_ascii=False).encode("utf-8"))
        if items and budget and used + size > budget and not args.json:
            truncated = True
            break
        items.append(item)
        used += size

    if args.json:
        return print_search_json(items, budget)

    if not items:
        print(f"未命中：「{query}」（索引 {index}）")
        return 1
    header = f"## 命中 {len(items)} 条 · 查询「{query}」"
    if symbols:
        header += " · 符号 " + ", ".join(symbols)
    if offset:
        header += f" · offset={offset}"
    print(header)
    for i, it in enumerate(items, 1):
        print()
        print(f"### {i}. {it['path']}  （score {it['score']:.2f}）")
        if it["breadcrumb"]:
            print(f"- 位置：{it['breadcrumb']}  ·  行 {it['lines'][0]}-{it['lines'][1]}（命中 ~{it['hit_line']}）")
        meta = [f"kind={it['kind'] or '-'}", f"state={it['state'] or '-'}"]
        if it["tags"]:
            meta.append("tags=" + it["tags"])
        if it["project"]:
            meta.append("project=" + it["project"])
        print("- " + " · ".join(meta))
        print()
        print("```markdown")
        print(it["text"])
        print("```")
    if truncated:
        print()
        print(f"…（已达字节预算 {budget}，可加 --offset {offset + len(items)} 续取）")
    return 0


# ---------------------------------------------------------------- show / list / stats

def _heading_lines(lines: list[str], heading_path: list[str]):
    """按标题路径定位（如 'A > B'），返回 (start, end) 1-based 闭区间；未找到返回 None。"""
    stack: list[tuple[int, str]] = []
    target_start = None
    target_level = 0
    for idx, raw in enumerate(lines):
        m = RE_HEADING.match(raw)
        if not m:
            continue
        level = len(m.group(1))
        title = m.group(2).strip()
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        if target_start is not None and level <= target_level:
            return target_start, idx
        if target_start is None and [t for _, t in stack] == heading_path:
            target_start, target_level = idx + 1, level
    if target_start is not None:
        return target_start, len(lines)
    return None


def cmd_show(args) -> int:
    vault = Path(args.vault)
    p = _note_file(vault, args.path)
    if not p.exists():
        print(f"文件不存在：{p}", file=sys.stderr)
        return 2
    lines = p.read_text(encoding="utf-8-sig").splitlines()
    if getattr(args, "heading", None):
        path: list[str] = []
        for part in args.heading:
            path.extend(t.strip() for t in str(part).split(">") if t.strip())
        found = _heading_lines(lines, path)
        if not found:
            print(f"标题不存在：{' > '.join(path)}", file=sys.stderr)
            return 2
        start, end = found
    else:
        start = args.start or 1
        end = args.end or len(lines)
    for i in range(start - 1, min(end, len(lines))):
        print(f"{i + 1:>5} | {lines[i]}")
    return 0


def cmd_list(args) -> int:
    prefix = _path_key(args.prefix or "")
    if args.mode == "wiki":
        paths = [row["path"] for row in wiki_entries(args.vault, prefix, args.include_excluded, args.dirs,
                                                      getattr(args, "settings", None))
                 if wiki_filter(row, args)]
        for path in paths:
            print(path)
        print(f"\n共 {len(paths)} 篇")
        return 0
    with closing(open_index(args, refresh=True)) as conn:
        where, params = build_where(args)
        rows = conn.execute(
            "SELECT path, MAX(COALESCE(kind,'')) kind, MAX(COALESCE(state,'')) state, "
            "       MAX(COALESCE(tags,'')) tags, COUNT(*) n FROM chunks c "
            f"WHERE {where} AND (? = '' OR instr(c.path_nfc, ?) = 1) "
            "GROUP BY path ORDER BY path",
            params + [prefix, prefix],
        ).fetchall()
    for r in rows:
        print(f"{r['path']}  ·  {r['n']} 块  ·  {r['kind'] or '-'} / {r['state'] or '-'}  ·  {r['tags'] or '-'}")
    print(f"\n共 {len(rows)} 篇")
    return 0


def wiki_description(fm, frontmatter):
    for key in ("description", "summary"):
        value = fm.get(key)
        if not isinstance(value, str) or not value.strip():
            continue
        # 无 PyYAML 时，简单解析器只读到 YAML 多行标记。
        if re.fullmatch(r"[|>][+-]?[1-9]?", value):
            lines = iter(frontmatter)
            for line in lines:
                if line.startswith(key + ":"):
                    break
            parts = []
            for line in lines:
                if line and not line[0].isspace():
                    break
                parts.append(line.strip())
            value = " ".join(parts).strip()
        if value:
            return value
    return ""


def wiki_entries(vault, prefix, include_excluded, dirs, settings=None):
    """即时读取 Wiki 标题和作者描述，无数据库与正文检索。"""
    for rel, path in markdown_files(vault, include_excluded, dirs, settings):
        if not _path_key(rel).startswith(_path_key(prefix)):
            continue
        try:
            lines = path.read_text(encoding="utf-8-sig").splitlines()
        except (OSError, UnicodeError) as exc:
            print(f"  ! 跳过 {rel}: {exc}", file=sys.stderr)
            continue
        fm, start = parse_frontmatter(lines)
        headings = []
        fence = ""
        for line in lines[start:]:
            fence_match = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
            if fence:
                if fence_match and fence_match[1].startswith(fence) and not fence_match[2].strip():
                    fence = ""
                continue
            if fence_match:
                fence = fence_match[1]
                continue
            match = RE_HEADING.match(line)
            if match:
                headings.append(match[2])
        yield {
            "path": rel, "title": str(fm.get("title") or next(iter(headings), path.stem)),
            "description": wiki_description(fm, lines[1:start - 1]),
            "headings": headings, "filename": path.stem,
            "kind": str(fm.get("kind") or ""), "state": str(fm.get("state") or ""),
            "project": normalize("NFC", str(fm.get("project") or "")),
            "tags": fm.get("tags") or [],
        }


def wiki_filter(row, args):
    for field in ("kind", "state", "project"):
        term = getattr(args, field, None)
        if term and normalize("NFC", term) != row[field]:
            return False
    return not args.tag or args.tag in _tags(row["tags"])


def find_wiki(vault, query, prefix, include_excluded, dirs, *, phrase=False, settings=None):
    query = normalize("NFC", query)
    terms = [query.strip().casefold()] if phrase else query.casefold().split()
    if not terms or not any(terms):
        raise ValueError("请输入要查找的标题或描述")
    for row in wiki_entries(vault, prefix, include_excluded, dirs, settings):
        fields = [row["title"], row["filename"], row["description"], *row["headings"]]
        fields = [normalize("NFC", field).casefold() for field in fields]
        if all(any(term in field for field in fields) for term in terms):
            yield row


def cmd_wiki_search(args):
    if getattr(args, 'symbols', None) or getattr(args, 'rank', 'auto') != 'auto':
        raise ValueError('Wiki 只检索标题和描述，不支持 --symbols 或 --rank bm25。可用 find --must 核对已命中笔记。')
    prefix = _path_key(args.path or "")
    offset = max(0, getattr(args, "offset", 0))
    rows = [
        row for row in find_wiki(args.vault, args.query, prefix, args.include_excluded, args.dirs,
                                 phrase=args.phrase, settings=getattr(args, "settings", None))
        if wiki_filter(row, args)
    ]
    results = sorted(rows, key=lambda row: (
        args.query.casefold() not in row["title"].casefold(), row["path"]
    ))[offset:offset + max(0, args.k)]
    for row in results:
        row["description"] = row["description"][:max(0, args.max_chars)]
    if args.json:
        return print_search_json(results, args.max_bytes)
    if not results:
        print("Wiki 标题或描述未命中。可先浏览项目门面，或经确认切换全文检索。")
        return 1
    for row in results:
        print(f"- {row['title']} · {row['path']}")
        if row["description"]:
            print(f"  {row['description']}")
    return 0


def cmd_outline(args) -> int:
    """输出笔记的标题树 + 行号。"""
    vault = Path(args.vault)
    p = _note_file(vault, args.path)
    if not p.exists():
        print(f"文件不存在：{p}", file=sys.stderr)
        return 2
    lines = p.read_text(encoding="utf-8-sig").splitlines()
    fm, body_at = parse_frontmatter(lines)
    if args.frontmatter:
        print(json.dumps(fm, ensure_ascii=False, indent=2, default=str))
        return 0
    print(f"# {args.path}")
    if fm:
        meta = " · ".join(
            f"{k}={v}" for k, v in fm.items() if k in ("type", "kind", "state", "project", "tags", "created", "updated")
        )
        if meta:
            print(f"[frontmatter] {meta}")
    for i in range(body_at, len(lines)):
        m = RE_HEADING.match(lines[i])
        if m:
            level = len(m.group(1))
            if level <= args.max_level:
                print(f"{i + 1:>5} | {'  ' * (level - 1)}{lines[i].strip()}")
    return 0


def cmd_stats(args) -> int:
    index = args.index
    with closing(open_index(args)) as conn:
        n_files = conn.execute("SELECT COUNT(*) c FROM files").fetchone()["c"]
        n_chunks = conn.execute("SELECT COUNT(*) c FROM chunks").fetchone()["c"]
        print(f"索引文件：{index}（{index.stat().st_size / 1024 / 1024:.1f} MB）")
        print(f"笔记 {n_files} 篇 · 块 {n_chunks} 个")
        print("\n按分区：")
        for r in conn.execute(
            "SELECT substr(path,1,instr(path||'/','/')-1) top, COUNT(*) n FROM chunks GROUP BY top ORDER BY n DESC"
        ):
            print(f"  {r['top']:<14} {r['n']} 块")
    return 0


def cmd_facets(args) -> int:
    """分面统计：按 path / kind / state / tags 计数（tags 按笔记去重）。"""
    if args.mode == "wiki":
        print("Wiki 模式没有索引分面；可用 list / 搜索标题与描述", file=sys.stderr)
        return 2
    where, params = build_where(args)
    prefix = _path_key(getattr(args, "prefix", "") or "")
    if prefix:
        where += " AND instr(c.path_nfc, ?) = 1"
        params.append(prefix)
    dims = ["path", "kind", "state", "tags"] if args.dimension == "all" else [args.dimension]
    out: dict = {}
    with closing(open_index(args, refresh=True)) as conn:
        for dim in dims:
            if dim == "path":
                rows = conn.execute(
                    "SELECT CASE WHEN instr(c.path, '/') > 0 THEN substr(c.path, 1, instr(c.path, '/') - 1) ELSE '(根)' END k, "
                    f"COUNT(*) n FROM chunks c WHERE {where} GROUP BY k ORDER BY n DESC, k", params
                ).fetchall()
                out["path"] = {r["k"]: r["n"] for r in rows}
            elif dim in ("kind", "state"):
                rows = conn.execute(
                    f"SELECT COALESCE(NULLIF(c.{dim}, ''), '(空)') k, COUNT(*) n FROM chunks c WHERE {where} "
                    "GROUP BY k ORDER BY n DESC, k", params
                ).fetchall()
                out[dim] = {r["k"]: r["n"] for r in rows}
            else:
                rows = conn.execute(
                    f"SELECT DISTINCT c.path, c.tags FROM chunks c WHERE {where} ORDER BY c.path", params
                ).fetchall()
                counts: dict = {}
                for r in rows:
                    for t in str(r["tags"] or "").split():
                        counts[t] = counts.get(t, 0) + 1
                out["tags"] = dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        for dim, data in out.items():
            print(f"## {dim}")
            for k, n in data.items():
                print(f"  {k}: {n}")
    return 0


# ---------------------------------------------------------------- CLI

def main() -> int:
    ap = argparse.ArgumentParser(description="按已选择的 Wiki 或 SQLite 全文索引 通道检索")
    ap.add_argument("--config", help="配置路径（默认工作区配置）")
    ap.add_argument("--vault", help="覆盖 vault 根目录")
    ap.add_argument("--index", help="覆盖索引文件路径")
    sub = ap.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build", help="构建/增量刷新索引")
    b.add_argument("--full", action="store_true", help="全量重建")
    b.add_argument("--include-excluded", action="store_true", help="连默认排除区一起索引")
    b.set_defaults(func=cmd_build)

    s = sub.add_parser("search", help="块级检索")
    s.add_argument("query", nargs="?", default="", help="查询词；只给 --symbols 时可留空")
    s.add_argument("-k", type=int, default=8, help="返回条数")
    s.add_argument("--offset", type=int, default=0, help="跳过前 N 条（分页）")
    s.add_argument("--max-bytes", type=int, default=36000, help="本次结果整体字节预算（0=不限）")
    s.add_argument("--path", help="路径前缀过滤，限定目录请带末尾 /")
    s.add_argument("--project", help="精确匹配笔记元数据 project，可与 --path 叠加")
    s.add_argument("--kind", help="kind 精确过滤")
    s.add_argument("--state", help="state 精确过滤")
    s.add_argument("--tag", help="tag 精确匹配")
    s.add_argument("--symbols", action="append", default=[], help="精确符号（大小写敏感、词边界）；可重复或逗号分隔")
    s.add_argument("--rank", choices=["auto", "bm25"], default="auto", help="简短主题词优先给同主题总览和索引，bm25 保留原排序")
    s.add_argument("--phrase", action="store_true", help="短语匹配（相邻）而非 OR")
    s.add_argument("--include-excluded", action="store_true")
    s.add_argument("--max-chars", type=int, default=1200, help="每条正文截断字符数")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_search)

    sh = sub.add_parser("show", help="输出指定笔记的行区间 / 标题章节")
    sh.add_argument("path")
    sh.add_argument("--start", type=int)
    sh.add_argument("--end", type=int)
    sh.add_argument("--heading", action="append", help="按标题路径定位（如 '一级 > 二级'，可重复）")
    sh.set_defaults(func=cmd_show)

    ol = sub.add_parser("outline", help="输出笔记标题树 / frontmatter")
    ol.add_argument("path")
    ol.add_argument("--max-level", type=int, default=4)
    ol.add_argument("--frontmatter", action="store_true", help="只输出 frontmatter")
    ol.set_defaults(func=cmd_outline)

    li = sub.add_parser("list", help="按路径前缀列出笔记")
    li.add_argument("prefix", nargs="?")
    li.add_argument("--kind")
    li.add_argument("--project", help="精确匹配笔记元数据 project")
    li.add_argument("--state")
    li.add_argument("--tag")
    li.add_argument("--include-excluded", action="store_true")
    li.set_defaults(func=cmd_list)

    st = sub.add_parser("stats", help="索引概况")
    st.set_defaults(func=cmd_stats)

    fc = sub.add_parser("facets", help="分面统计（path / kind / state / tags）")
    fc.add_argument("prefix", nargs="?", default="")
    fc.add_argument("--dimension", choices=["all", "path", "kind", "state", "tags"], default="all")
    fc.add_argument("--kind")
    fc.add_argument("--project", help="精确匹配笔记元数据 project")
    fc.add_argument("--state")
    fc.add_argument("--tag")
    fc.add_argument("--include-excluded", action="store_true")
    fc.add_argument("--json", action="store_true")
    fc.set_defaults(func=cmd_facets, path=None)

    args = ap.parse_args()
    try:
        path = config_path(args.config)
        configured = bool(path.exists() or args.config or os.environ.get("KB_CONFIG") or not args.vault)
        cfg = load(path) if configured else {}
        if not isinstance(cfg, dict):
            raise ValueError("无法识别知识库配置，请核实后重试")
        if cfg.get("initialized") is False:
            raise ValueError("知识库尚未初始化，先核实目标库再检索")
        vault = args.vault or (cfg.get("vault") or {}).get("path")
        if not vault:
            raise ValueError("请先设置 vault.path 或传入 --vault")
        settings = (cfg.get("retrieval") or {}).get("index") or {}
        args.mode = ((cfg.get("retrieval") or {}).get("mode") if configured else
                     "index" if args.index or args.cmd == "build" else "wiki")
        if args.mode not in ("wiki", "index"):
            raise ValueError("请先在初始化时确认检索方式")
        args.vault = Path(vault).expanduser().resolve()
        args.index = Path(args.index or settings.get("db") or DEFAULT_INDEX).expanduser().resolve()
        args.build_on_demand = settings.get("buildOnDemand", True)
        args.settings = settings
        args.dirs = (cfg.get("vault") or {}).get("dirs")
        if args.mode == "wiki" and args.cmd in ("build", "stats", "facets"):
            raise ValueError("Wiki 直接查询 Markdown 标题和描述，无需创建或查看 SQLite 索引")
        return args.func(args)
    except (OSError, ValueError, SQLiteError) as exc:
        print(f"[ERR] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
