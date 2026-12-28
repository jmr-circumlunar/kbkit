"""用自有题库复测本项目的 find。只输出编号与统计，失败或无法判定时退出码为 1。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

import kb_find as engine
from kb_search import SQLiteError, _path_key


def prepare(suite, args):
    if not isinstance(suite, list) or not 1 <= len(suite) <= 250:
        raise ValueError("评测文件须为含 1–250 道题的 JSON 数组。")
    seen = set()
    for row in suite:
        fields = {"id", "query", "expect", "contains", "empty", "forbid", "rewrite", "path",
                  "project", "state", "kind", "tag", "must", "heading", "current", "include_excluded"}
        if not isinstance(row, dict) or set(row) - fields:
            raise ValueError("评测题包含不支持的字段。")
        key = row.get("id")
        if not isinstance(key, str) or not re.fullmatch(r"[\w.-]{1,50}", key) or key in seen:
            raise ValueError("请给出不重复的短题号 id。")
        seen.add(key)
        for name in ("expect", "forbid", "must"):
            values = row.get(name, [])
            if not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values):
                raise ValueError(f"题 {key} 的 {name} 应为字符串数组。")
        if any(type(row.get(k, False)) is not bool for k in ("current", "include_excluded", "empty")):
            raise ValueError(f"题 {key} 的开关值应为 true 或 false。")
        if bool(row.get("expect")) == bool(row.get("empty")) or (row.get("empty") and "contains" in row):
            raise ValueError(f"题 {key} 应指定目标笔记 expect 或空结果 empty。")
        text = ("query", "rewrite", "contains", "heading", "path", "project", "kind", "state", "tag")
        if "query" not in row or any(not isinstance(row[k], str) or not row[k].strip() for k in text if k in row):
            raise ValueError(f"题 {key} 缺查询词或文本字段无效。")
        opts = dict(vars(args))
        opts.update({k: row.get(k) for k in text})
        opts.update(current=row.get("current", False), include_excluded=row.get("include_excluded", False),
                    must=row.get("must", []), json=True, max_bytes=0)
        case = SimpleNamespace(**opts)
        engine.controls(case)
        yield case, row


def evaluate(suite, args):
    cases = list(prepare(suite, args))
    engine.bind(args)
    rows = []
    refreshed = set()
    for case, spec in cases:
        for key in ("vault", "mode", "dirs", "settings", "index", "build_on_demand"):
            setattr(case, key, getattr(args, key))
        # 同一评测进程只在首次查询或需要扩大索引范围时刷新。
        if args.mode == "index" and (case.include_excluded in refreshed or True in refreshed):
            case.build_on_demand = False
        data = engine.find(case)
        refreshed.add(case.include_excluded)
        hits = data["hits"]
        allowed = {_path_key(p) for p in spec.get("expect", [])}
        blocked = tuple(_path_key(p) for p in spec.get("forbid", []))
        ranks = [(i + 1, r) for i, r in enumerate(hits) if _path_key(r["path"]) in allowed]
        rank = ranks[0][0] if ranks else None
        exact = (any(spec["contains"] in r["text"] for _, r in ranks)
                 if "contains" in spec else None)
        violation = any(_path_key(r["path"]).startswith(blocked) for r in hits)
        empty = spec.get("empty", False)
        incomplete = empty and not hits and bool(data["warnings"])
        passed = not violation and (not hits and not incomplete if empty else bool(rank) and exact is not False)
        rows.append(dict(id=spec["id"], rank=rank, negative=empty, evidence=exact, forbidden=violation,
                         passed=passed, inconclusive=incomplete, warnings=data["warnings"]))
    positive = [r for r in rows if not r["negative"]]
    n = len(positive)
    return {
        "mode": args.mode, "k": args.k, "cases": len(rows), "passed": sum(r["passed"] for r in rows),
        "positive": n, "top1": sum(r["rank"] == 1 for r in positive),
        "topK": sum(bool(r["rank"]) for r in positive),
        "mrrK": round(sum(1 / r["rank"] for r in positive if r["rank"]) / n, 4) if n else None,
        "evidenceCases": sum(r["evidence"] is not None for r in rows),
        "evidenceHits": sum(r["evidence"] is True for r in rows),
        "negativePassed": sum(r["negative"] and r["passed"] for r in rows),
        "forbiddenHits": sum(r["forbidden"] for r in rows),
        "inconclusive": sum(r["inconclusive"] for r in rows), "results": rows,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--file", required=True, type=Path)
    p.add_argument("--config")
    p.add_argument("-k", type=int, default=5)
    p.add_argument("--max-chars", type=int, default=600)
    args = p.parse_args()
    try:
        if args.file.stat().st_size > 1_048_576:
            raise ValueError("题库请控制在 1 MiB 以内。")
        data = evaluate(json.loads(args.file.read_text(encoding="utf-8-sig")), args)
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0 if data["passed"] == data["cases"] else 1
    except (ValueError, OSError, TypeError, KeyError, AttributeError, SQLiteError) as exc:
        print(f"[ERR] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
