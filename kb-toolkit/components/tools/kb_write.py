#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb_write.py — 知识库写入引擎（预览 diff → plan_hash → 原子写 → 事务回执/回滚 → 回收站）

按操作清单（JSON）执行。写前复核，异常时只回滚本次修改过且未被他人更改的文件。
进程被强制终止或断电时，请用 journal.json 和 before/ 检查未完成事务。

操作清单格式（JSON 数组，或 {"operations": [...]}）：
  {"op":"create","path":"10-项目/X/新笔记.md","content":"---\n..."}
  {"op":"replace","path":"...","content":"全文","expected_hash":"<sha256 可选>"}
  {"op":"append","path":"...","content":"追加片段"}
  {"op":"replace_section","path":"...","heading":"H1 > H2","content":"新正文（不含标题行）"}
  {"op":"replace_lines","path":"...","start":10,"end":12,"content":"替换这几行"}
  {"op":"set_frontmatter","path":"...","key":"state","value":"生效"}
  {"op":"del_frontmatter","path":"...","key":"status"}
  {"op":"delete","path":"...","reason":"原因"}
  {"op":"move","path":"...","to":"新路径"}

命令：
  python kb_write.py plan  --ops ops.json            # 只预览（diff + plan_hash）
  python kb_write.py apply --ops ops.json --plan-hash <hash>   # 应用（需先 plan）
  python kb_write.py trash list
  python kb_write.py trash restore <txn_id>
  python kb_write.py receipts [--limit 10]

约束：只允许写 vault 内 .md 文件；禁止 .obsidian/.git 目录；所有路径相对 vault、用 `/`。
事务目录：<workspace>/_automation/state/kb-write/<txn_id>/（journal + 回执），
回收站：<workspace>/_automation/state/kb-trash/<txn_id>/<原相对路径>。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import difflib
import hashlib
import json
import os
import re
import secrets
import stat
import sys
import tempfile
import unicodedata
from contextlib import contextmanager
from pathlib import Path

try:
    from kb_config import config_path, load, workspace_root
except Exception:  # pragma: no cover
    def workspace_root() -> Path:
        return Path(__file__).resolve().parents[2]

    def config_path() -> Path:
        return workspace_root() / ".codebuddy" / "kb-config.json"

    def load(path: Path) -> dict:
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}


HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
ALLOWED_OPS = {"create", "replace", "append", "replace_section", "replace_lines",
               "set_frontmatter", "del_frontmatter", "delete", "move"}


class WriteError(Exception):
    pass


def now_iso() -> str:
    return _dt.datetime.now().astimezone().isoformat(timespec="seconds")


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_rel(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise WriteError("path 为空")
    rel = raw.replace("\\", "/")
    parts = rel.split("/")
    if any(not p or p.endswith((".", " ")) or re.search(r'[<>:"|?*\x00-\x1f]', p)
           or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", p.split(".")[0])
           for p in parts):
        raise WriteError("非法路径：%s" % raw)
    if any(p.casefold() in (".obsidian", ".git", ".kb-write.lock") for p in parts):
        raise WriteError("禁止写保留目录：%s" % raw)
    if not rel.endswith(".md"):
        raise WriteError("只允许写 .md 文件：%s" % raw)
    return rel


def unlinked_path(root: Path, rel: str) -> Path:
    """拒绝符号链接及 Windows 联接点，包括指向同库其他文件的链接。"""
    root = root.resolve()
    target = root
    for part in rel.split("/"):
        if part in ("", ".", "..") or ":" in part or "\\" in part:
            raise WriteError("非法路径：%s" % rel)
        target = target / part
        try:
            meta = target.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(meta.st_mode) or getattr(meta, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise WriteError("禁止通过链接写入：%s" % rel)
    if not target.resolve().is_relative_to(root):
        raise WriteError("路径越界：%s" % rel)
    return target


def safe_join(vault: Path, rel: str) -> Path:
    target = unlinked_path(vault, normalize_rel(rel))
    if target.exists() and not target.is_file():
        raise WriteError("目标不是普通文件：%s" % rel)
    return target


def read_bytes(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


def decode(data: bytes) -> str:
    return data.decode("utf-8-sig")


def encode(text: str, crlf: bool = False) -> bytes:
    if crlf:
        text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    return text.encode("utf-8")


def atomic_write(path: Path, data: bytes, *, create_only: bool = False, expected=...) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".kbw-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if create_only:
            if os.name == "nt":
                os.rename(tmp, path)  # Windows 上目标存在则失败
            else:
                os.link(tmp, path)    # POSIX 上原子创建，不覆盖同名文件
        else:
            if expected is not ... and read_bytes(path) != expected:
                raise WriteError("写入前文件已变化：%s" % path)
            os.replace(tmp, path)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def heading_range(lines: list[str], heading_path: list[str]):
    """返回 (标题行索引, 节结束行索引)（0-based，结束为下一同级/更高级标题或 EOF）。找不到返回 None。"""
    stack: list[tuple[int, str]] = []
    target_i = -1
    target_level = 0
    end = None
    fence = ""
    frontmatter = bool(lines and lines[0].strip() == "---")
    for i, raw in enumerate(lines):
        if frontmatter:
            if i and raw.strip() == "---":
                frontmatter = False
            continue
        if fence:
            if re.fullmatch(r" {0,3}%s{%d,}\s*" % (fence[0], len(fence)), raw):
                fence = ""
            continue
        marker = re.match(r"^ {0,3}(\x60{3,}|~{3,})", raw)
        if marker:
            fence = marker.group(1)
            continue
        m = HEADING_RE.match(raw.rstrip("\r\n"))
        if not m:
            continue
        level = len(m.group(1))
        title = m.group(2).strip()
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        if target_i >= 0 and end is None and level <= target_level:
            end = i
        if [t for _, t in stack] == heading_path:
            if target_i >= 0:
                raise WriteError("标题路径重复，请改用 replace_lines 并检查预览")
            target_i, target_level = i, level
    if target_i >= 0:
        return target_i, end if end is not None else len(lines)
    return None


def parse_heading_spec(spec) -> list[str]:
    if isinstance(spec, list):
        return [str(x).strip() for x in spec if str(x).strip()]
    text = str(spec)
    for sep in (" > ", " / ", ">"):
        if sep in text:
            return [x.strip() for x in text.split(sep) if x.strip()]
    return [text.strip()]


def delete_frontmatter_text(text: str, key: str) -> str:
    lines = text.splitlines(keepends=True)
    if lines and lines[0].strip() == "---":
        end = -1
        for i in range(1, min(400, len(lines))):
            if lines[i].strip() == "---":
                end = i
                break
        if end > 0:
            out = []
            removed = False
            for i, ln in enumerate(lines):
                if 1 <= i < end and re.match(r"^%s\s*:" % re.escape(key), ln):
                    removed = True
                    continue
                out.append(ln)
            if removed:
                return "".join(out)
    return text


def set_frontmatter_text(text: str, key: str, value: str) -> str:
    lines = text.splitlines(keepends=True)
    if lines and lines[0].strip() == "---":
        end = -1
        for i in range(1, min(400, len(lines))):
            if lines[i].strip() == "---":
                end = i
                break
        if end > 0:
            new_line = "%s: %s\n" % (key, value)
            found = False
            for i in range(1, end):
                if re.match(r"^%s\s*:" % re.escape(key), lines[i]):
                    lines[i] = new_line
                    found = True
                    break
            if not found:
                lines.insert(end, new_line)
            return "".join(lines)
    return "---\n%s: %s\n---\n" % (key, value) + text


def apply_op_to_bytes(op: dict, before: bytes | None) -> bytes | None:
    kind = op.get("op")
    if kind not in ALLOWED_OPS:
        raise WriteError("未知操作：%r" % kind)
    if kind == "create":
        if before is not None:
            raise WriteError("create 目标已存在（用 replace/append）：%s" % op.get("path"))
        content = op.get("content")
        if not isinstance(content, str):
            raise WriteError("create 需要 content")
        return content.encode("utf-8")
    if kind == "replace":
        if before is None:
            raise WriteError("replace 目标不存在：%s" % op.get("path"))
        content = op.get("content")
        if not isinstance(content, str):
            raise WriteError("replace 需要 content")
        crlf = b"\r\n" in before
        return encode(content, crlf)
    if kind == "append":
        if before is None:
            raise WriteError("append 目标不存在：%s" % op.get("path"))
        content = op.get("content")
        if not isinstance(content, str):
            raise WriteError("append 需要 content")
        crlf = b"\r\n" in before
        old = decode(before).replace("\r\n", "\n")
        add = content.replace("\r\n", "\n")
        if old and not old.endswith("\n"):
            old += "\n"
        return encode(old + add + ("" if (old + add).endswith("\n") else "\n"), crlf)
    if kind in ("replace_section", "replace_lines"):
        if before is None:
            raise WriteError("%s 目标不存在：%s" % (kind, op.get("path")))
        text = decode(before)
        crlf = "\r\n" in text
        lines = text.splitlines(keepends=True)
        content = op.get("content")
        if not isinstance(content, str):
            raise WriteError("%s 需要 content" % kind)
        new_block = content.replace("\r\n", "\n")
        if new_block and not new_block.endswith("\n"):
            new_block += "\n"
        if kind == "replace_section":
            if not op.get("heading"):
                raise WriteError("replace_section 需要 heading")
            hp = parse_heading_spec(op.get("heading"))
            rng = heading_range(lines, hp)
            if not rng:
                raise WriteError("标题不存在：%s（%s）" % (" > ".join(hp), op.get("path")))
            head_i, end_i = rng
            head_line = lines[head_i]
            if new_block and not head_line.endswith("\n"):
                head_line += "\n"
            if crlf:
                new_block = new_block.replace("\n", "\r\n")
                head_line = head_line.replace("\r\n", "\n").replace("\n", "\r\n")
            return encode("".join(lines[:head_i]) + head_line + new_block + "".join(lines[end_i:]), crlf)
        # replace_lines
        start = int(op.get("start") or 0)
        end = int(op.get("end") or start)
        if start < 1 or end < start or (end > len(lines) and start != end) or start > len(lines) + 1:
            raise WriteError("行区间非法：%s-%s" % (start, end))
        if start == len(lines) + 1 and lines and new_block and not lines[-1].endswith("\n"):
            new_block = "\n" + new_block
        if crlf:
            new_block = new_block.replace("\n", "\r\n")
        return encode("".join(lines[:start - 1]) + new_block + "".join(lines[end:]), crlf)
    if kind == "set_frontmatter":
        if before is None:
            raise WriteError("set_frontmatter 目标不存在：%s" % op.get("path"))
        key = str(op.get("key") or "").strip()
        if not key:
            raise WriteError("set_frontmatter 需要 key")
        value = op.get("value")
        if value is None:
            raise WriteError("set_frontmatter 需要 value")
        text = decode(before)
        crlf = "\r\n" in text
        if crlf:
            text = text.replace("\r\n", "\n")
        return encode(set_frontmatter_text(text, key, str(value)), crlf)
    if kind == "del_frontmatter":
        if before is None:
            raise WriteError("del_frontmatter 目标不存在：%s" % op.get("path"))
        key = str(op.get("key") or "").strip()
        if not key:
            raise WriteError("del_frontmatter 需要 key")
        text = decode(before)
        crlf = "\r\n" in text
        if crlf:
            text = text.replace("\r\n", "\n")
        return encode(delete_frontmatter_text(text, key), crlf)
    if kind in ("delete", "move"):
        if before is None:
            raise WriteError("%s 目标不存在：%s" % (kind, op.get("path")))
        return before if kind == "move" else None
    raise WriteError("未知操作：%r" % kind)


def build_plan(vault: Path, ops: list[dict]):
    vault = Path(vault).resolve()
    if not vault.is_dir():
        raise WriteError("找不到知识库目录：%s" % vault)
    if not isinstance(ops, list) or not ops:
        raise WriteError("操作清单为空")
    state: dict[str, bytes | None] = {}
    base: dict[str, bytes | None] = {}
    aliases = {}
    deleted = set()

    def cur(rel):
        key = unicodedata.normalize("NFC", rel).casefold()
        if aliases.setdefault(key, rel) != rel:
            raise WriteError("路径大小写或 Unicode 形式冲突：%s" % rel)
        if rel not in state:
            state[rel] = read_bytes(safe_join(vault, rel))
        if rel not in base:
            base[rel] = state[rel]
        return state[rel]

    steps = []
    for idx, op in enumerate(ops):
        if not isinstance(op, dict):
            raise WriteError("操作 #%d 不是对象" % idx)
        rel = normalize_rel(op.get("path"))
        kind = op.get("op")
        if kind not in ALLOWED_OPS:
            raise WriteError("操作 #%d 未知 op：%r" % (idx, kind))
        before = cur(rel)
        exp = op.get("expected_hash")
        if exp is not None and (not isinstance(exp, str) or not re.fullmatch(r"[0-9a-f]{64}", exp)):
            raise WriteError("expected_hash 应为 64 位小写 SHA-256：%s" % rel)
        if exp and (before is None or sha(before) != exp):
            raise WriteError("期望哈希不匹配（%s）：期望 %s，当前 %s"
                             % (rel, exp[:12], sha(before)[:12] if before else "不存在"))
        after = apply_op_to_bytes(op, before)
        if before and before.startswith(b"\xef\xbb\xbf") and after is not None and not after.startswith(b"\xef\xbb\xbf"):
            after = b"\xef\xbb\xbf" + after
        if kind == "move":
            to = normalize_rel(op.get("to"))
            dest_before = cur(to)
            if dest_before is not None:
                raise WriteError("move 目标已存在：%s" % to)
            state[to] = before
            state[rel] = None
            steps.append({"op": "move", "path": rel, "to": to, "before": before, "after": None,
                          "dest_before": dest_before})
        else:
            if kind == "delete":
                if rel in deleted:
                    raise WriteError("同一事务不能重复删除同一路径：%s" % rel)
                deleted.add(rel)
            state[rel] = after
            steps.append({"op": kind, "path": rel, "before": before, "after": after})

    # 绑定实际目标库、输入与预览结果，换库或工具改变输出后旧计划失效。
    hash_material = json.dumps({"vault": str(vault), "ops": ops,
                                "base": {k: (sha(v) if v is not None else None) for k, v in base.items()},
                                "result": {k: (sha(v) if v is not None else None) for k, v in state.items()}},
                               ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    plan_hash = sha(hash_material)
    changes = []
    for st in steps:
        if st["op"] == "move":
            changes.append({"path": st["path"], "op": "move", "to": st["to"],
                            "diff": "move %s -> %s" % (st["path"], st["to"])})
            continue
        b = decode(st["before"]) if st["before"] is not None else ""
        a = decode(st["after"]) if st["after"] is not None else ""
        diff = "".join(difflib.unified_diff(
            b.splitlines(keepends=True), a.splitlines(keepends=True),
            fromfile="a/" + st["path"], tofile="b/" + st["path"], n=2))
        changes.append({"path": st["path"], "op": st["op"], "diff": diff,
                        "beforeHash": sha(st["before"]) if st["before"] is not None else None,
                        "afterHash": sha(st["after"]) if st["after"] is not None else None})
    return {"planHash": plan_hash, "base": base, "steps": steps, "changes": changes}


def load_ops(path: str) -> list[dict]:
    raw = (sys.stdin.buffer.read().decode("utf-8-sig") if hasattr(sys.stdin, "buffer")
           else sys.stdin.read()) if path == "-" else Path(path).read_text(encoding="utf-8-sig")
    data = json.loads(raw)
    if isinstance(data, dict):
        data = data.get("operations")
    if not isinstance(data, list):
        raise WriteError("ops 文件必须是数组或 {operations:[...]}")
    return data


WORKSPACE_OVERRIDE: str | None = None


def state_root() -> Path:
    ws = Path(WORKSPACE_OVERRIDE).expanduser().resolve() if WORKSPACE_OVERRIDE else workspace_root()
    return ws / "_automation" / "state"


def plan_cmd(args, vault: Path) -> int:
    ops = load_ops(args.ops)
    plan = build_plan(vault, ops)
    if args.json:
        print(json.dumps({"planHash": plan["planHash"], "changes": plan["changes"]}, ensure_ascii=False, indent=2))
    else:
        print("planHash: %s" % plan["planHash"])
        print("将修改 %d 个文件：" % len(plan["changes"]))
        for c in plan["changes"]:
            print("  - %s (%s)" % (c["path"], c["op"]))
            if c.get("diff"):
                print(c["diff"])
    return 0


@contextmanager
def vault_lock(vault: Path):
    """同库工具写入互斥。异常中止遗留锁时，须先核对旧进程和事务日志。"""
    lock = vault / ".kb-write.lock"
    try:
        lock.mkdir()
    except FileExistsError:
        raise WriteError("库已被锁定。若旧进程已退出，请先检查 kb-write 日志，再移除空目录 %s" % lock)
    try:
        yield
    finally:
        try:
            lock.rmdir()
        except OSError as exc:
            print("[WARN] 写锁需手动检查：%s" % exc, file=sys.stderr)


def save_json(path: Path, data: dict) -> None:
    atomic_write(path, (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))


def apply_operations(vault: Path, ops: list[dict], plan_hash: str, workspace=None) -> dict:
    """应用已预览的计划并返回回执。调用方可在内存中提交，无需创建 ops.json。"""
    vault = Path(vault).resolve()
    if not vault.is_dir():
        raise WriteError("找不到知识库目录：%s" % vault)
    if not plan_hash:
        raise WriteError("apply 必须带 --plan-hash（先用 plan 生成确认）")
    ws = Path(workspace).expanduser().resolve() if workspace else state_root().parents[1]
    with vault_lock(vault):
        plan = build_plan(vault, ops)
        if plan_hash != plan["planHash"]:
            raise WriteError("plan_hash 不匹配：目标库、操作或文件已变化，请重新 plan")
        return _apply_locked(vault, plan, ws)


def _apply_locked(vault: Path, plan: dict, ws: Path) -> dict:
    txn_id = _dt.datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
    txn_dir = unlinked_path(ws, "_automation/state/kb-write/" + txn_id)
    trash_dir = unlinked_path(ws, "_automation/state/kb-trash/" + txn_id)
    receipt_file = unlinked_path(ws, "_automation/state/write-receipts/%s.json" % txn_id)
    if trash_dir.exists() or receipt_file.exists():
        raise WriteError("事务编号冲突，请重试")
    txn_dir.mkdir(parents=True, exist_ok=False)
    before_dir = txn_dir / "before"
    journal_file = txn_dir / "journal.json"
    journal = {"txnId": txn_id, "vault": str(vault), "startedAt": now_iso(), "state": "pending",
               "planHash": plan["planHash"], "files": []}
    for rel, orig in plan["base"].items():
        if orig is not None:
            atomic_write(before_dir / rel, orig, create_only=True)
    for st in plan["steps"]:
        journal["files"].append({"path": st["path"], "op": st["op"],
                                 "beforeHash": sha(st["before"]) if st["before"] is not None else None,
                                 "afterHash": sha(st["after"]) if st["after"] is not None else None,
                                 "to": st.get("to")})
    save_json(journal_file, journal)
    touched = {}
    trashed = []
    try:
        for st in plan["steps"]:
            rel = st["path"]
            target = safe_join(vault, rel)
            before = st["before"]
            if read_bytes(target) != before:
                raise WriteError("计划执行期间文件已变化：%s" % rel)
            if st["op"] in ("delete", "move"):
                if st["op"] == "delete":
                    dst = safe_join(trash_dir, rel)
                    atomic_write(dst, before, create_only=True)
                    trashed.append(dst)
                else:
                    dst = safe_join(vault, st["to"])
                    atomic_write(dst, before, create_only=True)
                    touched[st["to"]] = before
                if read_bytes(target) != before:
                    raise WriteError("移除前文件已变化：%s" % rel)
                target.unlink()
            else:
                atomic_write(target, st["after"], create_only=before is None, expected=before)
            touched[rel] = st["after"]

        for rel, expected in touched.items():
            if read_bytes(safe_join(vault, rel)) != expected:
                raise WriteError("写入后复核失败：%s" % rel)
        journal.update(state="applied", finishedAt=now_iso())
        receipt = {"txnId": txn_id, "planHash": plan["planHash"], "appliedAt": journal["finishedAt"],
                   "files": [{"path": f["path"], "op": f["op"], "to": f.get("to")} for f in journal["files"]],
                   "trashDir": str(trash_dir) if trashed else None}
        save_json(journal_file, journal)
        save_json(receipt_file, receipt)
        return receipt
    except (Exception, KeyboardInterrupt) as exc:
        errors = []
        # 未执行到的目标，以及在写入后被外部编辑过的文件，都不能被旧副本覆盖。
        for rel, expected in reversed(list(touched.items())):
            orig = plan["base"][rel]
            try:
                target = safe_join(vault, rel)
                actual = read_bytes(target)
                if actual == orig:
                    continue
                if actual != expected:
                    raise WriteError("检测到外部修改，已保留，请人工核对")
                if orig is None:
                    target.unlink()
                else:
                    atomic_write(target, orig, create_only=expected is None, expected=expected)
            except Exception as rexc:
                errors.append("%s: %s" % (rel, rexc))
        if not errors:
            for dst in trashed:
                try:
                    dst.unlink(missing_ok=True)
                except OSError as rexc:
                    errors.append("清理临时回收站副本：%s" % rexc)
        journal.update(state="rollback_failed" if errors else "rolled_back", error=str(exc),
                       rollbackErrors=errors, finishedAt=now_iso())
        try:
            save_json(journal_file, journal)
        except OSError as rexc:
            errors.append("日志写入失败：%s" % rexc)
        reason = "回滚需检查：%s，事务目录 %s" % ("；".join(errors), txn_dir) if errors else "已回滚"
        raise WriteError("应用失败（%s）：%s" % (reason, exc)) from exc


def apply_cmd(args, vault: Path) -> int:
    receipt = apply_operations(vault, load_ops(args.ops), args.plan_hash)
    txn_id = receipt["txnId"]
    if args.json:
        print(json.dumps(receipt, ensure_ascii=False, indent=2))
    else:
        print("已应用 txn=%s（%d 个文件）" % (txn_id, len(receipt["files"])))
        for f in receipt["files"]:
            print("  - %s %s%s" % (f["op"], f["path"], (" -> " + f["to"]) if f.get("to") else ""))
        if receipt["trashDir"]:
            print("删除项已移入回收站：%s" % receipt["trashDir"])
    return 0


def trash_cmd(args, vault: Path) -> int:
    ws = state_root().parents[1]
    trash_root = unlinked_path(ws, "_automation/state/kb-trash")
    if args.action == "list":
        if not trash_root.is_dir():
            print("回收站为空")
            return 0
        for txn in sorted(trash_root.iterdir()):
            if not txn.is_dir() or not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", txn.name):
                continue
            txn = unlinked_path(trash_root, txn.name)
            files = [p.relative_to(txn).as_posix() for p in txn.rglob("*") if p.is_file()]
            if not files:
                continue
            print("%s  (%d 个文件)" % (txn.name, len(files)))
            for f in files:
                print("    " + f)
        return 0
    if args.action == "restore":
        if not args.txn or not re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", args.txn):
            raise WriteError("trash restore 需要有效的 txn_id")
        src = unlinked_path(trash_root, args.txn)
        if not src.is_dir():
            raise WriteError("找不到回收站条目：%s" % args.txn)
        journal_file = unlinked_path(ws, "_automation/state/kb-write/%s/journal.json" % args.txn)
        if not journal_file.is_file():
            raise WriteError("缺少原事务日志，无法校验回收站内容，请手工核对")
        journal = json.loads(journal_file.read_text(encoding="utf-8-sig"))
        if journal.get("state") != "applied" or journal.get("txnId") != args.txn:
            raise WriteError("原事务未完成或编号不匹配，请先检查日志")
        if journal.get("vault") and Path(journal["vault"]).resolve() != vault.resolve():
            raise WriteError("原事务来自不同的知识库")
        ops = []
        for item in journal["files"]:
            if item["op"] != "delete":
                continue
            rel = normalize_rel(item["path"])
            data = safe_join(src, rel).read_bytes()
            if sha(data) != item["beforeHash"]:
                raise WriteError("回收站内容与原事务不符：%s" % rel)
            dst = safe_join(vault, rel)
            if dst.exists() and not args.force:
                print("[SKIP] 目标已存在：%s（加 --force 覆盖）" % rel)
                continue
            ops.append({"op": "replace" if dst.exists() else "create", "path": rel,
                        "content": data.decode("utf-8")})
        if ops:
            apply_operations(vault, ops, build_plan(vault, ops)["planHash"])
        print("已从回收站恢复 %d 个文件（txn=%s）" % (len(ops), args.txn))
        return 0
    raise WriteError("未知 trash 动作")


def receipts_cmd(args) -> int:
    d = state_root() / "write-receipts"
    if not d.is_dir():
        print("暂无回执")
        return 0
    files = sorted(d.glob("*.json"), reverse=True)[:args.limit]
    for f in files:
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
            print("%s  %s  files=%d" % (r.get("txnId"), r.get("appliedAt"), len(r.get("files", []))))
        except Exception:
            print(f.name)
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="知识库写入引擎（预览/原子写/回滚/回收站）")
    ap.add_argument("--vault", help="知识库目录（默认 kb-config.json 的 vault.path）")
    ap.add_argument("--workspace", help="工作区根目录（事务/回收站/回执存放处，默认由工具位置推断）")
    ap.add_argument("--config", help="kb-config.json 路径")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="预览修改（diff + plan_hash）")
    p.add_argument("--ops", required=True, help="操作清单 JSON（- 表示 stdin）")
    p.add_argument("--json", action="store_true")
    a = sub.add_parser("apply", help="应用修改（需先 plan 得 plan_hash）")
    a.add_argument("--ops", required=True)
    a.add_argument("--plan-hash", required=True)
    a.add_argument("--json", action="store_true")
    t = sub.add_parser("trash", help="回收站")
    t.add_argument("action", choices=["list", "restore"])
    t.add_argument("txn", nargs="?")
    t.add_argument("--force", action="store_true")
    r = sub.add_parser("receipts", help="最近写入回执")
    r.add_argument("--limit", type=int, default=10)
    args = ap.parse_args()
    global WORKSPACE_OVERRIDE
    WORKSPACE_OVERRIDE = args.workspace

    try:
        vault = None
        if getattr(args, "vault", None):
            config = Path(args.config).expanduser() if args.config else config_path()
            if config.is_file() or args.config:
                cfg = load(config)
                if (cfg.get("retrieval") or {}).get("mode") not in (None, "wiki", "index"):
                    raise WriteError("旧版检索方式未迁移，请先确认本地库。")
            vault = Path(args.vault).expanduser().resolve()
        elif args.cmd in ("plan", "apply", "trash"):
            cfg = load(Path(args.config).expanduser() if getattr(args, "config", None) else config_path())
            if cfg.get("retrieval", {}).get("mode") not in (None, "wiki", "index"):
                raise WriteError("旧版检索方式未迁移，请先确认本地库。")
            raw_vault = (cfg.get("vault") or {}).get("path")
            if cfg.get("initialized") is not True:
                raise WriteError("知识库尚未初始化；请先初始化或显式指定 --vault")
            if not isinstance(raw_vault, str) or not raw_vault.strip() or not Path(raw_vault).expanduser().is_absolute():
                raise WriteError("配置缺少有效的 vault.path 绝对路径，请 --vault 指定")
            vault = Path(raw_vault).expanduser().resolve()
        if args.cmd == "receipts":
            return receipts_cmd(args)
        if not vault or not vault.is_dir():
            raise WriteError("找不到知识库目录，请 --vault 指定")
        if args.cmd == "plan":
            return plan_cmd(args, vault)
        if args.cmd == "apply":
            return apply_cmd(args, vault)
        if args.cmd == "trash":
            return trash_cmd(args, vault)
        return 2
    except WriteError as exc:
        print("[ERR] %s" % exc, file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print("[ERR] %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
