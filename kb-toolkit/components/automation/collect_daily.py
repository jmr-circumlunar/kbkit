# -*- coding: utf-8 -*-
r"""
CodeBuddy 会话采集器（供「每晚 23:00 日记/工时定时任务」使用）

作用：按已授权来源和工作区范围，将指定日期内的项目会话，按「会话」聚合抽取
      人类可读的对话文本（只取 user / assistant，丢弃 tool 回包），
      输出为结构化 JSON，供 Agent 归纳成日记与工时清单。

用法：
    python collect_daily.py                          # 采集配置时区的今天
    python collect_daily.py --date 2026-10-12        # 采集指定日期
    python collect_daily.py --max-chars 800 --max-msgs 60

输出：
    <脚本目录>/inbox/YYYY-MM-DD.json

说明：
    - Windows 会话文件路径常超过 260 字符（MAX_PATH），统一用 \\?\ 前缀绕过
    - 只读操作，不修改任何原始文件。仅处理用户已授权的来源和范围。
"""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))

# CodeBuddy 历史根目录（按平台给候选；不存在的会在扫描时自动跳过）
def _config_extra_roots(key):
    """读取 kb-config.json 的 diary.extraRoots / diary.extraJsonlRoots（可选自定义会话根目录）。"""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        tools = here if os.path.basename(here) == "tools" else os.path.join(here, "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        import kb_config  # type: ignore
        cfg = kb_config.load(kb_config.config_path())
        diary = cfg.get("diary") or {}
        items = diary.get(key) or []
        if isinstance(items, list):
            return [os.path.expanduser(str(x)) for x in items if str(x).strip()]
    except Exception:
        pass
    return []


# CodeBuddy 历史根目录（按平台给候选；不存在的会在扫描时自动跳过）
def _platform_history_roots():
    home = os.path.expanduser("~")
    roots = []
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
        roots.append(os.path.join(local, "CodeBuddyExtension", "Data"))
    elif sys.platform == "darwin":
        roots += [
            os.path.join(home, "Library", "Application Support", "CodeBuddyExtension", "Data"),
            os.path.join(home, "Library", "Application Support", "CodeBuddy", "Data"),
        ]
    else:
        roots += [
            os.path.join(home, ".config", "CodeBuddyExtension", "Data"),
            os.path.join(home, ".local", "share", "CodeBuddyExtension", "Data"),
        ]
    roots += _config_extra_roots("extraRoots")
    return roots


ROOTS = []  # 由 kb_collect 在校验配置并获得授权后提供


# CLI / WorkBuddy 会话（JSONL 格式）——IDE history 索引之外的另一路会话来源
# 2026-10-29 补：10-28 采集结果为 0 条会话，根因就是漏了这两路
#   · .workbuddy/projects/**/*.jsonl  → WorkBuddy 会话（立项 skill 那条主线）
#   · .codebuddy/projects/**/*.jsonl  → CLI / 微信桥接会话
def _platform_jsonl_roots():
    home = os.path.expanduser("~")
    roots = [
        os.path.join(home, ".codebuddy", "projects"),
        os.path.join(home, ".workbuddy", "projects"),
    ]
    if sys.platform == "darwin":
        roots += [
            os.path.join(home, "Library", "Application Support", "CodeBuddy", "projects"),
            os.path.join(home, "Library", "Application Support", "WorkBuddy", "projects"),
        ]
    roots += _config_extra_roots("extraJsonlRoots")
    return roots


JSONL_ROOTS = []
GROUP_ALLOWED = lambda name, path: False
FILE_ALLOWED = lambda row, path: False

# JSONL 会话里属于「自动化任务自身」的噪声标记（命中即跳过，不计入工作内容）
# JSONL 会话里属于「自动化任务自身」的噪声识别
# ⚠ 只能用 ASCII 标记：CLI 落盘时把中文写成了 '?'（实测 prompt 首条消息的中文全是 0x3f），
#   中文标记一律命中不了。规则内 token 必须全部出现才跳过，避免误伤正常会话。
JSONL_SKIP_RULES = (
    ("check_workday.py", "WORKDAY"),  # 23:00 日记工时任务 / 22:00 代码同步任务
    ("plan_runner.py", "lease"),      # {{PROJECT_E}}-全域优化执行（个人项目 + 每小时跑）
)

# 已知噪声：定时任务自身的会话，不作为工作内容采集
SKIP_NAME_KEYWORDS = ("自动化任务", "定时任务-日记")


def long_path(p):
    """Windows 长路径前缀，绕过 260 字符限制"""
    if os.name != "nt":
        return p
    p = os.path.abspath(p)
    if p.startswith("\\\\?\\"):
        return p
    return "\\\\?\\" + p if len(p) >= 240 else p


def read_json(path):
    try:
        if os.path.realpath(path) != os.path.abspath(path):
            return None
        with open(long_path(path), "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return None


def to_cst(iso):
    if not iso or not isinstance(iso, str):
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(CST)
    except Exception:
        return None


def _text_from_content(c):
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        out = []
        for blk in c:
            if isinstance(blk, dict):
                v = blk.get("text")
                if not isinstance(v, str):
                    v = blk.get("content")
                if isinstance(v, str):
                    out.append(v)
            elif isinstance(blk, str):
                out.append(blk)
        return "\n".join(out)
    return ""


_INJECT_TAGS = (
    "system_reminder", "additional_data", "user_info", "rules", "memories",
    "agent_requestable_workspace_rules", "always_applied_workspace_rules",
    "agent_skills", "response_language", "content_policy", "communication",
    "tool_calling", "making_code_changes", "maximize_context_understanding",
    "maximize_parallel_tool_calls", "task_management", "inline_line_numbers",
    "code-explorer_subagent_usage", "editor_state", "ide_diagnostics",
    "environment_context", "INSTRUCTIONS", "permissions", "app-context", "skills_instructions",
)


def clean_injected(text):
    """删除 Hook / 系统注入的提示块，只保留人实际说的话"""
    if not text:
        return text
    import re

    for tag in _INJECT_TAGS:
        text = re.sub(rf"<{tag}\b[^>]*>.*?</{tag}>", "", text, flags=re.S | re.I)
    # 被截断而未闭合的注入块：从该标签起全部截掉
    text = re.sub(
        r"<(?:" + "|".join(_INJECT_TAGS) + r")\b[^>]*>.*$",
        "",
        text,
        flags=re.S | re.I,
    )
    return text.strip()


def extract_text(raw):
    """message 字段可能是 JSON 字符串（含 content 数组）或纯文本；顺带清掉注入块"""
    if not isinstance(raw, str):
        return ""
    s = raw.strip()
    if not s:
        return ""
    if s[0] in "{[":
        try:
            o = json.loads(s)
        except Exception:
            return clean_injected(s)
        if isinstance(o, dict):
            txt = _text_from_content(o.get("content"))
            if not txt:
                v = o.get("text")
                txt = v if isinstance(v, str) else ""
            return clean_injected(txt)
        if isinstance(o, list):
            return clean_injected(_text_from_content(o))
        return clean_injected(s)
    return clean_injected(s)


def model_of(msg):
    ex = msg.get("extra")
    if isinstance(ex, str):
        try:
            o = json.loads(ex)
        except Exception:
            return ""
        return o.get("modelName") or o.get("modelId") or ""
    return ""


def find_history_dirs(root, max_depth=4):
    """
    在 root 下最多 max_depth 层内找出所有名为 history 的目录。
    实际结构：Data\\<账号>\\CodeBuddyIDE\\<账号>\\history\\<会话组>\\<会话>\\messages
    用递归查找而非固定层级，避免编辑器版本变化导致路径失配。
    """
    found = []
    stack = [(root, 0)]
    while stack:
        cur, depth = stack.pop()
        if depth > max_depth:
            continue
        try:
            entries = list(os.scandir(cur))
        except OSError:
            continue
        for e in entries:
            try:
                if not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if e.name == "history":
                found.append(e.path)
            else:
                stack.append((e.path, depth + 1))
    return found


def iter_workspace_indexes():
    """产出 (会话组 hash, index.json 路径)"""
    for root in ROOTS:
        if not os.path.isdir(root):
            continue
        for hroot in find_history_dirs(root):
            try:
                groups = list(os.scandir(hroot))
            except OSError:
                continue
            for ws in groups:
                if not ws.is_dir(follow_symlinks=False) or not GROUP_ALLOWED(ws.name, ws.path):
                    continue
                idx = os.path.join(ws.path, "index.json")
                if os.path.isfile(idx):
                    yield ws.name, idx


def _jsonl_ts(v):
    """JSONL 里的 timestamp 是 epoch 毫秒；少数为 ISO 串"""
    if isinstance(v, (int, float)):
        try:
            return datetime.fromtimestamp(v / 1000, CST)
        except Exception:
            return None
    return to_cst(v)


def _jsonl_text(msg, limit):
    """从 JSONL 消息对象里取正文，并清掉注入块"""
    parts = []
    c = msg.get("content")
    if isinstance(c, str):
        parts.append(c)
    elif isinstance(c, list):
        for b in c:
            if isinstance(b, dict):
                t = b.get("text") or b.get("content")
                if isinstance(t, str):
                    parts.append(t)
            elif isinstance(b, str):
                parts.append(b)
    s = clean_injected("\n".join(p for p in parts if p))
    if not s:
        return ""
    return s[:limit] + ("…" if len(s) > limit else "")


def collect_jsonl(date_str, max_chars, max_msgs):
    """采集 JSONL 会话目录中指定日期的消息

    返回 (会话列表, 跳过列表, user 消息数, assistant 消息数)
    """
    day = datetime.strptime(date_str, "%Y-%m-%d").date()
    # 只看近期被改动的文件，避免每晚全量扫描全部历史会话
    cutoff = datetime.combine(day, datetime.min.time(), tzinfo=CST).timestamp() - 86400
    sessions = []
    skipped = []
    n_user = n_asst = 0

    for root in JSONL_ROOTS:
        if not os.path.isdir(root):
            continue
        for base, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d != "tool-results"]
            for fn in files:
                if not fn.endswith(".jsonl"):
                    continue
                path = os.path.join(base, fn)
                if os.path.realpath(path) != os.path.abspath(path):
                    continue
                try:
                    if os.path.getmtime(path) < cutoff:
                        continue
                except OSError:
                    continue

                msgs = []
                first_ts = last_ts = None
                try:
                    fh = open(long_path(path), "r", encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                with fh:
                    for line in fh:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            o = json.loads(line)
                        except Exception:
                            continue
                        if not isinstance(o, dict):
                            continue
                        if not FILE_ALLOWED(o, path):
                            continue
                        role = o.get("role")
                        if role not in ("user", "assistant"):
                            continue
                        ts = _jsonl_ts(o.get("timestamp"))
                        if not ts or ts.date() != day:
                            continue
                        txt = _jsonl_text(o, max_chars)
                        if not txt:
                            continue
                        if first_ts is None:
                            first_ts = ts
                        last_ts = ts
                        msgs.append(
                            {
                                "t": ts.strftime("%H:%M"),
                                "role": role,
                                "model": "",
                                "text": txt,
                            }
                        )
                if not msgs:
                    continue

                # 自动化任务自身的会话（{{PROJECT_E}}/夜间任务）不计入工作内容
                head = " ".join(m["text"] for m in msgs if m["role"] == "user")[:1200]
                hit = None
                for rule in JSONL_SKIP_RULES:
                    if all(tok in head for tok in rule):
                        hit = "+".join(rule)
                        break
                if hit:
                    skipped.append({"id": fn[:-6], "name": path, "reason": "自动化任务会话（%s）" % hit})
                    continue

                msgs.sort(key=lambda m: m["t"])
                if len(msgs) > max_msgs:
                    msgs = msgs[:max_msgs]
                u = sum(1 for m in msgs if m["role"] == "user")
                n_user += u
                n_asst += len(msgs) - u
                sessions.append(
                    {
                        "id": fn[:-6],
                        "name": "JSONL 会话 " + os.path.basename(base),
                        "model": "",
                        "first": first_ts.strftime("%m-%d %H:%M") if first_ts else "",
                        "last": last_ts.strftime("%m-%d %H:%M") if last_ts else "",
                        "userTurns": u,
                        "messageCount": len(msgs),
                        "messages": msgs,
                    }
                )
    return sessions, skipped, n_user, n_asst


def _dir_touched_in(mdir, ts_from, ts_to):
    """
    用文件 mtime 粗筛：目录下**有任意文件**的写入时间落在 [ts_from, ts_to] 内 → 可能含当日消息。

    为什么需要：兜底遍原本对 227 个会话目录全量读 json，实测单次采集 750 秒（12.5 分钟），
    仅加「>= 目标日起点」的宽松判据仍要 301 秒 —— 因为大量目录在目标日之后几天又写过。
    消息文件是一次性写入的，mtime 与消息产生时间同一天，因此用**目标日 ± 1 天**的区间足够准。

    保守性：拿不到 mtime、或目录为空 → 返回 True（宁可多读，不可漏采）。
    """
    try:
        fns = os.listdir(mdir)
    except OSError:
        return True
    if not fns:
        return True
    for fn in fns:
        if not fn.endswith(".json"):
            continue
        try:
            mt = os.path.getmtime(os.path.join(mdir, fn))
        except OSError:
            return True
        if ts_from <= mt <= ts_to:
            return True
    return False


def iter_conv_dirs(day=None):
    """
    产出 (会话组 hash, 会话目录路径, 会话 id) —— **不看 index.json**。

    2026-11-16 新增：采集器原来只信 <会话组>/index.json 里的 conversations 清单，
    索引漏收录或 lastMessageAt 不准则整段会话漏采（已连续 7 次复现：11-12 漏掉 00f9003d，
    120 条 user/assistant 消息，正是{{PROJECT_D}}主线）。这里直接遍历
    history/<会话组>/<会话>/ 目录，让「目录里真的存在消息」成为采集依据。

    传入 day 时用 mtime 粗筛，把「读所有 json」降为「只读可能相关的目录」。
    """
    ts_from = ts_to = None
    if day is not None:
        ts_from = datetime.combine(day, datetime.min.time()).replace(tzinfo=CST).timestamp()
        # 容差 +1 天：覆盖跨零点写入与落盘延迟
        ts_to = ts_from + 86400 * 2
    for root in ROOTS:
        if not os.path.isdir(root):
            continue
        for hroot in find_history_dirs(root):
            try:
                groups = list(os.scandir(hroot))
            except OSError:
                continue
            for ws in groups:
                try:
                    if not ws.is_dir(follow_symlinks=False) or not GROUP_ALLOWED(ws.name, ws.path):
                        continue
                except OSError:
                    continue
                try:
                    convs = list(os.scandir(ws.path))
                except OSError:
                    continue
                for cd in convs:
                    try:
                        if not cd.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    mdir = os.path.join(cd.path, "messages")
                    if not os.path.isdir(mdir) or os.path.realpath(mdir) != os.path.abspath(mdir):
                        continue
                    if ts_from is not None and not _dir_touched_in(mdir, ts_from, ts_to):
                        continue
                    yield ws.name, cd.path, cd.name


def collect_conv_dir(mdir, cid, day, max_chars, max_msgs, name="", model_id=""):
    """
    从一个会话的 messages 目录构建会话对象。
    返回 (conv | None, user 条数, assistant 条数)。

    与索引路径**共用同一套解析**（extract_text / clean_injected / model_of），
    不引入第二套口径；name 为空时用首条 user 消息的前 30 字兜底（索引漏收录的会话没有可读名）。
    """
    if not os.path.isdir(mdir) or os.path.realpath(mdir) != os.path.abspath(mdir):
        return None, 0, 0
    msgs = []
    try:
        files = sorted(os.listdir(mdir))
    except OSError:
        return None, 0, 0
    first_ts = None
    for fn in files:
        if not fn.endswith(".json"):
            continue
        if len(msgs) >= max_msgs:
            break
        j = read_json(os.path.join(mdir, fn))
        if not isinstance(j, dict):
            continue
        role = j.get("role")
        if role not in ("user", "assistant"):
            continue
        ts = to_cst(j.get("createdAt"))
        if not ts or ts.date() != day:
            continue
        txt = extract_text(j.get("message", "")).strip()
        if not txt:
            continue
        if first_ts is None:
            first_ts = ts
        msgs.append(
            {
                "t": ts.strftime("%H:%M"),
                "role": role,
                "model": model_of(j),
                "text": txt[:max_chars] + ("…" if len(txt) > max_chars else ""),
            }
        )
    if not msgs:
        return None, 0, 0
    u = sum(1 for m in msgs if m["role"] == "user")
    msgs.sort(key=lambda m: m["t"])
    if not name:
        first_user = next((m["text"] for m in msgs if m["role"] == "user"), "")
        name = (first_user[:30] + "…") if len(first_user) > 30 else (first_user or cid)
    conv = {
        "id": cid,
        "name": name,
        "model": model_id or next((m["model"] for m in msgs if m["model"]), ""),
        "first": first_ts.strftime("%m-%d %H:%M") if first_ts else "",
        "last": "",
        "userTurns": u,
        "messageCount": len(msgs),
        "messages": msgs,
    }
    return conv, u, len(msgs) - u


def collect(date_str, max_chars, max_msgs):
    day = datetime.strptime(date_str, "%Y-%m-%d").date()
    result = {
        "date": date_str,
        "generatedAt": datetime.now(CST).isoformat(timespec="seconds"),
        "workspaces": [],
        "skipped": [],
        "stats": {},
    }
    n_user = n_asst = 0

    seen = set()  # (ws_hash, cid) —— 索引路径已处理的会话，兜底遍据此去重
    for ws_hash, idx_path in iter_workspace_indexes():
        meta = read_json(idx_path)
        if not isinstance(meta, dict) or not isinstance(meta.get("conversations"), list):
            continue
        convs = []
        for c in meta["conversations"]:
            if not isinstance(c, dict):
                continue
            cid = c.get("id")
            name = c.get("name") or ""
            if not isinstance(cid, str) or cid in ("", ".", "..") or "/" in cid or "\\" in cid or ":" in cid:
                continue
            # ⚠ 不在这里记 seen：index.json 的 lastMessageAt 可能不准，
            # 会话会被误判「当日不活跃」而跳过；它仍应交给下面的兜底遍按真实消息判定。
            first = to_cst(c.get("createdAt"))
            last = to_cst(c.get("lastMessageAt"))
            active_today = bool(
                (first and first.date() == day) or (last and last.date() == day)
            )
            if not active_today:
                continue
            if any(k in name for k in SKIP_NAME_KEYWORDS):
                seen.add((ws_hash, cid))
                result["skipped"].append({"id": cid, "name": name, "reason": "自身任务会话"})
                continue

            mdir = os.path.join(os.path.dirname(idx_path), cid, "messages")
            if not os.path.isdir(mdir) or os.path.realpath(mdir) != os.path.abspath(mdir):
                continue

            msgs = []
            for fn in sorted(os.listdir(mdir)):
                if not fn.endswith(".json"):
                    continue
                if len(msgs) >= max_msgs:
                    break
                j = read_json(os.path.join(mdir, fn))
                if not isinstance(j, dict):
                    continue
                role = j.get("role")
                if role not in ("user", "assistant"):
                    continue
                ts = to_cst(j.get("createdAt"))
                if not ts or ts.date() != day:
                    continue
                txt = extract_text(j.get("message", "")).strip()
                if not txt:
                    continue
                msgs.append(
                    {
                        "t": ts.strftime("%H:%M"),
                        "role": role,
                        "model": model_of(j),
                        "text": txt[:max_chars] + ("…" if len(txt) > max_chars else ""),
                    }
                )

            if not msgs:
                continue

            u = sum(1 for m in msgs if m["role"] == "user")
            n_user += u
            n_asst += len(msgs) - u
            msgs.sort(key=lambda m: m["t"])
            seen.add((ws_hash, cid))  # 只有真正产出了会话才记为已处理
            convs.append(
                {
                    "id": cid,
                    "name": name,
                    "model": c.get("selectedModelId") or "",
                    "first": first.strftime("%m-%d %H:%M") if first else "",
                    "last": last.strftime("%m-%d %H:%M") if last else "",
                    "userTurns": u,
                    "messageCount": len(msgs),
                    "messages": msgs,
                }
            )

        convs.sort(key=lambda x: x["first"])
        if convs:
            result["workspaces"].append({"hash": ws_hash, "conversations": convs})

    # ---- 第一路兜底：目录里真实存在、但 index.json 未收录的会话 ----
    # 判据是「messages 目录里真有当日消息」，而不是「索引说它有」。
    # 这修的正是连续 7 次复现的漏采（11-12 漏掉 00f9003d / 678 个事件）。
    recovered = []
    ws_map = {w["hash"]: w for w in result["workspaces"]}
    for ws_hash, cdir, cid in iter_conv_dirs(day):
        if (ws_hash, cid) in seen:
            continue
        seen.add((ws_hash, cid))
        conv, u, a = collect_conv_dir(
            os.path.join(cdir, "messages"), cid, day, max_chars, max_msgs
        )
        if not conv:
            continue
        if ws_hash not in ws_map:
            ws_map[ws_hash] = {"hash": ws_hash, "conversations": []}
            result["workspaces"].append(ws_map[ws_hash])
        ws_map[ws_hash]["conversations"].append(conv)
        n_user += u
        n_asst += a
        recovered.append({"id": cid, "ws": ws_hash, "messages": conv["messageCount"]})
    if recovered:
        # 索引漏收录的会话清单 —— 让「漏采」这件事可观测，而不是静默少算
        result["recoveredFromDirs"] = recovered
        for w in result["workspaces"]:
            w["conversations"].sort(key=lambda x: x["first"])

    # ---- 第二路来源：CLI / WorkBuddy 的 JSONL 会话（IDE history 索引覆盖不到）----
    jl_sessions, jl_skipped, jl_user, jl_asst = collect_jsonl(date_str, max_chars, max_msgs)
    if jl_sessions:
        jl_sessions.sort(key=lambda x: x["first"])
        result["workspaces"].append({"hash": "jsonl", "conversations": jl_sessions})
    result["skipped"].extend(jl_skipped)
    n_user += jl_user
    n_asst += jl_asst

    result["stats"] = {
        "userMessages": n_user,
        "assistantMessages": n_asst,
        "conversations": sum(len(w["conversations"]) for w in result["workspaces"]),
        "workspaces": len(result["workspaces"]),
    }
    return result


def main():
    # 保留旧命令行；只在已有 diary 授权下运行。未授权时不扫描源目录。
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools"))
    from kb_collect import main as scoped_main
    return scoped_main(legacy=True)


if __name__ == "__main__":
    sys.exit(main())
