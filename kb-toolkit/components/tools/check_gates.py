#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""知识库只读治理检查。目录采用实际配置，存量接入仅检查本工具管理的项目记忆。"""
from __future__ import annotations

import argparse
import fnmatch
import json
import re
import stat
import sys
import time
from collections import Counter, OrderedDict
from pathlib import Path

from kb_config import config_path, load

DEFAULT_DIRS = {"index": "00-索引", "workbench": "01-工作台", "domain": "09-业务知识",
                "projects": "10-项目", "experience": "20-经验", "sandbox": "90-独立项目",
                "assets": "99-资产"}
LITE_KEYS = ("index", "projects", "experience", "assets")
DEFAULT_EXCLUDE = ("01-工作台/日记/", "01-工作台/知识库审核/", "01-工作台/自动化任务日志.md",
                   "90-独立项目/", "01-工作台/暂缓/", "01-工作台/已终结/")
DIR_EXCLUDE = ("01-工作台/日记/", "90-独立项目/")
# 《知识库目录规范》§六 E1 流水型 + E6 明细型：只报体积，不判 F2 违规，也不要求分段/拆行。
# 工作区专属名单放在 _automation/gate-overrides.json，升级核心工具后仍保留。
VOL_WHITELIST = ()

TYPE_ENUM = ("note", "index", "log", "config", "report", "dashboard")
KIND_ENUM = ("现状", "设计", "经验", "过程")
STATE_ENUM = ("生效", "待确认", "已被取代", "暂缓", "已终结")
PROG_ENUM = ("未开始", "进行中", "已落地", "已交付")
KIND_BY_DIR = (
    (r"^10-项目/[^/]+/项目记忆/", KIND_ENUM),
    (r"^10-项目/[^/]+/过程/", ("过程",)),
    (r"^10-项目/[^/]+/经验/", ("经验",)),
    (r"^20-经验/", ("经验",)),
    (r"^10-项目/[^/]+/问题/", ("现状", "设计", "经验")),
    (r"^10-项目/[^/]+/方案/", ("设计",)),
    (r"^10-项目/[^/]+/[^/]+/", ("现状", "设计")),
    (r"^09-业务知识/", ("现状",)),
    (r"^01-工作台/[^/]+\.md$", ("现状", "设计")),
    (r"^01-工作台/会议纪要归档/", ("现状", "设计")),
    (r"^[^/]+\.md$", ("现状", "设计")),
)
_DEFAULT_DIR_EXCLUDE = DIR_EXCLUDE
_DEFAULT_VOL_WHITELIST = VOL_WHITELIST
_DEFAULT_KIND_BY_DIR = KIND_BY_DIR

LINK_RE = re.compile(r"\[\[([^\]\|#\\]+)")
FM_KV_RE = re.compile(r"^([^\s:\[\]#\-][^:]*?)\s*:\s*(.*)$")
FM_ITEM_RE = re.compile(r"^\s*-\s*(.+)$")
TAGS_INLINE_RE = re.compile(r"^\[(.*)\]$")
H26_RE = re.compile(r"(?m)^#{2,6}\s")


def parse_meta(raw: str):
    """解析 frontmatter（前 400 行窗口 + 中文键 + 列表 tags）。"""
    lines = re.split(r"\r?\n", raw)
    h = {}
    tags = []
    in_tags = False
    if len(lines) >= 3 and lines[0].strip() == "---":
        end = -1
        for i in range(1, min(400, len(lines))):
            if lines[i].strip() == "---":
                end = i
                break
        if end > 0:
            for ln in lines[1:end]:
                m = FM_KV_RE.match(ln)
                if m:
                    k = m.group(1).strip()
                    v = m.group(2).strip()
                    h[k] = v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"" else v
                    in_tags = (k == "tags")
                    if k == "tags":
                        mm = TAGS_INLINE_RE.match(v)
                        if mm:
                            for t in mm.group(1).split(","):
                                tt = t.strip().strip('"')
                                if tt:
                                    tags.append(tt)
                elif in_tags:
                    mm = FM_ITEM_RE.match(ln)
                    if mm:
                        tags.append(mm.group(1).strip().strip('"'))
    return h, tags


def hget(h: dict, key: str, default=""):
    """frontmatter 键查找（大小写不敏感，对齐 PowerShell 哈希表）。"""
    if key in h:
        return h[key]
    low = key.casefold()
    for k, v in h.items():
        if k.casefold() == low:
            return v
    return default


def has_key(h: dict, key: str) -> bool:
    if key in h:
        return True
    low = key.casefold()
    return any(k.casefold() == low for k in h)


def _regular(path: Path):
    """只查看目录项自身；不跟随链接、Windows 联接点或隐藏项。"""
    if path.name.startswith("."):
        return None
    info = path.lstat()
    attrs = getattr(info, "st_file_attributes", 0)
    if stat.S_ISLNK(info.st_mode) or attrs & (stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_HIDDEN):
        return None
    return info


def target(args):
    """--vault 单独指定时，只采用与它指向同一个库的配置。"""
    path = config_path(getattr(args, "config", None))
    cfg = load(path) if path.is_file() or getattr(args, "config", None) else {}
    configured = (cfg.get("vault") or {}).get("path")
    chosen = args.vault or configured
    if not chosen or not str(chosen).strip():
        raise ValueError("缺少知识库路径，请用 --vault 指定")
    root = Path(chosen).expanduser().absolute()
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("知识库根目录须为真实目录，不能是链接或联接点")
    vault = root.resolve()
    if args.vault and configured and Path(configured).expanduser().resolve() != vault:
        if getattr(args, "config", None):
            raise ValueError("--config 与 --vault 指向不同知识库")
        cfg = {}
    return vault, cfg


def layout_dirs(cfg):
    vault = cfg.get("vault") or {}
    layout = vault.get("layout", "default-7")
    dirs = vault.get("dirs") or {}
    if layout == "custom":
        return {k: v for k, v in dirs.items() if v and k in DEFAULT_DIRS}
    keys = LITE_KEYS if layout == "lite-4" else DEFAULT_DIRS
    return {k: dirs.get(k) or DEFAULT_DIRS[k] for k in keys}


def canonical(rel, dirs):
    """将用户自定义的一级目录转为规则使用的逻辑名，输出始终使用真实路径。"""
    top, sep, tail = rel.partition("/")
    for key, name in dirs.items():
        if top == name and key in DEFAULT_DIRS:
            return DEFAULT_DIRS[key] + sep + tail
    return rel


def inventory(vault: Path, cfg=None):
    """仅遍历可见树。接入已有库时只读取托管的项目记忆。"""
    cfg = cfg or {}
    attached = (cfg.get("vault") or {}).get("attachOnly") is True
    projects = layout_dirs(cfg).get("projects", DEFAULT_DIRS["projects"])
    folders, files, stack = [], [], [vault]
    while stack:
        parent = stack.pop()
        for p in sorted(parent.iterdir()):
            info = _regular(p)
            if info is None:
                continue
            parts = p.relative_to(vault).parts
            if attached and (parts[0] != projects or len(parts) >= 3 and parts[2] != "项目记忆"):
                continue
            if stat.S_ISDIR(info.st_mode):
                stack.append(p)
                folders.append(p)
            elif stat.S_ISREG(info.st_mode) and p.suffix.lower() == ".md":
                if not attached or len(parts) >= 4:
                    files.append(p)
    return sorted(folders), sorted(files)


def md_files(vault: Path):
    return inventory(vault)[1]


def dirs_recursive(vault: Path):
    return inventory(vault)[0]


def apply_workspace_overrides() -> None:
    """读取工作区 gate-overrides.json，避免 --core-only 升级冲掉本库例外。"""
    global DIR_EXCLUDE, VOL_WHITELIST, KIND_BY_DIR
    DIR_EXCLUDE = _DEFAULT_DIR_EXCLUDE
    VOL_WHITELIST = _DEFAULT_VOL_WHITELIST
    KIND_BY_DIR = _DEFAULT_KIND_BY_DIR
    path = Path(__file__).resolve().parents[1] / "gate-overrides.json"
    if not path.is_file():
        return
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("gate-overrides.json 顶层必须是对象")
    def string_list(key):
        val = data.get(key) or []
        if not isinstance(val, list) or any(not isinstance(x, str) or not x.strip() for x in val):
            raise ValueError("gate-overrides.json 的 %s 必须是字符串数组" % key)
        return tuple(val)
    extra_dirs = string_list("dirExclude")
    extra_vol = string_list("volWhitelist")
    raw_kind = data.get("kindByDir") or []
    if not isinstance(raw_kind, list):
        raise ValueError("gate-overrides.json 的 kindByDir 必须是数组")
    extra_kind = []
    for item in raw_kind:
        if (not isinstance(item, dict) or not isinstance(item.get("pattern"), str) or not item["pattern"]
                or not isinstance(item.get("kinds"), list) or not item["kinds"]
                or any(not isinstance(k, str) or not k for k in item["kinds"])):
            raise ValueError("gate-overrides.json 的 kindByDir 项需要 pattern 与 kinds")
        extra_kind.append((item["pattern"], tuple(item["kinds"])))
    extra_kind = tuple(extra_kind)
    if extra_dirs:
        DIR_EXCLUDE = tuple(dict.fromkeys(DIR_EXCLUDE + extra_dirs))
    if extra_vol:
        VOL_WHITELIST = tuple(dict.fromkeys(VOL_WHITELIST + extra_vol))
    if extra_kind:
        KIND_BY_DIR = extra_kind + KIND_BY_DIR


def check(vault: Path, cfg=None) -> dict:
    apply_workspace_overrides()
    cfg = cfg or {}
    dirs = layout_dirs(cfg)
    options = cfg.get("vault") or {}
    attached = options.get("attachOnly") is True
    portable = (cfg.get("memory") or {}).get("portable") is True
    fail: dict = {}
    warn: dict = {}

    def F(k, m):
        fail.setdefault(k, []).append(m)

    def W(k, m):
        warn.setdefault(k, []).append(m)

    def rule_path(rel):
        return canonical(rel, dirs)

    folders, files = inventory(vault, cfg)
    meta = {}
    inbound = Counter()
    direct = Counter()
    recursive = Counter()
    sizes = Counter()
    facade = set()
    for f in files:
        rel = f.relative_to(vault).as_posix()
        raw = f.read_text(encoding="utf-8-sig")
        h, tags = parse_meta(raw)
        size = f.stat().st_size
        meta[rel] = {"h": h, "tags": tags, "raw": raw, "size": size}
        direct[f.parent] += 1
        if fnmatch.fnmatch(f.name, "00-*-索引.md"):
            facade.add(f.parent)
        for parent in f.parents:
            if parent == vault:
                break
            recursive[parent] += 1
            sizes[parent] += size
        for m in LINK_RE.finditer(raw):
            inbound[m.group(1).strip().split("/")[-1].removesuffix(".md")] += 1

    # G1 / G2 轻量库按需建目录。已接入库沿用原结构，不把其他目录判成违规。
    if not attached and not portable:
        actual = {d.name for d in folders if d.parent == vault}
        required = set(dirs.values())
        if options.get("layout") != "custom":
            for name in sorted(actual - required):
                F("G1", "未配置的一级目录: " + name)
        for name in sorted(required - actual):
            F("G1", "缺失一级目录: " + name)
        for d in folders:
            if d.parent != vault and not any(d.iterdir()):
                F("G2", "空目录: " + d.relative_to(vault).as_posix())

    # G3 项目记忆自带入口，其他主题按可见 Markdown 文件数量判断。
    for d in folders:
        rel = d.relative_to(vault).as_posix()
        key = rule_path(rel)
        if not re.fullmatch(r"(10-项目/[^/]+/[^/]+|20-经验/[^/]+)", key) or d.name == "项目记忆":
            continue
        if recursive[d] >= 3 and d not in facade:
            F("G3", "%s 有 %d 篇但无 00-*-索引.md 门面" % (rel, recursive[d]))

    # G4 体积和深度统计复用上述可见文件清单，避免再次递归进入隐藏目录。
    for rel, item in meta.items():
        size = item["size"]
        headings = len(H26_RE.findall(item["raw"]))
        canon = rule_path(rel)
        if canon in VOL_WHITELIST or rel in VOL_WHITELIST:
            if size > 30000:
                W("G4", "单文件体积（E1/E6 白名单·只报体积）: %s (%.1fKB)" % (rel, size / 1024))
            if len(rel.split("/")) > 4:
                W("G4", "路径深度 >4 层: %s" % rel)
            continue
        if size > 100000:
            report = W if hget(item["h"], "type") in ("log", "report") else F
            report("G4", "单文件 >100KB: %s (%.1fKB)" % (rel, size / 1024))
        elif size > 30000 and headings < 5:
            W("G4", "单文件 >30KB 无分段目录: %s (%.1fKB)" % (rel, size / 1024))
        if canon.startswith(DEFAULT_EXCLUDE):
            continue
        count = len(item["raw"].splitlines())
        if count > 300 and headings < 5:
            W("G4", "单文件 >300 行未拆分: %s (%d 行)" % (rel, count))
        if len(rel.split("/")) > 4:
            W("G4", "路径深度 >4 层: %s" % rel)
    for d in folders:
        rel = d.relative_to(vault).as_posix()
        if rule_path(rel + "/").startswith(DIR_EXCLUDE):
            continue
        n = direct[d]
        if sizes[d] > 5 * 1024 * 1024:
            F("G4", "单目录 >5MB 未拆: %s (%.1fMB)" % (rel, sizes[d] / 1048576))
        limit = {2: 12, 3: 25}.get(len(rel.split("/")), 40)
        if n > limit:
            W("G4", "目录直挂超限: %s (%d 篇，上限 %d 篇)" % (rel, n, limit))

    # ---------- G5 目录 × kind ----------
    for rel in meta:
        if re.search(r"/00-.*-索引\.md$", rel):
            continue
        h = meta[rel]["h"]
        if not has_key(h, "kind"):
            continue
        kind = hget(h, "kind")
        if kind not in KIND_ENUM:
            F("G5", "%s 的 kind='%s' 不在 4 种枚举内（留痕类请用 type: log/report）" % (rel, kind))
            continue
        t = hget(h, "type")
        if t in ("log", "report"):
            continue
        allow = None
        for pat, ks in KIND_BY_DIR:
            if re.search(pat, rule_path(rel)):
                allow = ks
                break
        if allow is not None and kind not in allow:
            F("G5", "%s 的 kind=%s 不在目录允许集 (%s)" % (rel, kind, "/".join(allow)))

    # ---------- G8 四字段 + tags 合规 + 无残留 status ----------
    for rel in meta:
        h = meta[rel]["h"]
        tags = meta[rel]["tags"]
        if not h:
            F("G8", "无 frontmatter: %s" % rel)
            continue
        t = hget(h, "type")
        if t not in TYPE_ENUM:
            F("G8", "%s type 非法: '%s'" % (rel, t))
        if not has_key(h, "title") or not hget(h, "title"):
            F("G8", "%s 缺 title" % rel)
        if not has_key(h, "created"):
            F("G8", "%s 缺 created" % rel)
        is_meta = (t == "config" and rule_path(rel).startswith("00-索引/"))
        if t == "config":
            if has_key(h, "kind") and rule_path(rel).startswith("00-索引/"):
                F("G8", "%s 元文档不应有 kind" % rel)
            if has_key(h, "state") and rule_path(rel).startswith("00-索引/"):
                F("G8", "%s 元文档不应有 state" % rel)
        elif t in ("index", "dashboard"):
            if has_key(h, "kind"):
                W("G8", "[索引页带 kind] %s —— 规范：索引页不写 kind" % rel)
            if not has_key(h, "state"):
                W("G8", "[索引页缺 state] %s —— 规范：索引页 state: 生效 必须保留" % rel)
            elif hget(h, "state") not in STATE_ENUM:
                F("G8", "%s 索引页 state 非法: %s" % (rel, hget(h, "state")))
        elif t in ("log", "report"):
            if not has_key(h, "state"):
                F("G8", "%s 留痕类缺 state" % rel)
            elif hget(h, "state") not in STATE_ENUM:
                F("G8", "%s state 非法: %s" % (rel, hget(h, "state")))
            if has_key(h, "kind"):
                W("G8", "[留痕类带 kind] %s —— 规范：留痕类不写 kind（例外 E3：历史沿用，只报提醒不清理）" % rel)
            if has_key(h, "progress"):
                W("G8", "[留痕类带 progress] %s —— 规范：留痕类不写 progress" % rel)
        else:
            if not has_key(h, "kind"):
                F("G8", "%s 缺 kind" % rel)
            elif hget(h, "kind") not in KIND_ENUM:
                F("G8", "%s kind 非法: %s" % (rel, hget(h, "kind")))
            if not has_key(h, "state"):
                F("G8", "%s 缺 state" % rel)
            elif hget(h, "state") not in STATE_ENUM:
                F("G8", "%s state 非法: %s" % (rel, hget(h, "state")))
            if has_key(h, "progress"):
                if hget(h, "progress") not in PROG_ENUM:
                    F("G8", "%s progress 非法: %s" % (rel, hget(h, "progress")))
                elif hget(h, "kind") not in ("设计", "过程"):
                    W("G8", "[非设计/过程类带 progress] %s —— kind=%s" % (rel, hget(h, "kind")))
            elif has_key(h, "kind") and hget(h, "kind") in ("设计", "过程"):
                F("G8", "%s kind=%s 缺 progress" % (rel, hget(h, "kind")))
        if has_key(h, "status") and not is_meta:
            F("G8", "%s 残留 status" % rel)
        if not has_key(h, "updated"):
            fb = hget(h, "created") if has_key(h, "created") else (hget(h, "date") if has_key(h, "date") else "")
            if fb:
                F("G8", "%s 缺 updated（可由 created/date 补：%s）" % (rel, fb))
            else:
                F("G8", "%s 缺 updated 且无 created/date 可推" % rel)
        if rule_path(rel).startswith(("10-项目/", "09-业务知识/")) and not hget(h, "project").strip():
            F("G8", "%s 缺 project" % rel)
        for tg in tags:
            if tg and tg in (hget(h, "kind"), hget(h, "project")):
                W("G8", "%s 的标签与 kind 或 project 重复: %s" % (rel, tg))

    # G7 仅检查当前范围的入口。接入旧库时，外部资料不属于托管清单。
    active = []
    for rel in meta:
        key = rule_path(rel)
        if not attached and (key.startswith(("00-索引/", "10-项目/", "20-经验/"))
                             or (key.startswith("01-工作台/") and not key.startswith(DEFAULT_EXCLUDE))
                             or "/" not in rel):
            active.append(rel)
    suffix_index: dict = {}
    for rel in meta:
        parts = rel.split("/")
        for i in range(len(parts)):
            suffix_index.setdefault("/".join(parts[i:]), []).append(rel)
    for rel in active:
        for m in LINK_RE.finditer(meta[rel]["raw"]):
            p = m.group(1).strip().removesuffix(".md")
            if "/" not in p or "{{" in p or "<" in p:
                continue
            hit = False
            if re.match(r"^\.\.?/", p):
                cur = "/".join(rel.split("/")[:-1])
                for seg in p.split("/"):
                    if seg == "..":
                        pp = [x for x in cur.split("/") if x != ""]
                        cur = "" if len(pp) <= 1 else "/".join(pp[:-1])
                    elif seg not in (".", ""):
                        cur = (cur + "/" + seg) if cur else seg
                if cur and (cur + ".md") in meta:
                    hit = True
            else:
                if (p + ".md") in meta or (p + ".md") in suffix_index:
                    hit = True
            if not hit:
                F("G7", "活跃入口断链: %s → [[%s]]" % (rel, p))

    # ---------- G9 索引可达性 ----------
    orphan = []
    for rel in meta:
        if rule_path(rel).startswith(DEFAULT_EXCLUDE):
            continue
        h = meta[rel]["h"]
        if hget(h, "type") != "note":
            continue
        bn = rel.split("/")[-1]
        if bn.endswith(".md"):
            bn = bn[:-3]
        if inbound.get(bn, 0) == 0:
            orphan.append(rel)
    for rel in orphan:
        W("G9", "当前范围内未发现指向该笔记的链接: %s" % rel)

    # ---------- #16 字段必填矩阵 ----------
    mx = OrderedDict()

    def mx_row(rule):
        if rule not in mx:
            mx[rule] = {"Rule": rule, "Scope": 0, "Ok": 0, "Miss": 0, "Samples": []}
        return mx[rule]

    for rel in meta:
        h = meta[rel]["h"]
        if not h:
            continue
        t = hget(h, "type")
        k = hget(h, "kind")
        rules = []

        def row(key, ok):
            r = mx_row(key)
            r["Scope"] += 1
            if ok:
                r["Ok"] += 1
            else:
                r["Miss"] += 1
                if len(r["Samples"]) < 10:
                    r["Samples"].append(rel)

        row("#16.1 全部 · type/title/created/updated",
            all(has_key(h, x) for x in ("type", "title", "created", "updated")))
        if t == "note":
            row("#16.2 type:note · kind+state",
                k in KIND_ENUM and has_key(h, "state") and hget(h, "state") in STATE_ENUM)
        if k == "现状":
            row("#16.3 kind:现状 · source", has_key(h, "source") and bool(hget(h, "source")))
            row("#16.4 kind:现状 · checked_at（可由 updated 代填）",
                (has_key(h, "checked_at") and bool(hget(h, "checked_at"))) or has_key(h, "updated"))
        if k == "设计":
            row("#16.5 kind:设计 · progress", has_key(h, "progress") and hget(h, "progress") in PROG_ENUM)
            row("#16.6 kind:设计 · 实现对照（可写「尚未实现」）",
                has_key(h, "实现对照") and bool(hget(h, "实现对照")))
        if k == "过程":
            row("#16.7 kind:过程 · progress", has_key(h, "progress") and hget(h, "progress") in PROG_ENUM)
        if t in ("log", "report"):
            row("#16.8 留痕类 · state（不要求 kind）",
                has_key(h, "state") and hget(h, "state") in STATE_ENUM)
        if rule_path(rel).startswith(("10-项目/", "09-业务知识/")):
            row("#16.9 项目域 · project 非空", bool(hget(h, "project").strip()))

    skipped = {"G6": "检索状态由检索端判定"}
    if attached or portable:
        skipped.update({"G1": "沿用已有目录或按需建库", "G2": "允许空目录"})
    if attached:
        skipped["G7"] = "未扫描未托管的链接目标"
    return {"fail": fail, "warn": warn, "matrix": mx, "orphan": orphan, "meta_count": len(meta),
            "scope": "项目记忆" if attached else "可见笔记", "skipped": skipped}


def group_by_prefix(items):
    groups: OrderedDict = OrderedDict()
    for w in items:
        m = re.match(r"^\[(.+?)\]", w)
        if m:
            key = m.group(1)
        else:
            key = re.split(r"[:：]", w)[0].strip()
        groups.setdefault(key, []).append(w)
    return groups


def render(res: dict) -> str:
    lines = []
    fail = res["fail"]
    warn = res["warn"]
    gates = ["G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9"]
    lines.append("=== G1–G9 门禁结果（%s）===" % time.strftime("%H:%M:%S"))
    lines.append("检查范围 · %s，共 %d 篇" % (res["scope"], res["meta_count"]))
    for g in gates:
        if g in res["skipped"]:
            lines.append("  %s  未检查 · %s" % (g, res["skipped"][g]))
            continue
        f = len(fail.get(g, []))
        w = len(warn.get(g, []))
        st = "✗ 违规" if f > 0 else ("⚠ 提醒" if w > 0 else "✓ 通过")
        lines.append("  %s  违规 %4d / 提醒 %4d   %s" % (g, f, w, st))
    lines.append("")
    for g in gates:
        if fail.get(g):
            lines.append("--- %s 违规明细（前 12 条，共 %d）---" % (g, len(fail[g])))
            for m in fail[g][:12]:
                lines.append("    " + m)
    for g in gates:
        if warn.get(g):
            lines.append("--- %s 提醒明细（共 %d 条 · 按类型分组）---" % (g, len(warn[g])))
            for k, items in group_by_prefix(warn[g]).items():
                lines.append("    [%s] %d 条" % (k, len(items)))
                for m in items[:3]:
                    lines.append("        " + m)
                if len(items) > 3:
                    lines.append("        …… 其余 %d 条同型" % (len(items) - 3))
    lines.append("")
    lines.append("--- #16 字段必填矩阵（《知识库目录规范》§3.4）---")
    lines.append("  %-46s %5s %5s %5s %7s" % ("规则", "适用", "合规", "缺失", "缺失率"))
    for k in sorted(res["matrix"]):
        r = res["matrix"][k]
        rate = ("%.1f%%" % (r["Miss"] / r["Scope"] * 100)) if r["Scope"] else "-"
        lines.append("  %-46s %5d %5d %5d %7s" % (r["Rule"], r["Scope"], r["Ok"], r["Miss"], rate))
        if r["Miss"] > 0:
            lines.append("      缺失样例（≤10）: " + " ; ".join(r["Samples"][:10]))
    lines.append("")
    lines.append("--- G9 零入链统计 ---")
    lines.append("  共 %d 篇（历史留痕、独立项目、暂缓区、已终结区已排除）" % len(res["orphan"]))
    counts: dict = {}
    for rel in res["orphan"]:
        top = rel.split("/")[0]
        counts[top] = counts.get(top, 0) + 1
    for name, c in sorted(counts.items(), key=lambda kv: -kv[1]):
        lines.append("    %-14s %4d" % (name, c))
    total = sum(len(v) for v in fail.values())
    lines.append("")
    lines.append("违规合计: %d" % total)
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="按本库布局执行只读门禁与字段检查")
    ap.add_argument("--config", help="指定 kb-config.json")
    ap.add_argument("--vault", help="知识库目录（默认取 kb-config.json 的 vault.path）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--strict", action="store_true", help="出现违规时返回退出码 1")
    args = ap.parse_args()
    try:
        vault, cfg = target(args)
        res = check(vault, cfg)
    except (OSError, ValueError) as exc:
        print("[ERR] %s" % exc, file=sys.stderr)
        return 2
    total = sum(len(v) for v in res["fail"].values())
    if args.json:
        out = {"fails": res["fail"], "warns": res["warn"],
               "matrix": list(res["matrix"].values()), "orphan": res["orphan"],
               "fail_total": total, "scope": res["scope"], "meta_count": res["meta_count"],
               "skipped": res["skipped"]}
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(render(res))
    return 1 if args.strict and total else 0


if __name__ == "__main__":
    raise SystemExit(main())
