#!/usr/bin/env python3
"""项目知识候选。跨日期扫描、人工分派、凭依据处置。所有队列和回执都在库外。"""
from __future__ import annotations

import argparse
from datetime import date, datetime
import json
from pathlib import Path
import re
import sys

from kb_config import config_path, load, workspace_root
from kb_memory import check_secret, normal, segment
from kb_search import SQLiteError
from kb_write import WriteError, atomic_write, normalize_rel, read_bytes, safe_join, sha, unlinked_path

OLD = re.compile(r"kb-changes-(\d{4}-\d{2}-\d{2})\.json")
NEW = re.compile(r"kb-candidate-([a-f0-9]{24})\.json")
FINAL = {"adopted", "rejected"}


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def clean(value, key, *, optional=False, limit=1500):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError(f"{key} 需要 {limit} 字以内的文本")
    value = normal(value.strip() if key in ("target", "note", "project") else " ".join(value.split()))
    if not optional and not value:
        raise ValueError(f"缺少 {key}")
    check_secret(value)
    return value


def project_name(value):
    return segment(clean(value, "project", limit=64), "项目")


def read_data(raw):
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("候选或处理记录格式不合法")
    return data


def store_record(path, obj, before=None):
    data = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    atomic_write(path, data, expected=before, create_only=before is None)


def fingerprint(row):
    fact = {k: row[k] for k in ("project", "type", "summary", "source", "target")}
    return sha(json.dumps(fact, ensure_ascii=False, sort_keys=True).encode("utf-8"))[:24]


class Queue:
    def __init__(self, project=None):
        self.ws = workspace_root().resolve()
        file = unlinked_path(self.ws, ".codebuddy/kb-config.json")
        if config_path() != file or not file.is_file():
            raise ValueError("配置未绑定当前工作区，请先核对配置位置。")
        cfg = load(file)
        self.mode = (cfg.get("retrieval") or {}).get("mode")
        if cfg.get("initialized") is not True or self.mode not in ("index", "wiki"):
            raise ValueError("知识库未初始化，请先核对配置")
        options = cfg["vault"]
        vpath = Path(options["path"])
        if not vpath.is_absolute():
            raise ValueError("需要明确的库路径")
        self.vault = vpath.resolve()
        self.projects = segment(options["dirs"]["projects"], "项目目录")
        self.pending = unlinked_path(self.ws, "_automation/pending")
        self.receipts = unlinked_path(self.ws, "_automation/state/kb-queue")
        if any(p.is_relative_to(self.vault) for p in (self.pending, self.receipts)):
            raise ValueError("队列与回执须保存在知识库之外")
        name = project or (cfg.get("memory") or {}).get("project")
        self.project = project_name(name) if name else None

    def infer_project(self, target):
        parts = target.split("/")
        if len(parts) >= 3 and parts[0] == self.projects:
            return project_name(parts[1])
        return None

    def candidate(self, item, day):
        if not isinstance(item, dict):
            raise ValueError("候选必须是对象")
        target = clean(item.get("target") or "", "target", optional=True, limit=500).replace("\\", "/")
        if target and (":" in target or any(not x or x.startswith(".") or not x.isprintable()
                                             for x in target.split("/"))):
            raise ValueError("target 应为库内可见的相对位置")
        project = project_name(item["project"]) if item.get("project") else None
        inferred = self.infer_project(target)
        if inferred and project and inferred != project:
            raise ValueError("目标路径与项目不一致")
        source = clean(item.get("source") or item.get("evidence"), "source")
        if source in ("未知", "无", "待补", "无来源"):
            raise ValueError("请提供可核对的来源")
        row = dict(project=project or inferred, type=clean(item.get("type") or "现状", "type", limit=32),
                   target=target, summary=clean(item.get("summary"), "summary"), source=source,
                   date=date.fromisoformat(day).isoformat())
        row["id"] = fingerprint(row)
        return row

    def journal(self, key):
        if not re.fullmatch("[0-9a-f]{24}", key):
            raise ValueError("候选编号格式错误")
        path = unlinked_path(self.ws, f"_automation/state/kb-queue/{key}.json")
        raw = read_bytes(path)
        event = read_data(raw) if raw is not None else {"id": key, "history": []}
        history = event.get("history")
        if (event.get("id") != key or not isinstance(history, list)
                or not all(isinstance(item, dict) for item in history)
                or event.get("result") not in (None, "adopted", "rejected", "deferred")
                or (event.get("result") and (not history or history[-1].get("result") != event["result"]))):
            raise ValueError("处置记录与候选不一致")
        if event.get("assigned") is not None:
            event["assigned"] = project_name(event["assigned"])
        return path, raw, event

    def scan(self):
        records, covered, warnings = {}, set(), []
        for item_file in sorted(self.pending.glob("kb-*.json")):
            old, new = OLD.fullmatch(item_file.name), NEW.fullmatch(item_file.name)
            if not old and not new:
                continue
            try:
                path = unlinked_path(self.ws, "_automation/pending/" + item_file.name)
                data = read_data(path.read_bytes())
                day = data.get("date") or (old[1] if old else None)
                if old and old[1] != day:
                    raise ValueError("日期不一致")
                items = data["items"] if old else [data]
                if not isinstance(items, list):
                    raise ValueError("items 不是数组")
            except (KeyError, OSError, ValueError, TypeError, WriteError):
                warnings.append({"file": item_file.name, "reason": "文件损坏、日期不符或不安全，请人工检查"})
                continue
            for n, item in enumerate(items, 1):
                try:
                    row = self.candidate(item, day)
                    key = row["id"]
                    if new and key != new[1]:
                        raise ValueError("候选内容有变")
                    if item.get("covered") is True or (isinstance(item.get("covered"), str)
                                                       and item["covered"].strip().lower().endswith(".md")):
                        covered.add(key)
                    if key not in records or row["date"] < records[key]["date"]:
                        records[key] = row
                except (KeyError, ValueError, TypeError, WriteError):
                    # 旧任务的敏感内容、坏项和提示词正文不回显。
                    warnings.append({"file": item_file.name, "item": n, "reason": "候选格式、归属或敏感检查未通过"})
        return records, covered, warnings

    def backlog(self):
        rows, covered, warnings = self.scan()
        pending, unassigned, projects = [], [], {}
        for key, row in sorted(rows.items(), key=lambda pair: (pair[1]["date"], pair[0])):
            if key in covered:
                continue
            try:
                _, _, state = self.journal(key)
                if state.get("result") in FINAL:
                    continue
                project = row["project"] or state.get("assigned")
                if not project:
                    unassigned.append({"id": key, "date": row["date"], "target": row["target"]})
                elif not self.project:
                    projects[project] = projects.get(project, 0) + 1
                elif project == self.project:
                    result = state.get("result", "pending")
                    view = dict(row, project=project, status=result)
                    if result == "deferred":
                        view["reason"] = clean(state["history"][-1]["reason"], "reason")
                    pending.append(view)
            except (OSError, TypeError, KeyError, IndexError, ValueError, WriteError):
                warnings.append({"id": key, "reason": "处置记录需要人工检查"})
        return dict(project=self.project, count=len(pending) + sum(projects.values()), projects=projects,
                    pending=pending, unassigned=unassigned,
                    warnings=warnings, complete=not warnings,
                    note="按所有日期扫描。只处理本项目候选，未分配内容必须先核对归属。" if self.project
                    else "请用 --project 指定项目后查看候选。")

    def capture(self, args):
        row = self.candidate(dict(project=self.project, type=args.type, source=args.source,
                                  summary=args.summary, target=args.target), date.today().isoformat())
        key = row["id"]
        rows, covered, _ = self.scan()
        if key in rows:
            _, _, state = self.journal(key)
            return dict(result="unchanged", id=key, status="covered" if key in covered else state.get("result", "pending"))
        if args.apply:
            path = unlinked_path(self.ws, f"_automation/pending/kb-candidate-{key}.json")
            store_record(path, row)
        return dict(result="captured" if args.apply else "preview", **row)

    def verify_note(self, note):
        rel = normalize_rel(clean(note, "note", limit=500))
        if any(part.startswith(".") or part in ("_历史版本", "_待确认") for part in rel.split("/")):
            raise ValueError("采用时不能引用历史、草稿或其他隐藏目录")
        if self.infer_project(rel) not in (None, self.project):
            raise ValueError("不能以其他项目的笔记作为本项目落地回执")
        if not safe_join(self.vault, rel).is_file():
            raise ValueError("未找到落地笔记，先完成写入并回查")
        return rel

    def verify_adoption(self, row, rel):
        """强回执要求项目、现行正文、文件行依据和当前通道回查都一致。"""
        from types import SimpleNamespace
        from kb_memory import Library, evidence, parse
        import kb_find
        lib = Library(self.project)
        if not re.fullmatch(r"file:.+#L[1-9]\d*(?:-L?[1-9]\d*)?", row["source"]):
            raise ValueError("核实采用须有项目文件行依据。文字来源请保留待确认或人工复核。")
        if rel.rpartition("/")[0] != lib.base:
            raise ValueError("核实采用限于本项目正式记忆。")
        lib.allowed(rel)
        note = lib.note(rel)
        data = parse(note)
        if (data["project"] != self.project or data["status"] != "生效"
                or data["summary"] != row["summary"] or data["source"] != row["source"]
                or (data["review"] and date.fromisoformat(data["review"]) < date.today())):
            raise ValueError("笔记项目、摘要、来源、有效期或状态与候选不符。")
        digest = evidence(lib.root, row["source"], self.vault)
        if not digest or data["evidence"] != digest:
            raise ValueError("文件依据已变更，保留候选。")
        opts = SimpleNamespace(query=data["title"], rewrite=None, current=True, must=[],
                               state=None, tag=None, kind=None, path=rel, project=self.project,
                               max_chars=5000, k=3, include_excluded=False, heading=None, max_bytes=0)
        kb_find.bind(opts)
        found = kb_find.find(opts)
        if not any(x["path"] == rel and row["summary"] in x["text"] for x in found["hits"]):
            raise ValueError("当前通道未检出相同摘要，不登记核实采用。请检查检索通道和项目范围。")
        return dict(verified=True, revision=data["revision"], sourceDigest=digest, mode=lib.mode)

    def decide(self, args):
        key = args.id
        path, raw, state = self.journal(key)
        rows, covered, _ = self.scan()
        if key not in rows or key in covered:
            raise ValueError("候选不存在或已由同步任务覆盖")
        row = rows[key]
        project = row["project"] or state.get("assigned")
        if args.command == "assign":
            if project:
                if project == self.project:
                    return dict(id=key, result="unchanged")
                raise ValueError("该项已有归属，不能跨项目分派")
            state["assigned"] = self.project
            event = dict(result="assigned", project=self.project)
        else:
            if project != self.project:
                raise ValueError("归属不匹配或尚未分派。先核对项目，未分派项用 assign 明确归属。")
            event = dict(result=args.result, reason=clean(args.reason, "reason"), project=self.project)
            if getattr(args, "verified", False) and args.result != "adopted":
                raise ValueError("--verified 仅用于核实采用。")
            if args.result == "adopted":
                if not args.note:
                    raise ValueError("采用时必须指定 --note 和已核实的落地笔记路径")
                event["note"] = self.verify_note(args.note)
                if getattr(args, "verified", False):
                    event.update(self.verify_adoption(row, event["note"]))
            elif args.note:
                raise ValueError("仅 adopted 使用 --note")
            history = state["history"]
            if history and {k: v for k, v in history[-1].items() if k != "at"} == event:
                return dict(id=key, result="unchanged", status=state["result"])
            if state.get("result") in FINAL:
                raise ValueError("该项已完成处置，不能覆盖原回执")
            state["result"] = args.result
        if args.apply:
            state["history"].append(dict(event, at=now()))
            store_record(path, state, raw)
        return dict(id=key, result="recorded" if args.apply else "preview", decision=event)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("capture", "backlog", "assign", "decide"):
        p = sub.add_parser(name, allow_abbrev=False)
        p.add_argument("--project", help="项目名，轻量版默认使用绑定项目")
        if name != "backlog":
            p.add_argument("--apply", action="store_true", help="确认后提交。默认只预览")
        if name == "capture":
            p.add_argument("--summary", required=True)
            p.add_argument("--source", required=True)
            p.add_argument("--type", default="现状")
            p.add_argument("--target", default="")
        if name in ("assign", "decide"):
            p.add_argument("--id", required=True)
        if name == "decide":
            p.add_argument("--result", required=True, choices=("adopted", "rejected", "deferred"))
            p.add_argument("--reason", required=True)
            p.add_argument("--note")
            p.add_argument("--verified", action="store_true", help="核对现行摘要、文件行来源与检索。自动采用必须用此选项。")
    args = parser.parse_args()
    try:
        q = Queue(args.project)
        if args.command == "backlog":
            payload = q.backlog()
        elif not q.project:
            raise ValueError("请用 --project 给出项目名")
        elif args.command == "capture":
            payload = q.capture(args)
        else:
            payload = q.decide(args)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    except (OSError, TypeError, ValueError, KeyError, AttributeError, IndexError, WriteError, SQLiteError, SystemExit) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
