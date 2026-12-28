#!/usr/bin/env python3
"""只按明确授权提取指定日期的项目会话片段。默认预览，不扫描会话。"""
from __future__ import annotations
import argparse
from datetime import date, datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import re
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from kb_config import workspace_root, config_path, validate
from kb_write import unlinked_path, atomic_write, WriteError
from kb_memory import SECRET

TASK_MARKERS = ("这是用户选择的项目维护任务", "check_workday.py", "kb-toolkit:session:start",
                "知识库迭代审核」任务", "知识库全量审核」任务")


def tz(name):
    if not name or name == "local":
        return None
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if name == "Asia/Shanghai":
            return timezone(timedelta(hours=8))
        raise ValueError("系统缺少对应时区，请核对 diary.timezone。") from None


def module(ws):
    path = unlinked_path(ws, "_automation/tools/kb_history_reader.py")
    if not path.is_file():
        raise ValueError("受限会话读取器缺失，请更新工作区工具。未调用旧采集脚本。")
    spec = importlib.util.spec_from_file_location("kb_daily_reader", path)
    reader = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reader)
    return reader


def authorized(cwd, root):
    if not isinstance(cwd, str) or not cwd.strip():
        return False
    try:
        p = Path(cwd)
        return p.is_absolute() and p.resolve() == root
    except (OSError, ValueError, RuntimeError):
        return False


def source_text(reader, payload, limit):
    parts = payload.get("content")
    if not isinstance(parts, list):
        return ""
    values = [b.get("text", "") for b in parts if isinstance(b, dict)
              and b.get("type") in ("input_text", "output_text", "text") and isinstance(b.get("text"), str)]
    text = "\n".join(values).strip()
    if text.startswith(("# AGENTS.md instructions for", "<environment_context>", "<permissions", "<app-context>")):
        return ""
    text = reader.clean_injected(text)
    if SECRET.search(text):
        return ""
    return text[:limit] + ("…" if len(text) > limit else "")


def codex(reader, day, root, limit, count, everything, coverage):
    # 仅检查目标日及前两日的分区，加上跨时区的后一日。先判定工作区，再解析对话。
    base = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve() / "sessions"
    if not base.is_dir():
        coverage.append("Codex 会话目录不可用。")
        return []
    rows = []
    for delta in (0, -1, -2, 1):
        group = day + timedelta(days=delta)
        folder = unlinked_path(base, group.strftime("%Y/%m/%d"))
        for item in sorted(folder.glob("*.jsonl")):
            if item.resolve() != item or not item.is_file():
                continue
            notes, active, skip = [], False, False
            try:
                with item.open(encoding="utf-8-sig") as stream:
                    for line in stream:
                        if not line.strip():
                            continue
                        obj = json.loads(line)
                        if not isinstance(obj, dict):
                            continue
                        pl = obj.get("payload") or {}
                        if not isinstance(pl, dict):
                            continue
                        event = obj.get("type")
                        if event == "session_meta":
                            active = everything or authorized(pl.get("cwd"), root)
                            if not active or pl.get("source") == "subagent" or isinstance(pl.get("source"), dict):
                                skip = True
                                break
                            continue
                        if event == "turn_context" and pl.get("cwd") and not everything:
                            active = authorized(pl.get("cwd"), root)
                            continue
                        if not active or event != "response_item" or pl.get("type") != "message":
                            continue
                        role = pl.get("role")
                        if role not in ("user", "assistant") or pl.get("phase") == "commentary":
                            continue
                        dt = reader.to_cst(obj.get("timestamp"))
                        if not dt or dt.date() != day:
                            continue
                        text = source_text(reader, pl, limit)
                        if role == "user" and any(k in text for k in TASK_MARKERS):
                            skip = True
                            break
                        if text:
                            notes.append(dict(t=dt.strftime("%H:%M"), role=role, model="", text=text))
                            if len(notes) >= count:
                                coverage.append("有会话达到消息上限。")
                                break
            except (OSError, ValueError, UnicodeError, RuntimeError):
                coverage.append("有会话格式不兼容或不可读，已跳过。")
                continue
            if skip or not notes:
                continue
            rows.append(dict(id=item.stem, name="Codex 项目会话", model="", first=notes[0]["t"],
                             last=notes[-1]["t"], userTurns=sum(m["role"] == "user" for m in notes),
                             messageCount=len(notes), messages=notes))
    coverage.append("Codex 按开始日期查目标日前两日至次日的分区。更早开始的长会话可能未覆盖。")
    return rows


def scoped_data(ws, cfg, day, limit, count):
    reader = module(ws)
    diary = cfg["diary"]
    reader.CST = tz(diary.get("timezone", "Asia/Shanghai"))
    root = Path(cfg.get("memory", {}).get("root") or ws).resolve()
    everything = diary.get("scope") == "all"
    sources = set(diary["sources"])
    if "codebuddy" in sources:
        sources.update(("ide", "cli"))
    coverage = []
    hashes = diary.get("workspaceHashes") or []
    if not isinstance(hashes, list) or not all(isinstance(n, str) for n in hashes):
        raise ValueError("diary.workspaceHashes 须为已核实的 IDE 工作区标识数组。")

    def group_allowed(name, folder):
        if Path(folder).resolve() != Path(folder):
            return False
        if everything or name in hashes:
            return True
        path = Path(folder) / "index.json"
        if path.resolve() == path and path.is_file():
            meta = reader.read_json(str(path))
            if isinstance(meta, dict) and any(authorized(meta.get(k), root) for k in ("cwd", "workspaceRoot", "workspacePath")):
                return True
        coverage.append("IDE 中有无法确认本项目归属的会话组，已跳过。")
        return False

    def file_allowed(row, path):
        workbuddy = any(p.casefold() in (".workbuddy", "workbuddy") for p in Path(path).parts)
        if workbuddy:
            kind = "workbuddy"
        elif str(row.get("source") or row.get("channel") or "").lower() == "wechat":
            kind = "wechat"
        else:
            kind = "cli"
        if kind not in sources:
            return False
        if everything:
            return True
        return any(authorized(row.get(k), root) for k in ("cwd", "workspaceRoot", "workspacePath", "projectPath"))

    reader.GROUP_ALLOWED = group_allowed
    reader.FILE_ALLOWED = file_allowed
    if "ide" in sources:
        reader.ROOTS = reader._platform_history_roots()
    if sources.intersection(("cli", "workbuddy", "wechat")):
        for folder in reader._platform_jsonl_roots():
            workbuddy = any(p.casefold() in (".workbuddy", "workbuddy") for p in Path(folder).parts)
            if ("workbuddy" in sources if workbuddy else bool(sources.intersection(("cli", "wechat")))):
                reader.JSONL_ROOTS.append(folder)
        coverage.append("缺少项目归属的命令行消息在 workspace 范围内跳过。")
    result = reader.collect(day.isoformat(), limit, count)
    if "codex" in sources:
        rows = codex(reader, day, root, limit, count, everything, coverage)
        if rows:
            result["workspaces"].append({"hash":"codex", "conversations":rows})
    if "manual" in sources:
        coverage.append("手动提供的材料由 Agent 在获准范围内单独核对。")
    cleaned = []
    for group in result["workspaces"]:
        convs = []
        for item in group["conversations"]:
            messages = [m for m in item["messages"] if not SECRET.search(m["text"])]
            if not messages or any(k in item.get("name", "") for k in reader.SKIP_NAME_KEYWORDS):
                continue
            if any(k in m["text"] for m in messages if m["role"] == "user" for k in TASK_MARKERS):
                continue
            item.update(messages=messages, messageCount=len(messages),
                        userTurns=sum(m["role"] == "user" for m in messages))
            if SECRET.search(item.get("name", "")):
                item["name"] = "项目会话"
            convs.append(item)
        if convs:
            cleaned.append(dict(hash=group["hash"], conversations=convs))
    result["workspaces"] = cleaned
    result["skipped"] = [{"reason": "已排除自动运行的会话"} for _ in result["skipped"]]
    result["coverage"] = sorted(set(coverage))
    conversations = [c for g in cleaned for c in g["conversations"]]
    result["stats"] = dict(conversations=len(conversations), workspaces=len(cleaned),
                           codexConversations=sum(len(g["conversations"]) for g in cleaned if g["hash"] == "codex"),
                           userMessages=sum(c["userTurns"] for c in conversations),
                           assistantMessages=sum(c["messageCount"] - c["userTurns"] for c in conversations))
    return result


def main(legacy=False):
    ap = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    ap.add_argument("--date", type=date.fromisoformat)
    ap.add_argument("--max-chars", type=int, default=1000)
    ap.add_argument("--max-msgs", type=int, default=120)
    ap.add_argument("--apply", action="store_true")
    if legacy:
        ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    try:
        ws = workspace_root()
        config = unlinked_path(ws, ".codebuddy/kb-config.json")
        if config_path() != config or not config.is_file():
            raise ValueError("采集器只使用本工作区已确认的配置。")
        cfg = json.loads(config.read_text(encoding="utf-8-sig"))
        errors, _ = validate(cfg)
        if errors:
            raise ValueError("配置未通过校验，请运行 validate。")
        diary = cfg["diary"]
        if not diary.get("enabled") or diary.get("crossSession") is not True or not diary.get("sources"):
            print(json.dumps(dict(result="disabled", scanned=False, note="未启用会话来源，不读取或复用旧摘录。"), ensure_ascii=False))
            return 0
        if not (1 <= args.max_chars <= 10000 and 1 <= args.max_msgs <= 500):
            raise ValueError("请设置每条 1–10000 字和每会话 1–500 条的上限。")
        day = args.date or datetime.now(tz(diary.get("timezone", "Asia/Shanghai"))).date()
        info = dict(result="preview", date=day.isoformat(), scope=diary["scope"], sources=diary["sources"],
                    scanned=False, note="获准后仅在库外保留指定日期的受限摘录，禁止把聊天原文写入笔记。")
        if legacy or args.apply:
            # 旧部署可能仍在使用原有摘录，不能让两个独立入口相互覆盖。
            prefix = "_automation/inbox/" if legacy else "_automation/inbox/collect/"
            target = unlinked_path(ws, prefix + day.isoformat() + ".json")
            if legacy and args.out:
                target = unlinked_path(args.out.expanduser().resolve(), target.name)
            if target.is_relative_to(Path(cfg["vault"]["path"]).resolve()):
                raise ValueError("会话摘录应保存在知识库以外。")
            before = target.read_bytes() if target.is_file() else None
            result = scoped_data(ws, cfg, day, args.max_chars, args.max_msgs)
            raw = (json.dumps(result, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
            if SECRET.search(raw.decode("utf-8")):
                raise ValueError("摘录包含疑似凭据，未写入。请核对已授权来源。")
            atomic_write(target, raw, expected=before)
            info.update(result="collected", scanned=True, stats=result["stats"], coverage=result["coverage"], file=str(target))
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, KeyError, OSError, TypeError, WriteError, ImportError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
