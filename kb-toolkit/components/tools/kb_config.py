#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb_config.py — 知识库组件配置的唯一读写入口

为什么要有这个脚本
------------------
初始化向导有 7 项配置、每项都有默认值与取值约束。让 Agent 直接手改 JSON 很容易：
漏字段、类型写错（"false" 而不是 false）、把数组写成字符串、把默认值覆盖成空。
本脚本把「读 / 改 / 校验 / 摘要」收敛成命令，Agent 只负责问人，不负责拼 JSON。

子命令
------
  path                          打印配置文件绝对路径
  show                          打印完整配置（人读缩进）
  summary                       打印一行摘要（hook / 状态栏用）
  validate [--json]             校验配置；exit 0 可继续 / 1 未初始化 / 2 配置非法
  set <点路径> <值>              改一个字段（值按 JSON 解析，失败则按字符串）
  add-repo --id ... --path ...   追加代码仓库（按 id 或 path 去重）
  remove-repo <id>              删除代码仓库
  set-task --id ... --enabled    新增或更新一个定时任务
  mark-initialized              置 initialized=true 并写 initializedAt
  reset                         置 initialized=false（只改状态，不删配置）

用法示例
--------
  python _automation/tools/kb_config.py validate
  python _automation/tools/kb_config.py set retrieval.mode '"index"'
  python _automation/tools/kb_config.py add-repo --id my-service --name "后端服务" ^
      --path "{{REPO_ROOT}}/my-service" --branch main --language java --role backend
  python _automation/tools/kb_config.py set-task --id daily-diary --enabled true ^
      --engine agent --schedule "RRULE:FREQ=DAILY;BYHOUR=23;BYMINUTE=0"
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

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

SCHEMA_VERSION = "2.0.0"
TOOLKIT_VERSION = "1.6.0"
ALLOWED_LAYOUTS = ("default-7", "lite-4", "custom")
ALLOWED_STRUCTURES = ("none", "single", "monorepo", "multi-repo")
ALLOWED_RETRIEVAL = ("wiki", "index")
ALLOWED_ENGINES = ("agent", "cli", "none")
ALLOWED_SOURCES = ("codex", "codebuddy", "ide", "cli", "workbuddy", "wechat", "manual")
REQUIRED_DIR_KEYS = ("index", "projects", "experience", "assets")
ROUTE_FILE = "工作空间上下文.md"


# --------------------------------------------------------------------------
# 定位
# --------------------------------------------------------------------------
def workspace_root() -> Path:
    """脚本装在 <workspace>/_automation/tools/ 下，往上两级就是工作区。"""
    return Path(__file__).resolve().parents[2]


def config_path(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    env = os.environ.get("KB_CONFIG")
    if env:
        return Path(env).expanduser().resolve()
    sidecar = workspace_root() / ".codebuddy/hooks/kb-config-path.txt"
    if sidecar.is_file():
        candidate = sidecar.read_text(encoding="utf-8-sig").strip()
        if candidate:
            return Path(candidate).expanduser().resolve()
    return workspace_root() / ".codebuddy" / "kb-config.json"


def load(path: Path) -> dict:
    if not path.exists():
        raise SystemExit(
            "配置文件不存在：%s\n先运行初始化技能 kb-init，或用 install.ps1 生成模板。"
            % path
        )
    try:
        with path.open("r", encoding="utf-8-sig") as f:
            return json.load(f)
    except json.JSONDecodeError as exc:
        raise SystemExit("配置文件不是合法 JSON：%s\n%s" % (path, exc))


def save(path: Path, cfg: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8", newline="\n") as f:
        tmp = Path(f.name)
        try:
            f.write(text)
            f.close()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


# --------------------------------------------------------------------------
# 配置变更检测 / 对账基线（reconcile）
# --------------------------------------------------------------------------
RECONCILE_WATCH_DOMAINS = ("vault", "retrieval", "codeSpaces", "automations", "diary")


def structural_view(cfg: dict) -> dict:
    """配置里决定知识库结构的部分（去掉初始化状态、任务运行期 id 等非结构字段）。"""
    cfg = cfg if isinstance(cfg, dict) else {}
    auto = dict(cfg.get("automations") or {})
    tasks = []
    for t in (auto.get("tasks") or []):
        if isinstance(t, dict):
            tasks.append({k: v for k, v in t.items() if k != "automationId"})
    auto["tasks"] = tasks
    return {
        "vault": cfg.get("vault") or {},
        "retrieval": cfg.get("retrieval") or {},
        "codeSpaces": cfg.get("codeSpaces") or {},
        "automations": auto,
        "diary": cfg.get("diary") or {},
    }


def config_hash(cfg: dict) -> str:
    text = json.dumps(structural_view(cfg), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def reconcile_state_path() -> Path:
    return workspace_root() / "_automation" / "state" / "config-reconcile.json"


def load_reconcile_state() -> dict:
    p = reconcile_state_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def mark_reconciled(cfg: dict, *, note: str | None = None) -> dict:
    """记录当前配置为对账基线（configured snapshot）。只应在 initialize 或 reconcile --apply 后调用。"""
    p = reconcile_state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    state = {
        "reconciledHash": config_hash(cfg),
        "reconciledAt": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "snapshot": structural_view(cfg),
    }
    if note:
        state["note"] = note
    save(p, state)
    return state


def pending_summary(cfg: dict) -> dict | None:
    """配置与对账基线是否不一致；None 表示一致。"""
    if not isinstance(cfg, dict):
        return None
    state = load_reconcile_state()
    current_hash = config_hash(cfg)
    if not state:
        return {"status": "unknown", "hash": current_hash, "domains": [], "since": None}
    if state.get("reconciledHash") == current_hash:
        return None
    snap = state.get("snapshot") if isinstance(state.get("snapshot"), dict) else {}
    cur = structural_view(cfg)
    domains = [d for d in RECONCILE_WATCH_DOMAINS if snap.get(d) != cur.get(d)]
    if not domains:
        return None
    return {
        "status": "pending",
        "hash": current_hash,
        "domains": domains,
        "since": state.get("reconciledAt"),
    }


def pending_notice(cfg: dict) -> str:
    """会话启动 hook 注入的待对账提示；空串表示无需提示。"""
    pending = pending_summary(cfg)
    if not pending:
        return ""
    if pending.get("status") == "unknown":
        return (
            "[KB-CONFIG-PENDING] 尚无配置对账基线；请运行 "
            "`python _automation/tools/kb_config.py reconcile --apply` 建立基线。"
        )
    return (
        "[KB-CONFIG-PENDING] 配置自 %s 起发生变化（域：%s），知识库结构可能与配置不一致；"
        "先运行 `python _automation/tools/kb_config.py reconcile` 查看差异与影响，确认后 `--apply` 应用并更新基线。"
        % (pending.get("since") or "上次对账", "、".join(pending.get("domains") or []))
    )


def capability_warning(cfg: dict) -> str:
    """运行期能力提示（轻量探测，不阻塞会话）：当前检索通道不可用时给降级/修复提示。"""
    if not isinstance(cfg, dict):
        return ""
    retrieval = cfg.get("retrieval") or {}
    mode = retrieval.get("mode")
    if mode not in ALLOWED_RETRIEVAL:
        return "[KB-CAPABILITY-WARN] 旧版或无效检索配置，请先运行 migrate_local.py 预览迁移。"
    if mode == "index":
        db = ((retrieval.get("index") or {}).get("db") or "").strip()
        if not db or not Path(db).expanduser().is_file():
            return (
                "[KB-CAPABILITY-WARN] 检索通道 index 的索引文件不存在：%s；"
                "请运行 `python _automation/tools/kb_search.py build`（或重新 initialize --mode index）。"
                % (db or "（未配置）")
            )
    return ""


# --------------------------------------------------------------------------
# 校验
# --------------------------------------------------------------------------
def _get(cfg: dict, dotted: str):
    cur = cfg
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _set(cfg: dict, dotted: str, value) -> None:
    parts = dotted.split(".")
    cur = cfg
    for part in parts[:-1]:
        nxt = cur.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[part] = nxt
        cur = nxt
    cur[parts[-1]] = value


def validate(cfg: dict, *, draft=False) -> tuple[list[str], list[str]]:
    """返回 (errors, warnings)。errors 非空即不可用。"""
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(cfg, dict):
        return ["配置根节点必须是对象"], warnings

    if not draft and cfg.get("initialized") is not True:
        errors.append("initialized 不为 true —— 组件尚未完成初始化（跑 kb-init）")

    vault = cfg.get("vault") or {}
    vpath = (vault.get("path") or "").strip()
    if not vpath:
        errors.append("vault.path 为空")
    else:
        p = Path(vpath)
        if not p.exists() and not draft:
            errors.append("vault.path 不存在：%s" % vpath)
        elif p.exists() and not p.is_dir():
            errors.append("vault.path 不是目录：%s" % vpath)

    layout = vault.get("layout")
    if layout not in ALLOWED_LAYOUTS:
        errors.append("vault.layout 非法：%r（可选 %s）" % (layout, "/".join(ALLOWED_LAYOUTS)))

    dirs = vault.get("dirs") or {}
    if not isinstance(dirs, dict):
        errors.append("vault.dirs 必须是对象")
    else:
        for key in REQUIRED_DIR_KEYS:
            if not (dirs.get(key) or "").strip():
                errors.append("vault.dirs.%s 为空（%s 是骨架必需目录）" % (key, key))
        names = [v for v in dirs.values() if isinstance(v, str) and v.strip()]
        normalized = [n.casefold() for n in names]
        dup = {n for n in normalized if normalized.count(n) > 1}
        if dup:
            errors.append("vault.dirs 存在重复目录名：%s" % ", ".join(sorted(dup)))
        bad = [n for n in names if n.startswith(".") or n != n.strip()
               or n.endswith(".") or re.search(r'[\\/:*?"<>|\x00-\x1f]', n)]
        if bad:
            errors.append("vault.dirs 存在非法目录名：%s" % ", ".join(bad))
        if layout == "lite-4" and dirs.get("domain"):
            warnings.append("layout=lite-4 却配置了业务知识目录，确认是否有意为之")
        if not draft and not vault.get("attachOnly") and vpath and dirs.get("index") and not (Path(vpath) / dirs["index"] / ROUTE_FILE).is_file():
            errors.append("缺少路由页，请用 kb_config.py initialize 补齐并验证")

    cs = cfg.get("codeSpaces") or {}
    if not isinstance(cs.get("enabled"), bool):
        errors.append("codeSpaces.enabled 必须是布尔值")
    structure = cs.get("structure", "none")
    if structure not in ALLOWED_STRUCTURES:
        errors.append("codeSpaces.structure 非法：%r（可选 %s）" % (structure, "/".join(ALLOWED_STRUCTURES)))
    if cs.get("enabled"):
        repos = cs.get("repos") or []
        if not repos:
            errors.append("codeSpaces.enabled=true 但 repos 为空（只做需求原型时请置 enabled=false）")
        ids = [r.get("id") for r in repos if isinstance(r, dict)]
        dup_ids = {i for i in ids if ids.count(i) > 1}
        if dup_ids:
            errors.append("repos.id 重复：%s" % ", ".join(sorted(str(x) for x in dup_ids)))
        for repo in repos:
            if not isinstance(repo, dict):
                errors.append("repos 元素必须是对象")
                continue
            rid = repo.get("id") or "<无 id>"
            if not repo.get("id"):
                errors.append("仓库缺少 id")
            if not repo.get("path"):
                errors.append("仓库 %s 缺少 path" % rid)
            elif not Path(repo["path"]).exists():
                errors.append("仓库 %s 的 path 不存在：%s" % (rid, repo["path"]))
            if not repo.get("name"):
                warnings.append("仓库 %s 缺少 name（生成笔记时会用 id 兜底）" % rid)
    else:
        if structure != "none":
            warnings.append("codeSpaces.enabled=false 但 structure=%s，建议置 none" % structure)
        if cs.get("repos"):
            warnings.append("codeSpaces.enabled=false 但 repos 非空，这些仓库不会被生成")

    retrieval = cfg.get("retrieval") or {}
    mode = retrieval.get("mode")
    if mode not in ALLOWED_RETRIEVAL and not (draft and mode is None):
        errors.append("请选择本地全文 index 或 Wiki。已有旧版通道请用 migrate_local.py 迁移。")
    if mode == "index":
        db = ((retrieval.get("index") or {}).get("db") or "").strip()
        if not db:
            errors.append("retrieval.mode=index 但 retrieval.index.db 为空")

    auto = cfg.get("automations") or {}
    engine = auto.get("engine")
    if engine not in ALLOWED_ENGINES:
        errors.append("automations.engine 非法：%r（可选 agent/cli/none）" % engine)
    tasks = auto.get("tasks") or []
    if not isinstance(tasks, list):
        errors.append("automations.tasks 必须是数组")
        tasks = []
    seen = set()
    for t in tasks:
        if not isinstance(t, dict):
            errors.append("automations.tasks 元素必须是对象")
            continue
        tid = t.get("id")
        if not tid:
            errors.append("定时任务缺少 id")
            continue
        if tid in seen:
            errors.append("定时任务 id 重复：%s" % tid)
        seen.add(tid)
        if not isinstance(t.get("enabled"), bool):
            errors.append("任务 %s 的 enabled 必须是布尔值" % tid)
        if t.get("enabled"):
            if not (t.get("schedule") or "").strip():
                errors.append("任务 %s 已启用但缺少 schedule（RRULE）" % tid)
            if engine == "agent" and not (t.get("automationId") or "").strip():
                warnings.append("任务 %s 走 agent 引擎但还没有 automationId（创建后回填）" % tid)

    diary = cfg.get("diary") or {}
    if not isinstance(diary.get("enabled"), bool):
        errors.append("diary.enabled 必须是布尔值")
    sources = diary.get("sources") or []
    if not isinstance(sources, list):
        errors.append("diary.sources 必须是数组")
    else:
        bad = [s for s in sources if s not in ALLOWED_SOURCES]
        if bad:
            errors.append("diary.sources 含未知来源：%s（可选 %s）" % (", ".join(map(str, bad)), "/".join(ALLOWED_SOURCES)))
        if diary.get("enabled") and not sources:
            errors.append("diary.enabled=true 但 sources 为空（至少要选一个会话来源）")
    if not isinstance(diary.get("crossSession"), bool):
        errors.append("diary.crossSession 必须是布尔值")
    if diary.get("scope") not in ("workspace", "all"):
        errors.append("diary.scope 非法：%r（可选 workspace/all）" % diary.get("scope"))

    boot = cfg.get("bootstrap") or {}
    if not isinstance(boot.get("done"), bool):
        errors.append("bootstrap.done 必须是布尔值")
    if boot.get("done") and not (boot.get("generatedAt") or "").strip():
        warnings.append("bootstrap.done=true 但缺 generatedAt")

    return errors, warnings


# --------------------------------------------------------------------------
# 摘要
# --------------------------------------------------------------------------
def summary_line(cfg: dict) -> str:
    vault = cfg.get("vault") or {}
    cs = cfg.get("codeSpaces") or {}
    auto = cfg.get("automations") or {}
    tasks = [t for t in (auto.get("tasks") or []) if isinstance(t, dict) and t.get("enabled")]
    retrieval = (cfg.get("retrieval") or {}).get("mode") or "?"
    repos = len(cs.get("repos") or []) if cs.get("enabled") else 0
    boot = "done" if (cfg.get("bootstrap") or {}).get("done") else "pending"
    return (
        "初始化=%s | 知识库=%s（%s） | 检索=%s | 代码空间=%s | 定时任务=%s×%d | 初始生成=%s"
        % (
            "是" if cfg.get("initialized") else "否",
            vault.get("name") or "?",
            vault.get("layout") or "?",
            retrieval,
            ("%d 仓/%s" % (repos, cs.get("structure"))) if repos else "未接入",
            auto.get("engine") or "?",
            len(tasks),
            boot,
        )
    )


# --------------------------------------------------------------------------
# 命令
# --------------------------------------------------------------------------
def parse_value(raw: str):
    for cast in (lambda x: json.loads(x),):
        try:
            return cast(raw)
        except Exception:
            pass
    return raw


def cmd_set(args, path: Path) -> int:
    if args.key.split(".")[0] in ("initialized", "initializedAt"):
        print("请用 initialize 验证后启用配置，或用 reset 清除状态", file=sys.stderr)
        return 2
    cfg = load(path)
    value = parse_value(args.value)
    if (args.key == "bootstrap.done" and value is True
            or args.key == "bootstrap" and isinstance(value, dict) and value.get("done") is True):
        print("请用 record-bootstrap 验收笔记后记录完成状态", file=sys.stderr)
        return 2
    if (_get(cfg, args.key) != value and
            (args.key in ("vault", "vault.path", "vault.layout", "retrieval", "retrieval.mode", "retrieval.index")
             or args.key.startswith(("vault.dirs", "retrieval.index.db")))):
        cfg["initialized"] = False
        cfg["initializedAt"] = None
        print("配置已进入待验证状态，请执行 kb_config.py initialize")
    _set(cfg, args.key, value)
    save(path, cfg)
    print("[OK] %s = %r" % (args.key, _get(cfg, args.key)))
    return 0


def cmd_add_repo(args, path: Path) -> int:
    cfg = load(path)
    cs = cfg.setdefault("codeSpaces", {})
    repos = cs.setdefault("repos", [])
    repo = {
        "id": args.id,
        "name": args.name or args.id,
        "path": str(Path(args.path).expanduser().resolve()),
        "branch": args.branch or "",
        "language": args.language or "",
        "role": args.role or "",
        "notes": args.notes or "",
    }
    kept = [r for r in repos if not (r.get("id") == repo["id"] or r.get("path") == repo["path"])]
    replaced = len(repos) - len(kept)
    kept.append(repo)
    cs["repos"] = kept
    cs["enabled"] = True
    if cs.get("structure") in (None, "", "none"):
        cs["structure"] = "multi-repo" if len(kept) > 1 else "single"
    save(path, cfg)
    print("[OK] %s 仓库 %s（当前 %d 个，structure=%s）" % ("更新" if replaced else "新增", repo["id"], len(kept), cs["structure"]))
    return 0


def cmd_remove_repo(args, path: Path) -> int:
    cfg = load(path)
    cs = cfg.setdefault("codeSpaces", {})
    repos = cs.get("repos") or []
    kept = [r for r in repos if r.get("id") != args.id]
    if len(kept) == len(repos):
        print("[WARN] 未找到仓库：%s" % args.id)
        return 0
    cs["repos"] = kept
    if not kept:
        cs["enabled"] = False
        cs["structure"] = "none"
    save(path, cfg)
    print("[OK] 已删除 %s（剩余 %d 个）" % (args.id, len(kept)))
    return 0


def cmd_record_bootstrap(args, path: Path) -> int:
    from kb_bootstrap_check import check_manifest

    cfg = load(path)
    errors, _ = validate(cfg)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 2
    try:
        result = check_manifest(cfg, args.manifest)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"[ERR] 无法验收代码知识：{exc}", file=sys.stderr)
        return 2
    if not result["errors"] and not args.check_only:
        cfg["bootstrap"].update(
            done=True,
            generatedAt=_dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            domains=result["domains"],
        )
        save(path, cfg)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 2 if result["errors"] else 0


def cmd_set_task(args, path: Path) -> int:
    cfg = load(path)
    auto = cfg.setdefault("automations", {})
    tasks = auto.setdefault("tasks", [])
    found = None
    for t in tasks:
        if t.get("id") == args.id:
            found = t
            break
    if found is None:
        found = {"id": args.id}
        tasks.append(found)
    if args.enabled is not None:
        found["enabled"] = args.enabled.lower() == "true"
    if args.engine:
        found["engine"] = args.engine
    if args.schedule is not None:
        found["schedule"] = args.schedule
    if args.automation_id is not None:
        found["automationId"] = args.automation_id
    if args.template is not None:
        found["template"] = args.template
    if args.note is not None:
        found["note"] = args.note
    save(path, cfg)
    print("[OK] 任务 %s：enabled=%s engine=%s schedule=%s" % (
        found["id"], found.get("enabled"), found.get("engine"), found.get("schedule") or "-"))
    return 0


def cmd_validate(args, path: Path) -> int:
    cfg = load(path)
    errors, warnings = validate(cfg, draft=args.draft)
    if args.json:
        print(json.dumps(
            {
                "config": str(path),
                "initialized": cfg.get("initialized") is True,
                "errors": errors,
                "warnings": warnings,
                "summary": summary_line(cfg),
            },
            ensure_ascii=False,
            indent=2,
        ))
    else:
        print("配置文件：%s" % path)
        print("摘要    ：%s" % summary_line(cfg))
        for w in warnings:
            print("  [WARN] %s" % w)
        for e in errors:
            print("  [ERR ] %s" % e)
        if not errors:
            print("  [OK  ] 校验通过")
    if errors:
        return 2 if cfg.get("initialized") is True else 1
    return 0


def cmd_reset(args, path: Path) -> int:
    cfg = load(path)
    cfg["initialized"] = False
    cfg["initializedAt"] = None
    save(path, cfg)
    print("[OK] 已置为未初始化（配置内容保留）")
    return 0


# --------------------------------------------------------------------------
# 人读回执（report）：每一页都要能回答「这项是干嘛的、现在配成什么、以后怎么改」
# --------------------------------------------------------------------------
FIELD_DOCS = [
    ("1", "知识库地址", "vault.path",
     "知识库在磁盘上的位置。hook 从这里读路由层，所有笔记读写都落在这个目录。",
     "已有 Markdown 库目录；`set vault.path`"),
    ("2", "目录架构", "vault.layout",
     "一级目录怎么分。决定生成与检索覆盖哪些目录，不会自动搬动旧笔记。",
     "default-7 / lite-4 / custom；`set vault.layout`，custom 还需填 `vault.dirs`"),
    ("3", "代码空间", "codeSpaces.enabled",
     "是否接代码仓库。不接则走需求原型模式，只生成需求/原型/决策/交付。",
     "true / false；接入用 `add-repo --id --path ...`，不接用 `set codeSpaces.enabled false`"),
    ("4", "检索通道", "retrieval.mode",
     "SQLite 全文可查正文并返回片段，Wiki 只查标题和描述。",
     "`initialize --mode wiki|index`"),
    ("5", "定时任务", "automations.engine",
     "定期维护可选客户端任务或 Windows 计划任务。none 表示此方案不安排任务。外部旧任务另行核对。",
     "使用 `schedule status --live` 核实系统任务，另在客户端核实原生任务。"),
    ("6", "日记采集", "diary.enabled",
     "是否自动采集会话写日记，以及采哪些工具、是否跨会话合并。",
     "true / false；`set diary.sources/crossSession/scope`"),
    ("7", "初始生成", "bootstrap.done",
     "是否已按代码空间生成过初始知识库（功能域笔记 + 指针）。",
     "true / false；未生成时跑 `/kb-bootstrap`"),
]


def _fmt_retrieval(r: dict) -> str:
    mode = r.get("mode")
    if mode == "wiki":
        return "Wiki（`wiki`）；标题和描述；无需 SQLite 或桌面应用"
    if mode == "index":
        db = (r.get("index") or {}).get("db") or "?"
        return "Wiki + SQLite（`index`）；正文关键词搜索及命中片段；需要 SQLite FTS5；`%s`" % db
    return "待选择"


def _fmt_dirs(vault: dict) -> str:
    dirs = vault.get("dirs") or {}
    parts = ["%s=%s" % (k, v) for k, v in dirs.items() if isinstance(v, str) and v.strip()]
    return " · ".join(parts) if parts else "（空）"


def build_report(cfg: dict, path: Path) -> str:
    errors, warnings = validate(cfg)
    vault = cfg.get("vault") or {}
    cs = cfg.get("codeSpaces") or {}
    auto = cfg.get("automations") or {}
    diary = cfg.get("diary") or {}
    boot = cfg.get("bootstrap") or {}
    tasks = [t for t in (auto.get("tasks") or []) if isinstance(t, dict)]
    enabled_tasks = [t for t in tasks if t.get("enabled")]

    status = "**已初始化**" if cfg.get("initialized") else "**未初始化**"
    check = "通过（0 错 0 警）" if not errors and not warnings else "通过（%d 错 %d 警）" % (len(errors), len(warnings))
    if errors:
        check = "%d 项错误、%d 项警告" % (len(errors), len(warnings))

    lines = [
        "# 知识库配置",
        "",
        "> 本页由 `kb-init` 生成，**不要手改**。改配置请重跑 `/kb-init`，或用 "
        "`python _automation/tools/kb_config.py set <字段> <值>`。",
        "",
        "| 项 | 值 |",
        "|---|---|",
        "| 状态 | %s |" % status,
        "| 初始化时间 | %s |" % (cfg.get("initializedAt") or "—"),
        "| 配置文件 | `%s` |" % path,
        "| 配置校验 | %s |" % check,
        "| 组件版本 | %s |" % ((cfg.get("component") or {}).get("version") or "—"),
        "",
        "## 一、七项配置",
        "",
        "| # | 配置项 | 当前值 | 作用（它决定什么） | 可选值 / 怎么改 |",
        "|---|---|---|---|---|",
    ]

    values = {
        "1": "`%s`（名称：%s）" % (vault.get("path") or "—", vault.get("name") or "—"),
        "2": "`%s`：%s" % (vault.get("layout") or "—", _fmt_dirs(vault)),
        "3": ("%d 个仓库 / `%s`" % (len(cs.get("repos") or []), cs.get("structure") or "?"))
        if cs.get("enabled") else "未接入（需求原型模式）",
        "4": _fmt_retrieval(cfg.get("retrieval") or {}),
        "5": "`%s`，启用 %d/%d 个任务" % (auto.get("engine") or "?", len(enabled_tasks), len(tasks)),
        "6": ("启用；来源 %s；crossSession=%s；scope=%s" % (
            "、".join(diary.get("sources") or []) or "（未选）",
            diary.get("crossSession"),
            diary.get("scope"),
        )) if diary.get("enabled") else "未启用",
        "7": ("已生成（%s）" % (boot.get("generatedAt") or "时间未记")) if boot.get("done") else "未生成（可跑 `/kb-bootstrap`）",
    }
    for no, name, _key, purpose, how in FIELD_DOCS:
        lines.append("| %s | %s | %s | %s | %s |" % (no, name, values[no], purpose, how))

    lines += ["", "## 二、代码空间明细", ""]
    if cs.get("enabled"):
        lines += [
            "| id | 名称 | 路径 | 分支 | 语言 | 角色 |",
            "|---|---|---|---|---|---|",
        ]
        for r in cs.get("repos") or []:
            lines.append("| `%s` | %s | `%s` | %s | %s | %s |" % (
                r.get("id") or "—", r.get("name") or "—", r.get("path") or "—",
                r.get("branch") or "—", r.get("language") or "—", r.get("role") or "—"))
        lines += ["", "> `id` 是代码指针的第一段（`id:路径#符号`），定下后不要改。"]
    else:
        lines.append("未接入代码仓库。生成时走需求原型模式（需求 / 原型 / 决策 / 交付），不产生代码知识。")

    lines += ["", "## 三、定时任务明细", ""]
    if tasks:
        lines += [
            "| 任务 | 启用 | 引擎 | 计划 | 客户端任务 id |",
            "|---|---|---|---|---|",
        ]
        for t in tasks:
            lines.append("| `%s` | %s | %s | %s | %s |" % (
                t.get("id") or "—", "是" if t.get("enabled") else "否",
                t.get("engine") or auto.get("engine") or "—",
                "`%s`" % (t.get("schedule") or "—"),
                t.get("automationId") or "—"))
    else:
        lines.append("未配置任何定时任务。代码知识不会自动同步，日记不会自动生成。")

    lines += ["", "## 四、日记采集", ""]
    lines += [
        "| 项 | 值 | 说明 |",
        "|---|---|---|",
        "| 是否启用 | %s | 关闭时不会自动写日记 |" % ("是" if diary.get("enabled") else "否"),
        "| 会话来源 | %s | 只采这些工具的会话 |" % ("、".join(diary.get("sources") or []) or "—"),
        "| 跨会话合并 | %s | true=按主题合并；false=按会话分条 |" % diary.get("crossSession"),
        "| 采集范围 | %s | workspace=只采本工作区；all=全部 |" % (diary.get("scope") or "—"),
    ]

    lines += [
        "",
        "## 五、这套配置意味着什么",
        "",
        "- 检索：%s。" % _fmt_retrieval(cfg.get("retrieval") or {}),
        "- 原始笔记保存在知识库目录的 Markdown 文件中。",
        "- 代码知识：%s" % (
            "已按 %d 个仓库生成，指针格式 `id:路径#符号`，可用 `kb_pointer_check.py` 批量校验。"
            % len(cs.get("repos") or []) if boot.get("done") else "尚未生成；跑 `/kb-bootstrap` 后才有功能域笔记。"
        ),
        "- 夜间维护：%s" % (
            "由 %s 引擎承载 %d 个任务。" % (auto.get("engine") or "?", len(enabled_tasks))
            if enabled_tasks else "全部关闭，知识库只靠人工维护。"
        ),
        "",
        "## 六、本次校验",
        "",
    ]
    if errors:
        lines += ["**错误**", ""] + ["- %s" % e for e in errors] + [""]
    if warnings:
        lines += ["**提醒**", ""] + ["- %s" % w for w in warnings] + [""]
    if not errors and not warnings:
        lines.append("无错误、无提醒。")

    return "\n".join(lines).rstrip() + "\n"


def cmd_report(args, path: Path) -> int:
    cfg = load(path)
    text = build_report(cfg, path)
    if args.out:
        out = Path(args.out).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
        print("[OK] 配置回执已写入：%s" % out)
    else:
        print(text, end="")
    return 0


def cmd_reconcile(args, path: Path) -> int:
    """配置 ↔ 知识库结构对账：检查差异、列出影响；--apply 应用安全调整并更新基线。"""
    cfg = load(path)
    pending = pending_summary(cfg)
    state = load_reconcile_state()
    snap = state.get("snapshot") if isinstance(state.get("snapshot"), dict) else {}
    vault = cfg.get("vault") or {}
    vault_root = Path(vault["path"]).expanduser() if (vault.get("path") or "").strip() else None
    dirs = vault.get("dirs") or {}
    actions: list[dict] = []
    notes: list[str] = []

    if vault_root is None:
        notes.append("vault.path 为空")
    elif not vault_root.is_dir():
        notes.append("vault.path 不存在：%s" % vault_root)
    else:
        for name in (dirs.values() if isinstance(dirs, dict) and not vault.get("attachOnly") and not (cfg.get("memory") or {}).get("portable") else []):
            if isinstance(name, str) and name.strip() and not (vault_root / name).is_dir():
                actions.append({"domain": "vault", "action": "mkdir", "target": str(vault_root / name), "safe": True})
    if snap and (snap.get("vault") or {}).get("dirs") != dirs:
        notes.append("vault.dirs 发生变化：旧笔记不会自动重排；请按目录迁移指引调整目录与链接（或改回原映射）。")

    retrieval = cfg.get("retrieval") or {}
    mode = retrieval.get("mode")
    old_mode = (snap.get("retrieval") or {}).get("mode") if snap else None
    index_db = (retrieval.get("index") or {}).get("db")
    if mode == "index":
        if not index_db:
            notes.append("retrieval.mode=index 但 retrieval.index.db 为空")
        elif vault_root and vault_root.is_dir():
            actions.append({"domain": "retrieval", "action": "rebuild-index", "target": str(index_db), "safe": True})
    if snap and old_mode != mode:
        notes.append("检索通道切换：%s → %s。只有 index 会维护全文索引，旧缓存原样保留。" % (old_mode, mode))

    cs = cfg.get("codeSpaces") or {}
    if cs.get("enabled"):
        for repo in (cs.get("repos") or []):
            if isinstance(repo, dict) and repo.get("path") and not Path(repo["path"]).exists():
                notes.append("代码仓库不存在：%s (%s)" % (repo.get("id"), repo.get("path")))
    old_ids = {r.get("id") for r in ((snap.get("codeSpaces") or {}).get("repos") or []) if isinstance(r, dict)}
    new_ids = {r.get("id") for r in (cs.get("repos") or []) if isinstance(r, dict)}
    if snap and old_ids != new_ids:
        added = sorted(str(x) for x in new_ids - old_ids)
        removed = sorted(str(x) for x in old_ids - new_ids)
        notes.append("代码仓库增删：新增 %s；移除 %s —— 新增仓库走 /kb-bootstrap 生成代码知识域；移除仓库需停用/标注对应代码知识笔记"
                     % (added or "无", removed or "无"))

    auto = cfg.get("automations") or {}
    for t in (auto.get("tasks") or []):
        if isinstance(t, dict) and t.get("enabled") and auto.get("engine") == "agent" and not (t.get("automationId") or "").strip():
            notes.append("任务 %s 已启用（engine=agent）但无 automationId：客户端创建后回填 set-task --automation-id" % t.get("id"))
    diary = cfg.get("diary") or {}
    if diary.get("enabled") and not (diary.get("sources") or []):
        notes.append("diary.enabled=true 但 diary.sources 为空")

    applied: list[dict] = []
    if args.apply:
        errors, _ = validate(cfg)
        if errors:
            print("[ERR] 未更新基线：" + "；".join(errors), file=sys.stderr)
            return 2
        for act in actions:
            try:
                if act["action"] == "mkdir":
                    dest = Path(act["target"])
                    if not dest.resolve().is_relative_to(vault_root.resolve()):
                        raise ValueError("目录超出库边界")
                    dest.mkdir(parents=True, exist_ok=True)
                    applied.append(act)
                elif act["action"] == "rebuild-index":
                    from kb_search import build_index
                    build_index(vault_root, Path(act["target"]).expanduser().resolve(),
                                dirs=dirs, settings=retrieval.get("index") or {})
                    applied.append(act)
            except Exception as exc:  # noqa: BLE001 - 回执里报告失败原因
                notes.append("执行失败 %s：%s" % (act["action"], exc))
        if len(applied) != len(actions):
            print("[ERR] 未更新基线：" + "；".join(notes), file=sys.stderr)
            return 2
        mark_reconciled(cfg, note="reconcile --apply")
        receipt = {
            "appliedAt": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "domains": (pending or {}).get("domains", []),
            "applied": applied,
            "notes": notes,
        }
        receipt_path = workspace_root() / "_automation" / "state" / "reconcile-receipt.json"
        receipt_path.parent.mkdir(parents=True, exist_ok=True)
        receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    result = {
        "config": str(path),
        "pending": pending,
        "actions": actions,
        "applied": applied if args.apply else [],
        "notes": notes,
    }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if pending is None:
            print("[OK] 配置与对账基线一致")
        elif pending.get("status") == "unknown":
            print("[WARN] 尚无配置对账基线（--apply 建立基线）")
        else:
            print("[PENDING] 配置自 %s 起变化，域：%s" % (pending.get("since") or "-", "、".join(pending.get("domains") or [])))
        for act in actions:
            print("  [ACTION] %s · %s" % (act["action"], act["target"]))
        for n in notes:
            print("  [NOTE] %s" % n)
        if args.apply:
            print("[OK] 已应用 %d 项安全调整并更新对账基线" % len(applied))
        else:
            print("（仅检查，未改动；确认后加 --apply 应用安全调整并更新基线）")
    if args.apply:
        return 0
    return 0 if pending is None else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="知识库组件配置读写与校验")
    ap.add_argument("--config", help="配置文件路径（默认 <workspace>/.codebuddy/kb-config.json）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("path", help="打印配置路径")
    sub.add_parser("show", help="打印完整配置")
    sub.add_parser("summary", help="打印一行摘要")

    p_val = sub.add_parser("validate", help="校验配置")
    p_val.add_argument("--json", action="store_true")
    p_val.add_argument("--draft", action="store_true", help="检查尚未应用的配置")

    p_doctor = sub.add_parser("doctor", help="检查 Python 和各检索方式的环境，不写入知识库")
    p_doctor.add_argument("--mode", choices=ALLOWED_RETRIEVAL, help="只检查指定方式")
    p_doctor.add_argument("--json", action="store_true", help="输出结构化状态")

    p_rep = sub.add_parser("report", help="生成人读配置回执（markdown）")
    p_rep.add_argument("--out", help="写入文件；不给则打印到 stdout")

    p_rec = sub.add_parser("reconcile", help="配置 → 知识库结构对账：查看差异与影响；可应用安全调整")
    p_rec.add_argument("--apply", action="store_true", help="应用安全调整（建缺失目录 / 重建索引）并更新对账基线")
    p_rec.add_argument("--json", action="store_true", help="输出结构化结果")

    p_set = sub.add_parser("set", help="设置一个字段")
    p_set.add_argument("key")
    p_set.add_argument("value")

    p_add = sub.add_parser("add-repo", help="追加代码仓库")
    p_add.add_argument("--id", required=True)
    p_add.add_argument("--name")
    p_add.add_argument("--path", required=True)
    p_add.add_argument("--branch")
    p_add.add_argument("--language")
    p_add.add_argument("--role", help="backend / frontend / lib / service / docs")
    p_add.add_argument("--notes")

    p_rm = sub.add_parser("remove-repo", help="删除代码仓库")
    p_rm.add_argument("id")

    p_record = sub.add_parser("record-bootstrap", help="验收计划中的代码笔记，通过后记录生成状态")
    p_record.add_argument("--manifest", type=Path, required=True, help="已批准笔记清单 JSON")
    p_record.add_argument("--check-only", action="store_true", help="只检查，不更新配置")

    p_task = sub.add_parser("set-task", help="新增或更新定时任务")
    p_task.add_argument("--id", required=True)
    p_task.add_argument("--enabled", choices=["true", "false"])
    p_task.add_argument("--engine", choices=ALLOWED_ENGINES)
    p_task.add_argument("--schedule")
    p_task.add_argument("--automation-id")
    p_task.add_argument("--template")
    p_task.add_argument("--note")

    p_init = sub.add_parser("initialize", aliases=["mark-initialized"], help="补齐骨架，验证检索后启用")
    p_init.add_argument("--vault", help="目标知识库目录")
    p_init.add_argument("--name", help="知识库名称")
    p_init.add_argument("--mode", choices=ALLOWED_RETRIEVAL,
                        help="wiki：标题与描述；index：SQLite FTS5 正文检索")
    p_init.add_argument("--layout", choices=ALLOWED_LAYOUTS)
    p_init.add_argument("--dirs-file", type=Path, help="custom 的一级目录映射 JSON")
    p_init.add_argument("--existing", action="store_true", help="仅接入已存在的目录")
    sub.add_parser("reset", help="置为未初始化")

    args = ap.parse_args()
    path = config_path(args.config)

    if args.cmd == "path":
        print(path)
        return 0
    if args.cmd == "show":
        print(json.dumps(load(path), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "summary":
        print(summary_line(load(path)))
        return 0
    if args.cmd == "doctor":
        from kb_initialize import doctor

        if not args.mode and path.is_file():
            current = load(path)
            if current.get("initialized"):
                args.mode = current.get("retrieval", {}).get("mode")
        return doctor(args)
    if args.cmd == "validate":
        return cmd_validate(args, path)
    if args.cmd == "report":
        return cmd_report(args, path)
    if args.cmd == "reconcile":
        return cmd_reconcile(args, path)
    if args.cmd == "set":
        return cmd_set(args, path)
    if args.cmd == "add-repo":
        return cmd_add_repo(args, path)
    if args.cmd == "remove-repo":
        return cmd_remove_repo(args, path)
    if args.cmd == "record-bootstrap":
        return cmd_record_bootstrap(args, path)
    if args.cmd == "set-task":
        return cmd_set_task(args, path)
    if args.cmd in ("initialize", "mark-initialized"):
        from kb_initialize import initialize

        return initialize(args, path)
    if args.cmd == "reset":
        return cmd_reset(args, path)

    ap.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
