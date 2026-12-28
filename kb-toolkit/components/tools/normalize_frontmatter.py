#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""增量补齐已有笔记的 frontmatter，默认只预览。执行时保留原字段、正文和未知结构。

  python _automation/tools/kb.py normalize --dry-run
  python _automation/tools/kb.py normalize --apply

只补可由路径、原有日期或旧状态推得的字段。缺少依据的状态用“待确认”。
已生成并带有校验标记的项目记忆须通过项目记忆命令更新。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from check_gates import canonical, inventory, layout_dirs, target
from kb_write import WriteError, apply_operations, build_plan, sha

KIND_RULES = (
    (r"^20-经验/|^10-项目/[^/]+/经验/", "经验"),
    (r"^10-项目/[^/]+/方案/", "设计"),
    (r"^10-项目/[^/]+/过程/", "过程"),
    (r"^09-业务知识/|^10-项目/[^/]+/(代码|规则|项目全景)/", "现状"),
)
TYPE_RULES = (
    (r"^00-索引/|(^|/)00-[^/]+-索引\.md$", "index"),
    (r"^99-资产/_templates/", "config"),
    (r"^01-工作台/(日记/|自动化任务日志\.md$)", "log"),
    (r"^01-工作台/知识库审核/", "report"),
)
FIELD = re.compile(r"^([^\s:#\[\]\-][^:]*?):(?:\s*(.*))?$")
SIMPLE_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def state_progress(status: str) -> tuple[str, str]:
    """仅对明确的旧状态做有限映射。未知值不能作为结论已生效的证据。"""
    status = status.strip().strip("'\"").casefold()
    for names, state, progress in (
        (("暂缓", "暂停", "冻结"), "暂缓", ""),
        (("已废弃", "已下线", "deprecated", "已被取代"), "已被取代", ""),
        (("已终结", "归档完结"), "已终结", ""),
        (("已完成", "已交付", "complete"), "生效", "已交付"),
        (("已实施", "已上线", "validated", "已落地"), "生效", "已落地"),
        (("执行中", "进行中", "开发中", "设计中"), "待确认", "进行中"),
        (("未开始", "draft", "草案", "planned"), "待确认", "未开始"),
        (("生效", "active"), "生效", ""),
    ):
        if status in names:
            return state, progress
    return "待确认", ""


def normalize_file(rel: str, raw: str):
    """返回 (候选文本, 摘要)。跳过无有效头部、混合换行和机器托管笔记。"""
    if "<!-- kb-memory-v1 " in raw:
        return None
    eol = "\r\n" if "\r\n" in raw else "\n"
    if "\r" in raw.replace("\r\n", "") or (eol == "\r\n" and "\n" in raw.replace("\r\n", "")):
        return None
    lines = raw.split(eol)
    if len(lines) < 3 or lines[0].lstrip("\ufeff").strip() != "---":
        return None
    end = next((i for i in range(1, min(len(lines), 400)) if lines[i].rstrip() == "---"), None)
    if end is None:
        return None
    fields = {}
    for line in lines[1:end]:
        if not line or line[0].isspace() or line.startswith(("#", "-")):
            continue
        match = FIELD.match(line)
        if not match:
            return None
        key = match[1].strip().strip("'\"").casefold()
        if key in fields:
            return None
        fields[key] = (match[2] or "").strip().strip("'\"")
    if not fields:
        return None

    additions = {}

    def add(key, value, quoted=False):
        if key not in fields and value:
            additions[key] = json.dumps(value, ensure_ascii=False) if quoted else value
            fields[key] = value

    typ = next((v for p, v in TYPE_RULES if re.search(p, rel)), "note")
    add("type", typ)
    add("title", Path(rel).stem, quoted=True)
    state, progress = state_progress(fields.get("status", ""))
    if fields["type"] == "note":
        kind = next((v for p, v in KIND_RULES if re.search(p, rel)), "")
        add("kind", kind)
        if fields.get("kind") in ("设计", "过程"):
            add("progress", progress)
    if fields["type"] in ("index", "note", "log", "report", "dashboard"):
        add("state", state)
    project = re.match(r"^10-项目/([^/]+)/", rel)
    if project:
        add("project", project[1], quoted=True)
    date = fields.get("created") or fields.get("date") or ""
    if SIMPLE_DATE.fullmatch(date):
        add("created", date)
        add("updated", date)

    meta = {k: fields.get(k, "") for k in ("type", "kind", "state", "progress", "project")}
    meta.update(tagRemoved=0, moduleRemoved=0, added=list(additions))
    # 插在首行后，不重排原字段，也不会截断嵌套对象或多行值。
    lines[1:1] = [f"{k}: {v}" for k, v in additions.items()]
    return eol.join(lines), meta


def main() -> int:
    ap = argparse.ArgumentParser(description="仅补齐可推得的 frontmatter 字段，默认预览")
    ap.add_argument("--config", help="指定 kb-config.json")
    ap.add_argument("--vault", help="知识库目录（默认取 kb-config.json）")
    ap.add_argument("--workspace", help="事务记录工作区（默认取工具所在工作区）")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="预览变更，不写文件（默认）")
    mode.add_argument("--apply", action="store_true", help="执行变更并保留事务前副本")
    args = ap.parse_args()
    try:
        vault, cfg = target(args)
        if args.apply and (cfg.get("retrieval") or {}).get("mode") not in ("wiki", "index", None):
            raise ValueError("当前通道尚未迁移，请先核对配置。")
        dirs = layout_dirs(cfg)
        _, files = inventory(vault, cfg)
        ops = []
        for f in files:
            rel = f.relative_to(vault).as_posix()
            data = f.read_bytes()
            raw = data.decode("utf-8")
            result = normalize_file(canonical(rel, dirs), raw)
            if result is None or result[0] == raw:
                continue
            new_text, meta = result
            print(f"  {rel}  补充 {'、'.join(meta['added'])}")
            ops.append({"op": "replace", "path": rel, "content": new_text, "expected_hash": sha(data)})
        print(f"范围 {len(files)} 篇，拟补充 {len(ops)} 篇")
        if not args.apply:
            print("预览结束，未写入。核实后使用 --apply 执行")
        elif ops:
            plan = build_plan(vault, ops)
            receipt = apply_operations(vault, ops, plan["planHash"], workspace=args.workspace)
            print(f"已完成 {len(ops)} 篇，事务编号 {receipt['txnId']}")
        return 0
    except (OSError, ValueError, WriteError) as exc:
        print(f"[ERR] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
