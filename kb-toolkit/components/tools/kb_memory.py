#!/usr/bin/env python3
"""项目记忆。Agent 提炼事实，本模块验证依据、管理版本和检索。"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date
import json
import os
from pathlib import Path
import re
import sys
import unicodedata

from kb_config import config_path, load, validate, workspace_root
from kb_search import build_index, verify_index, index_exclusions, tokenize, SQLiteError
from kb_write import (WriteError, apply_operations, build_plan, normalize_rel, safe_join,
                      sha, unlinked_path)

CATEGORIES = ("目标", "约束", "决策", "进展", "问题", "经验", "待办")
FIELDS = ("type", "title", "summary", "source", "reason", "next", "owner", "review", "status", "tags")
STATUS = ("生效", "待确认", "已终结")
FACADE = "00-项目记忆-索引.md"
IGNORE = {"node_modules", "dist", "build", "target", "vendor", "__pycache__", "venv", "_automation",
          "out", "coverage", "cache", "secrets", "credentials", "private", "密钥", "凭据", "备份"}
SECRET = re.compile(
    r"(?i)(?:\bBearer\s+\S{8,}|(?:api[_-]?key|access[_-]?token|token|password|passwd|secret|口令|密码|密钥)"
    r"\s*[\x22']?\s*[:=]\s*[\x22']?[^\s\x22']{4,}|-----BEGIN [\w ]*PRIVATE KEY-----|"
    r"\b(?:sk-[\w-]{12,}|gh[pousr]_[\w]{16,}|AKIA[A-Z0-9]{16})|://[^/\s]+:[^/\s]+@)")
RANGE = re.compile(r"^file:(.+?)(?:#L([1-9]\d*)(?:-L?([1-9]\d*))?)?$")
MARK = "<!-- kb-memory-v1 "
MAX_SIZE = 2 * 1024 * 1024


def normal(value):
    return unicodedata.normalize("NFC", str(value))


def segment(value, field):
    if not isinstance(value, str):
        raise ValueError(f"{field}必须是字符串")
    name = normal(value.strip())
    if not name or len(name) > 64 or name.startswith(".") or re.search(r"[/\\#\[\]\^\x60]", name):
        raise ValueError(f"{field}应是 1–64 字的短名称，不能以点开头或含路径、链接符号")
    normalize_rel(name + "/note.md")
    return name


def check_secret(text):
    if SECRET.search(text):
        raise ValueError("疑似包含凭据，停止写入。请仅保留脱敏结论或安全存放位置。")


def ignored(path):
    return (any(p.startswith(".") or p.casefold() in IGNORE for p in path.parts)
            or re.search(r"(?i)(credential|private[_-]?key|secret|token|口令|密码|密钥)", path.name)
            or path.suffix.lower() in {".pem", ".key", ".p12", ".pfx", ".kdbx", ".env"})


def evidence(root, source, vault):
    if not source.startswith("file:"):
        return ""
    m = RANGE.fullmatch(source)
    if not m or "#" in m[1] or "\\" in m[1] or ":" in m[1] or ignored(Path(m[1])):
        raise ValueError("文件证据应为 file:项目内相对路径#L起行-L止行，不可指向隐藏或凭据文件")
    path = unlinked_path(root, m[1])
    if path.is_relative_to(vault) or not path.is_file() or path.stat().st_size > MAX_SIZE:
        raise ValueError("来源须为项目内、知识库外、存在且不超过 2 MiB 的文本文件")
    raw = path.read_bytes()
    lines = raw.decode("utf-8-sig").splitlines()
    if not lines or b"\0" in raw:
        raise ValueError("文件证据为空或不是文本")
    start, end = int(m[2] or 1), int(m[3] or m[2] or len(lines))
    if not 1 <= start <= end <= len(lines):
        raise ValueError("来源行号越界，请核对原文")
    return sha("\n".join(lines[start - 1:end]).encode("utf-8"))


def clean(item, root, vault):
    if not isinstance(item, dict) or set(item).difference(FIELDS):
        raise ValueError("记忆必须是对象，仅接受 " + ", ".join(FIELDS))
    result = {}
    for k in FIELDS[:-1]:
        value = item.get(k, "生效" if k == "status" else "")
        if not isinstance(value, str) or re.search(r"[\x00-\x1f\x7f\u2028\u2029]", value) or len(value) > 1200:
            raise ValueError(f"{k} 应是单行文本，最长 1200 字")
        result[k] = normal(value.strip())
    tags = item.get("tags", [])
    if not isinstance(tags, list) or len(tags) > 12 or not all(
            isinstance(t, str) and re.fullmatch(r"[\w/-]{1,32}", t) for t in tags):
        raise ValueError("tags 应为短标签数组，每项只含文字、数字、下划线、短横线或斜线")
    result["tags"] = sorted(set(map(normal, tags)))
    check_secret(" ".join(str(x) for x in result.values()))
    result["title"] = segment(result["title"], "标题")
    if result["title"] + ".md" == FACADE:
        raise ValueError("标题与项目索引重名")
    if result["type"] not in CATEGORIES or result["status"] not in STATUS:
        raise ValueError("type 取 " + "/".join(CATEGORIES) + "，status 取 " + "/".join(STATUS))
    if not result["summary"] or not result["source"] or result["source"] in {"未知", "无", "待补", "待确认", "无来源"}:
        raise ValueError("必须给出 summary 和可定位的 source，无法核实的推断请标待确认并注明线索")
    if result["type"] == "决策" and not result["reason"]:
        raise ValueError("决策需写明 reason，理由未知请明确注明尚待核实")
    if result["type"] in {"待办", "问题"} and result["status"] != "已终结" and not result["next"]:
        raise ValueError("未关闭的问题和待办必须填写 next")
    if result["review"]:
        result["review"] = date.fromisoformat(result["review"]).isoformat()
    result["evidence"] = evidence(root, result["source"], vault)
    return result


def quoted(value):
    return json.dumps(value, ensure_ascii=False)


def stamp(text):
    return text + "\n" + MARK + sha(text.encode("utf-8")) + " -->\n"


def checked(path):
    text = path.read_text(encoding="utf-8-sig")
    body = text.rpartition("\n" + MARK)[0]
    if not body or stamp(body) != text:
        raise ValueError(f"{path.name} 已被手工修改或不由工具管理，保留原文。请先核对并合并。")
    return body


def render(item, project, created, revision):
    current = date.today().isoformat()
    lines = ["---", "type: note", "kind: 现状", "state: " + item["status"],
             "project: " + quoted(project), "title: " + quoted(item["title"]),
             "description: " + quoted(item["summary"]), "tags: " + quoted(item["tags"]),
             "created: " + created, "updated: " + current, "source: " + quoted(item["source"]),
             "memory_type: " + item["type"], "revision: " + str(revision)]
    if item["evidence"]:
        lines.append("source_digest: " + item["evidence"])
    if item["review"]:
        lines.append("review_by: " + item["review"])
    lines += ["---", "", "# " + item["title"], "", item["summary"], ""]
    for field, label in (("reason", "理由"), ("next", "下一步"), ("owner", "负责人"), ("source", "依据")):
        if item[field]:
            lines.append("- " + label + " · " + item[field])
    return stamp("\n".join(lines) + "\n")


def parse(path):
    body = checked(path)
    lines = body.splitlines()
    end = lines.index("---", 1)
    h = {}
    for line in lines[1:end]:
        key, value = line.split(": ", 1)
        h[key] = json.loads(value) if value.startswith(('"', '[')) else value
    fields = {}
    for field, label in (("reason", "理由"), ("next", "下一步"), ("owner", "负责人")):
        fields[field] = next((s.split(" · ", 1)[1] for s in lines[end+5:]
                              if s.startswith("- " + label + " · ")), "")
    return dict(fields, title=h["title"], type=h["memory_type"], summary=h["description"], source=h["source"],
                status=h["state"], tags=h["tags"], review=h.get("review_by", ""), evidence=h.get("source_digest", ""),
                created=h["created"], updated=h["updated"], project=h["project"], revision=int(h["revision"]),
                line=end + 5)


class Library:
    def __init__(self, project):
        self.cfg = cfg = load(config_path())
        errors, _ = validate(cfg)
        if errors:
            raise ValueError("；".join(errors))
        self.mode = cfg["retrieval"]["mode"]
        if self.mode not in {"index", "wiki"}:
            raise ValueError("当前检索方式无效，请先在向导中核对 wiki 或 index。")
        mem = cfg.get("memory", {})
        self.project = segment(project or mem.get("project", ""), "项目（进阶版用 --project 指定）")
        check_secret(self.project)
        self.root = Path(mem.get("root") or workspace_root()).resolve()
        if not Path(cfg["vault"]["path"]).is_absolute():
            raise ValueError("请先核实知识库绝对路径")
        self.vault = Path(cfg["vault"]["path"]).resolve()
        self.dirs = cfg["vault"]["dirs"]
        self.settings = cfg["retrieval"].get("index") or {}
        self.base = f"{segment(self.dirs['projects'], '项目目录')}/{self.project}/项目记忆"
        self.path = unlinked_path(self.vault, self.base)
        self.visible = any(unlinked_path(self.vault, self.base + "/" + d).is_dir()
                           for d in ("_待确认", "_历史版本"))
        if not self.root.is_dir():
            raise ValueError("找不到项目根目录")
        self.db = Path(self.settings.get("db") or workspace_root() / "_automation/state/kb-index/index.db").resolve()
        if self.mode == "index" and self.db.is_relative_to(self.vault):
            raise ValueError("请把运行时索引放在知识库外")

    def allowed(self, rel):
        prefixes, files, allow = index_exclusions(self.dirs, self.settings)
        if (rel.startswith(prefixes) or rel in files) and not any(
                rel.startswith(a) if a.endswith("/") else rel == a for a in allow):
            raise ValueError("此路径属于检索排除区，请先明确项目目录或白名单。")

    def note(self, rel):
        return safe_join(self.vault, rel)

    def folder(self, name):
        return {".history": "_历史版本", ".drafts": "_待确认"}.get(name, name) if self.visible else name

    def records(self, folder=""):
        base = self.base + ("/" + self.folder(folder) if folder else "")
        files = sorted(unlinked_path(self.vault, base).glob("*.md"))
        if folder and self.visible:
            files.extend(sorted(unlinked_path(self.vault, self.base + "/" + folder).glob("*.md")))
        rows, skipped = [], []
        for file in files:
            if file.name == FACADE or file.name.startswith("."):
                continue
            rel = file.relative_to(self.vault).as_posix()
            try:
                self.allowed(rel)
                row = parse(self.note(rel))
                if row["project"] != self.project or (not folder and row["status"] != "生效"):
                    raise ValueError("项目或状态不符")
                row["path"] = rel
                row["_modified"] = file.stat().st_mtime_ns
                if folder == ".history":
                    row["status"] = "历史"
                row["warnings"] = []
                if row["review"] and date.fromisoformat(row["review"]) < date.today():
                    row["warnings"].append("已过复核日期")
                if row["evidence"]:
                    try:
                        if row["evidence"] != evidence(self.root, row["source"], self.vault):
                            row["warnings"].append("来源已变更")
                    except (OSError, ValueError, WriteError):
                        row["warnings"].append("来源不可核验")
                else:
                    row["warnings"].append("文字来源，需人工核对")
                rows.append(row)
            except (KeyError, OSError, ValueError, TypeError, WriteError) as exc:
                skipped.append({"path": rel, "reason": str(exc)})
        return rows, skipped

    def sync(self, records):
        if self.mode != "index":
            return "wiki · 已从 Markdown 回读"
        build_index(self.vault, self.db, dirs=self.dirs, settings=self.settings)
        for item in records:
            if item["status"] == "生效":
                term = next(iter(tokenize(item["summary"]) or tokenize(item["title"])), "依据")
                if not verify_index(self.db, item["path"], term):
                    raise ValueError("索引未命中 " + item["path"])
        return "index · 已增量同步并查验生效项"

    def plan(self, items, revise):
        ops, seen, records, same = [], set(), [], []
        today = date.today().isoformat()
        active, skipped = self.records()
        prior, duplicates = [], []
        by_title = {row["title"]: row["path"] for row in active}
        if skipped:
            raise ValueError("有未托管或被手工修改的记忆，请先运行 recall 核对：" + skipped[0]["path"])
        current = dict(by_title)
        for raw in items:
            item = clean(raw, self.root, self.vault)
            title, status = item["title"], item["status"]
            if title.casefold() in seen:
                raise ValueError("同批出现同名记忆，请先合并：" + title)
            seen.add(title.casefold())
            rel = f"{self.base}/{title}.md"
            self.allowed(rel)
            draft = f"{self.base}/{self.folder('.drafts')}/{title}.md"
            if self.visible:
                hidden = f"{self.base}/.drafts/{title}.md"
                if self.note(hidden).exists():
                    if self.note(draft).exists():
                        raise ValueError("可见与隐藏目录同时存在同题草稿，先核对并合并。")
                    draft = hidden
            target = draft if status == "待确认" else rel
            path = self.note(target)
            prev = parse(path) if path.exists() else None
            if prev and (prev["project"] != self.project or prev["title"] != title):
                raise ValueError("已有同名或大小写冲突的笔记，请核对项目和标题。")
            promote = status == "生效" and self.note(draft).exists()
            if prev and not (promote and revise) and all(prev[k] == v for k, v in item.items()):
                same.append(target)
                continue
            if status == "已终结" and not prev:
                raise ValueError("终结时必须指定已存在的生效标题")
            if (prev or promote) and not revise:
                raise ValueError("已有同题内容，请先 recall 核对，确认变更后用 --revise 重新预览：" + title)
            if prev:
                prior.append(dict(path=target, summary=prev["summary"], source=prev["source"],
                                  status=prev["status"], revision=prev["revision"]))
            for old in active:
                if (title != old["title"] and item["summary"].strip().casefold() == old["summary"].strip().casefold()):
                    duplicates.append({"title": title, "similar": old["path"]})
            revision = prev["revision"] + 1 if prev else 1
            content = render(item, self.project, prev["created"] if prev else today, revision)
            if prev:
                before = path.read_bytes()
                checked(path)
                archived = f"{self.base}/{self.folder('.history')}/{sha(before)[:20]}.md"
                if not self.note(archived).exists():
                    ops.append(dict(op="create", path=archived, content=before.decode("utf-8-sig")))
                elif self.note(archived).read_bytes() != before:
                    raise ValueError("历史文件内容冲突，请人工核对。")
            if promote:
                dpath = self.note(draft)
                draft_data = dpath.read_bytes()
                old_draft = parse(dpath)
                if old_draft["project"] != self.project or old_draft["title"] != title:
                    raise ValueError("待确认内容归属不符")
                prior.append(dict(path=draft, summary=old_draft["summary"], status="待确认", source=old_draft["source"]))
                ops.append(dict(op="delete", path=draft, expected_hash=sha(draft_data)))
            if status == "已终结":
                target = f"{self.base}/{self.folder('.history')}/{sha(content.encode())[:20]}.md"
                ops.append(dict(op="create", path=target, content=content))
                ops.append(dict(op="delete", path=rel, expected_hash=sha(before)))
                current.pop(title, None)
            elif prev:
                ops.append(dict(op="replace", path=target, content=content, expected_hash=sha(before)))
            else:
                ops.append(dict(op="create", path=target, content=content))
            if status == "生效":
                current[title] = rel
            records.append(dict(item, path=target, revision=revision))
        if by_title != current:
            change = self.navigation_op(current)
            if change:
                ops.append(change)
        return ops, records, same, prior, duplicates

    def navigation_op(self, current):
        """只根据生效记忆生成 Markdown 目录，日期改变本身不触发写入。"""
        rel = f"{self.base}/{FACADE}"
        self.allowed(rel)
        path = self.note(rel)
        exists = path.exists()
        if not exists and not current:
            return None
        today = date.today().isoformat()
        header = "---\ntype: index\nstate: 生效\nproject: " + quoted(self.project) + "\ntitle: 项目记忆索引\n"
        links = "".join(f"- [[{current[t][:-3]}|{t}]]\n" for t in sorted(current))
        created = today
        if exists:
            old = path.read_bytes()
            body = checked(path)
            if sha(path.read_bytes()) != sha(old) or not body.startswith(header):
                raise ValueError("目录页归属或内容已变动，请核对。")
            meta, sep, prior = body.partition("\n---\n\n# 项目记忆索引\n\n")
            dates = re.fullmatch(r"created: (\d{4}-\d{2}-\d{2})\nupdated: (\d{4}-\d{2}-\d{2})",meta[len(header):])
            if not sep or not dates:
                raise ValueError("目录页格式与当前模板不符，请核对。")
            if normal(prior) == normal(links):
                return None
            created = dates[1]
        text = stamp(header + "created: " + created + "\nupdated: " + today +
                     "\n---\n\n# 项目记忆索引\n\n" + links)
        if exists:
            return dict(op="replace", path=rel, content=text, expected_hash=sha(old))
        return dict(op="create", path=rel, content=text)

    def inspect_navigation(self, rows, skipped):
        if skipped or len({normal(row["title"]).casefold() for row in rows}) != len(rows):
            raise ValueError("有不可验证或同名的正式记忆，请先核对 recall 与原文。")
        if any(normal(r["path"]) != self.base + "/" + r["title"] + ".md" for r in rows):
            raise ValueError("正式笔记名与受管标题不一致，请先核对文件归属。")
        return self.navigation_op({r["title"]:normal(r["path"]) for r in rows})


def navigation(lib, args):
    rows, skipped = lib.records()
    op = lib.inspect_navigation(rows, skipped)
    report = dict(project=lib.project, active=len(rows), target=lib.base + "/" + FACADE,
                  action="只核对生效记忆的 Markdown 目录链接，保留正文、历史、待确认稿和候选。")
    if not op:
        return dict(report, result="unchanged"), 0
    plan = build_plan(lib.vault, [op])
    report.update(result="preview", planHash=plan["planHash"], changes=[dict(op=op["op"], path=op["path"])])
    if not args.apply:
        return report, 0
    receipt = apply_operations(lib.vault, [op], args.apply, workspace_root())
    report.update(txnId=receipt["txnId"], result="saved")
    try:
        if lib.note(op["path"]).read_text(encoding="utf-8-sig") != op["content"]:
            raise ValueError("目录页写后核对失败，请先复查原文。")
        report["retrieval"] = lib.sync([])
    except (OSError, ValueError, WriteError, SQLiteError) as exc:
        return dict(report, result="saved_unverified", error=str(exc)), 3
    return report, 0


def prepare_archives(lib, args):
    ops = []
    for old, new in ((".drafts", "_待确认"), (".history", "_历史版本")):
        folder = unlinked_path(lib.vault, lib.base + "/" + old)
        for item in sorted(folder.glob("*.md")):
            origin = item.relative_to(lib.vault).as_posix()
            path = lib.note(origin)
            content = path.read_bytes()
            record = parse(path)
            if record["project"] != lib.project or (old == ".drafts" and record["status"] != "待确认"):
                raise ValueError("旧文件归属或状态不符，请先核对 " + origin)
            target = lib.base + "/" + new + "/" + item.name
            if lib.note(target).exists():
                raise ValueError("目标已有同名文件，请先核对 " + target)
            ops.append(dict(op="move", path=origin, to=target, expected_hash=sha(content)))
    if not ops:
        return dict(result="unchanged", project=lib.project, changes=[]), 0
    plan = build_plan(lib.vault, ops)
    result = dict(result="preview", project=lib.project, planHash=plan["planHash"],
                  changes=plan["changes"], note="仅移动当前项目受管草稿和历史，保留正文。可见目录可供其他本地编辑器读取。")
    if args.apply:
        receipt = apply_operations(lib.vault, ops, args.apply, workspace_root())
        result.update(result="moved", txnId=receipt["txnId"])
    return result, 0


def public(row):
    return {k: v for k, v in row.items() if k not in {"evidence", "_modified"} and v not in ("", [])}


def remember(lib, args):
    if args.file:
        if any(getattr(args, k) for k in FIELDS):
            raise ValueError("--file 与单条参数不能混用")
        raw = sys.stdin.buffer.read() if args.file == "-" else Path(args.file).read_bytes()
        data = json.loads(raw.decode("utf-8-sig"))
        items = data if isinstance(data, list) else [data]
    else:
        items = [{k: getattr(args, k) for k in FIELDS if getattr(args, k) is not None}]
    if not 1 <= len(items) <= 100:
        raise ValueError("每批 1–100 条")
    ops, records, same, prior, duplicates = lib.plan(items, args.revise)
    report = dict(project=lib.project, vault=str(lib.vault), unchanged=same, records=[public(x) for x in records])
    if not ops:
        report.update(result="unchanged", message="同题内容相同，没有重复写入。")
        return report, 0
    plan = build_plan(lib.vault, ops)
    if not args.apply:
        report.update(result="preview", planHash=plan["planHash"], replaces=prior, possible_duplicates=duplicates,
                      changes=[{k: c[k] for k in ("op", "path")} for c in plan["changes"]])
        return report, 0
    receipt = apply_operations(lib.vault, ops, args.apply, workspace_root())
    report.update(result="saved", txnId=receipt["txnId"])
    try:
        for row in records:
            check = parse(safe_join(lib.vault, row["path"]))
            if any(check[k] != row[k] for k in (*FIELDS, "evidence", "revision")):
                raise ValueError("写后内容与计划不符")
        report["retrieval"] = lib.sync(records)
    except (OSError, KeyError, ValueError, WriteError, SQLiteError) as exc:
        report.update(result="saved_unverified", error=str(exc),
                      action="Markdown 已写，勿重复提交。先 recall 核对原文，index 模式用 build --full 重建再查。")
        return report, 3
    return report, 0


def inventory(lib, limit):
    rows, skipped = lib.records()
    cited = {r["source"].split("#")[0][5:] for r in rows if r["source"].startswith("file:")}
    candidates, missed = [], []
    suffixes = {".md", ".txt", ".rst", ".adoc", ".mdx", ".docx", ".pdf", ".xlsx", ".pptx"}
    for current, dirs, files in os.walk(lib.root, followlinks=False, onerror=lambda e: missed.append(str(e.filename))):
        parent = Path(current)
        dirs[:] = sorted(d for d in dirs if not ignored(Path(d)) and (parent / d).resolve() == parent / d
                         and not (parent / d).is_relative_to(lib.vault)
                         and not ((parent / d / "start.py").is_file() and (parent / d / "components/tools/kb_memory.py").is_file()))
        for name in sorted(files):
            p = parent / name
            if ignored(p.relative_to(lib.root)) or p.suffix.lower() not in suffixes or p.resolve() != p:
                continue
            rel = normal(p.relative_to(lib.root).as_posix())
            if name == "AGENTS.md" or p.is_relative_to(lib.vault):
                continue
            priority = 0 if re.search("readme|changelog|adr|交接|需求|设计|决策|纪要|验收|复盘|计划", rel, re.I) else 1
            candidates.append((priority, rel))
    candidates.sort()
    return dict(project=lib.project, total=len(candidates), files=[
        dict(path=p, cited=p in cited) for _, p in candidates[:limit]],
        more=max(0, len(candidates) - limit), inaccessible=missed, skipped=skipped,
        note="仅按文件名盘点候选文档。被引用不代表读完。另核对用户指定资料、工单、代码变更与会话决定。")


def query(lib, args):
    if args.cmd == "inventory":
        return inventory(lib, args.k)
    if args.cmd == "review":
        rows, skips = lib.records()
        drafts, skipped = lib.records(".drafts")
        counts = Counter(r["type"] for r in rows)
        try:
            nav = lib.inspect_navigation(rows, skips)
            state = {"status":"needs_repair", "action":"先执行 navigation 预览，核实后只修目录页。"} if nav else {"status":"ok"}
        except (OSError, ValueError, WriteError, KeyError, TypeError) as exc:
            state = {"status":"manual_check", "reason":str(exc)}
        return dict(project=lib.project, navigation=state, counts={k: counts[k] for k in CATEGORIES},
                    check_missing=[k for k in CATEGORIES if not counts[k]],
                    pending=[r["title"] for r in drafts],
                    check_sources=[dict(title=r["title"], source=r["source"], warnings=r["warnings"])
                                   for r in rows if r["warnings"]],
                    next_steps=[dict(title=r["title"], next=r["next"], owner=r["owner"])
                                for r in rows if r["next"]], skipped=skips+skipped,
                    note="缺项是核对线索，不代表必须新增。只有可访问且已查阅的材料能作为证据。")
    folder = ".drafts" if args.pending else ".history" if args.history else ""
    rows, skipped = lib.records(folder)
    q = normal(args.query.strip()).casefold()
    words = set(tokenize(q))
    scored = []
    for row in rows:
        if args.type and row["type"] != args.type:
            continue
        hay = " ".join(str(row[k]) for k in FIELDS).casefold()
        score = 10 * int(q in row["title"].casefold()) + 5 * int(q in hay) + len(words.intersection(tokenize(hay)))
        if q and not score:
            continue
        scored.append((score, row))
    scored.sort(key=lambda pair: (pair[0], pair[1]["updated"], pair[1]["_modified"], pair[1]["revision"]), reverse=True)
    return dict(project=lib.project, scope=folder or "生效", matched=len(scored),
                more=max(0, len(scored)-args.k), results=[public(r) for _, r in scored[:args.k]], skipped=skipped)


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    for command in ("inventory", "remember", "recall", "review", "archives", "navigation"):
        p = sub.add_parser(command)
        p.add_argument("--project", help="进阶工作区需指定项目名")
        if command == "navigation":
            p.add_argument("--apply", metavar="HASH", help="仅修复本项目的 Markdown 导航页，默认预览")
        if command == "archives":
            p.add_argument("--apply", metavar="HASH", help="预览通过后，可将本项目隐藏草稿和历史改为可见目录")
        if command in ("inventory", "recall"):
            p.add_argument("-k", type=int, default=80 if command == "inventory" else 12)
        if command == "remember":
            p.add_argument("--file", help="UTF-8 JSON 一条或数组，- 读标准输入")
            p.add_argument("--apply", metavar="HASH", help="提交预览返回的 planHash，默认只预览")
            p.add_argument("--revise", action="store_true", help="允许替代同题旧记录或确认同题草稿")
            for field in FIELDS:
                if field == "tags":
                    p.add_argument("--tag", dest="tags", action="append")
                else:
                    choices = CATEGORIES if field == "type" else STATUS if field == "status" else None
                    p.add_argument("--" + field, choices=choices)
        if command == "recall":
            p.add_argument("query", nargs="?", default="")
            p.add_argument("--type", choices=CATEGORIES)
            group = p.add_mutually_exclusive_group()
            group.add_argument("--pending", action="store_true")
            group.add_argument("--history", action="store_true")
    args = parser.parse_args()
    try:
        if getattr(args, "k", 1) <= 0:
            raise ValueError("-k 必须大于 0")
        lib = Library(args.project)
        if args.cmd == "archives":
            result, code = prepare_archives(lib, args)
        elif args.cmd == "navigation":
            result, code = navigation(lib, args)
        else:
            result, code = remember(lib, args) if args.cmd == "remember" else (query(lib, args), 0)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return code
    except (ValueError, OSError, TypeError, KeyError, WriteError, SQLiteError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
