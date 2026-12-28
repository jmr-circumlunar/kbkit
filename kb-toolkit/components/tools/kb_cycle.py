"""定时维护对账。对比应执行日和实际报告，单列待审核、证据变化与遗留任务。"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

from kb_config import config_path, load, workspace_root
from kb_memory import Library, check_secret, query
from kb_queue import Queue, store_record
from kb_schedule import TASKS, get_item, managed, stamp
from kb_write import WriteError, sha, unlinked_path

RESULTS = ("done", "no-change", "partial", "skipped")
FOLDER = "_automation/state/schedule-reports/"
LOG = "_automation/state/schedule-runs/"
RUN_ID = re.compile("[0-9a-f]{32}")


def active_since(item):
    key = "verifiedAt" if item["provider"] == "codex" else "registeredAt"
    if not item.get("enabled") or item.get("status") != ("bound" if key == "verifiedAt" else "registered"):
        raise ValueError("任务未启用或没有登记。")
    if key == "verifiedAt" and not item.get("automationId"):
        raise ValueError("缺少客户端任务编号。")
    return datetime.fromisoformat(item[key]).astimezone().replace(tzinfo=None)


def binding(item):
    fields = ("id", "root", "vault", "name", "automationId", "provider", "project", "channel",
              "policy", "schedule", "time", "verifiedAt", "registeredAt")
    return sha(json.dumps([item.get(k) for k in fields], ensure_ascii=False).encode())


def due(item, day):
    hour = time.fromisoformat(item["time"])
    if datetime.combine(day, hour) < active_since(item):
        return False
    if item["id"] == "full":
        return day.weekday() == 6
    return not (item["id"] == "audit" and "BYDAY=" in item["schedule"] and day.weekday() == 6)


def report(ws, item, day, name):
    if not isinstance(name, str) or not re.fullmatch(
            re.escape(day.isoformat()) + r"-(?:[01]\d|2[0-3])[0-5]\d[0-5]\d-" + item["id"] + r"\.md", name):
        raise ValueError("报告须为 YYYY-MM-DD-HHMMSS-任务名.md，仅给出文件名。")
    path = unlinked_path(ws, FOLDER + name)
    if not path.is_file() or not 0 < path.stat().st_size <= 524288:
        raise ValueError("未找到有效报告或超过 512 KiB。")
    if path.resolve().is_relative_to(Path(item["vault"]).resolve()):
        raise ValueError("运行报告不能写入知识库。")
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    check_secret(text)
    if text.splitlines()[0].strip() != f"# {item['project']} · {item['id']} · {day}":
        raise ValueError("报告第一行应含绑定的项目、任务名与日期。")
    parts = re.split(r"(?m)^##[ \t]+(.+?)[ \t]*\r?$", text)
    sections = dict(zip(parts[1::2], parts[2::2]))
    if not all(sections.get(h, "").strip() for h in ("依据", "结果", "待办")):
        raise ValueError("报告须有三个非空二级标题，分别为依据、结果、待办。")
    return sha(raw)


def receipt_file(ws, key, day, rid):
    if key not in TASKS or not RUN_ID.fullmatch(rid):
        raise ValueError("任务或运行编号不正确。")
    return unlinked_path(ws, f"{LOG}{day}-{key}-{rid}.json")


def read_run(ws, item, day, rid):
    file = receipt_file(ws, item["id"], day, rid)
    data = json.loads(file.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or (data.get("runId"), data.get("task"), data.get("day"), data.get("binding")) != (
            rid, item["id"], day.isoformat(), binding(item)) or data.get("result") not in RESULTS:
        raise ValueError("任务、日期、运行编号或配置已变化。")
    datetime.fromisoformat(data["closedAt"])
    if report(ws, item, day, data["report"]) != data["sha256"]:
        raise ValueError("报告已变化，请复核。")
    return data


def close(ws, cfg, args):
    item = get_item(ws, cfg, args.task)
    day = date.fromisoformat(args.report[:10])
    active_since(item)
    if day > date.today():
        raise ValueError("不得为未来日期签收。")
    digest = report(ws, item, day, args.report)
    if args.run_id is not None:
        if item["provider"] != "windows":
            raise ValueError("客户端任务请省略 --run-id。")
        started = unlinked_path(ws, f"_automation/state/schedule-{args.task}.json")
        run = json.loads(started.read_text(encoding="utf-8-sig"))
        when = datetime.fromisoformat(run["startedAt"])
        if (run.get("id") != args.task or run.get("runId") != args.run_id
                or run.get("status") != "started" or day != when.date()
                or unlinked_path(ws, FOLDER + args.report).stat().st_mtime < when.timestamp()):
            raise ValueError("当前执行器编号、日期或报告时间不符合。")
    elif not due(item, day):
        raise ValueError("日期不在当前任务已登记的执行日内。")
    rid = args.run_id or sha(args.report.encode())[:32]
    path = receipt_file(ws, args.task, day, rid)
    if path.exists():
        old = read_run(ws, item, day, rid)
        if (old["sha256"], old["result"], old["report"]) != (digest, args.result, args.report):
            raise ValueError("运行编号已使用，保留原回执。")
        return dict(action="unchanged", runId=rid)
    data = dict(task=args.task, day=day.isoformat(), runId=rid, report=args.report, binding=binding(item),
                result=args.result, sha256=digest, closedAt=stamp())
    if args.apply:
        store_record(path, data)
        read_run(ws, item, day, rid)
    return dict(action="recorded" if args.apply else "preview", receipt=data,
                note="已核对报告结构与版本。候选、来源及知识是否正确需单独验收。")


def report_status(ws, cfg, project, days, now=None):
    now = now or datetime.now()
    start = now.date() - timedelta(days=days)
    tasks = cfg.get("automations", {}).get("tasks") or []
    active, planned, invalid, missing, partial = [], [], [], [], []
    log = unlinked_path(ws, LOG.rstrip("/"))
    totals = Counter()
    for row in tasks:
        if not managed(row) or row.get("project") != project:
            continue
        key = row["id"]
        if not row.get("enabled"):
            planned.append(key)
            continue
        try:
            item = get_item(ws, cfg, key)
            active_since(item)
        except (KeyError, ValueError, TypeError):
            invalid.append(dict(task=key, reason="需核对任务绑定和启用日期"))
            continue
        active.append(key)
        for delta in range(days):
            day = start + timedelta(days=delta)
            if not due(item, day):
                continue
            totals["expected"] += 1
            valid = []
            for file in log.glob(f"{day}-{key}-*.json"):
                rid = file.stem.rsplit("-", 1)[-1]
                try:
                    valid.append(read_run(ws, item, day, rid))
                except (ValueError, TypeError, KeyError, OSError, WriteError, IndexError):
                    invalid.append(dict(task=key, day=str(day), reason="回执损坏、报告变化或绑定不符"))
            if not valid:
                missing.append(dict(task=key, day=str(day)))
                continue
            latest = max(valid, key=lambda r: datetime.fromisoformat(r["closedAt"]).timestamp())
            result = latest["result"]
            totals[result] += 1
            if result == "partial" or (result == "skipped" and key != "worklog"):
                partial.append(dict(task=key, day=str(day), result=result))
    return dict(start=str(start), through=str(now.date() - timedelta(days=1)), active=active,
                inactive=planned, unmanaged=sum(not managed(x) for x in tasks),
                expected=totals["expected"], done=totals["done"], noChange=totals["no-change"],
                skipped=totals["skipped"], missing=missing, partial=partial, invalid=invalid,
                basis="本机日期，最近已结束的完整自然日。客户端时区不同须另行核对。")


def queue_status(q, deep=False):
    summary = q.backlog()
    pending = summary["pending"]
    counts = Counter()
    track = []
    rows, covered, _ = q.scan()
    for key, row in rows.items():
        try:
            _, _, state = q.journal(key)
            if (row["project"] or state.get("assigned")) != q.project:
                continue
            if key in covered:
                counts["legacyCovered"] += 1
            elif state.get("result") == "adopted":
                event = state["history"][-1]
                if event.get("verified") is True and event.get("sourceDigest"):
                    counts["verified"] += 1
                    track.append((key, row, event))
                else:
                    counts["manual"] += 1
            elif state.get("result") == "rejected":
                counts["rejected"] += 1
        except (OSError, ValueError, WriteError, TypeError, KeyError, IndexError):
            counts["invalid"] += 1
    result = dict(open=len(pending), deferred=sum(r["status"] == "deferred" for r in pending),
                  oldest=pending[0]["date"] if pending else None, unassigned=len(summary["unassigned"]),
                  warnings=len(summary["warnings"]), verifiedAdoptions=counts["verified"],
                  manualAdoptions=counts["manual"], legacyCovered=counts["legacyCovered"],
                  rejected=counts["rejected"], invalid=counts["invalid"])
    if deep:
        lib = Library(q.project)
        review = query(lib, SimpleNamespace(cmd="review"))
        current, _ = lib.records()
        by_path = {r["path"]: r for r in current}
        changed = []
        for key, row, event in track:
            item = by_path.get(event.get("note"))
            if not item or item.get("warnings") or (
                    item["summary"], item["source"], item["evidence"], item["revision"]) != (
                    row["summary"], row["source"], event["sourceDigest"], event.get("revision")):
                changed.append(key)
        result.update(currentNotes=len(current), pendingDrafts=len(review["pending"]),
                      sourceAlerts=len(review["check_sources"]), skippedNotes=len(review["skipped"]),
                      navigation=review["navigation"]["status"], recheck=changed)
    return result


def status(ws, cfg, args):
    if not 1 <= args.days <= 90:
        raise ValueError("请输入 1–90 个完整自然日。")
    q = Queue(args.project)
    if not q.project:
        raise ValueError("请指定 --project。")
    runs = report_status(ws, cfg, q.project, args.days)
    candidates = queue_status(q, args.deep)
    todo = []
    if runs["missing"] or runs["partial"] or runs["invalid"]:
        todo.append("逐日核对缺报或部分完成的来源。补查获准的原始材料后再补回执。")
    if runs["unmanaged"]:
        todo.append("旧任务不在本轮管理范围，请另查原日志。")
    if candidates["open"] or candidates["unassigned"] or candidates["warnings"] or candidates["invalid"]:
        todo.append("用 backlog 核对所有日期的待办、未分派与异常项。")
    if candidates["manualAdoptions"] or candidates["legacyCovered"]:
        todo.append("人工和旧覆盖记录没有自动核实凭据，按需抽查。")
    if args.deep and (candidates["recheck"] or candidates["pendingDrafts"] or candidates["sourceAlerts"]
                      or candidates["skippedNotes"] or candidates["navigation"] != "ok"):
        todo.append("用 review 复核来源、草稿、版本与目录页。")
    return dict(project=q.project, mode=q.mode, schedule=runs, candidates=candidates, attention=todo,
                note="未启用的任务不计缺报。检查结果不能证明未知来源、未采集对话或知识语义的完整性。")


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    sub = p.add_subparsers(dest="cmd", required=True)
    check = sub.add_parser("status", help="只读对账，不运行任务")
    check.add_argument("--days", type=int, default=7)
    check.add_argument("--project")
    check.add_argument("--deep", action="store_true", help="另核对项目记忆、依据、版本及导航")
    finish = sub.add_parser("close", help="核对当前任务产出的 Markdown 摘要，默认预览")
    finish.add_argument("--task", required=True, choices=sorted(TASKS))
    finish.add_argument("--report", required=True, help="库外报告文件名，格式 YYYY-MM-DD-HHMMSS-任务名.md")
    finish.add_argument("--result", required=True, choices=RESULTS)
    finish.add_argument("--run-id", help="由本次执行器传入")
    finish.add_argument("--apply", action="store_true")
    args = p.parse_args()
    try:
        ws = workspace_root().resolve()
        if config_path().resolve() != unlinked_path(ws, ".codebuddy/kb-config.json"):
            raise ValueError("必须使用本项目配置。")
        cfg = load(config_path())
        result = status(ws, cfg, args) if args.cmd == "status" else close(ws, cfg, args)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, TypeError, KeyError, IndexError, OSError, AttributeError, WriteError) as exc:
        print(f"[ERR] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
