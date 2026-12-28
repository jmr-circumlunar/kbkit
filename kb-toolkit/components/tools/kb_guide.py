"""按已有配置和用户选择接入。项目入口、记忆来源和后台运行各自独立。"""
from __future__ import annotations
import argparse
import copy
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from datetime import datetime
from kb_config import TOOLKIT_VERSION, ALLOWED_SOURCES, validate, workspace_root
from kb_write import WriteError, unlinked_path, atomic_write
from kb_memory import segment, check_secret
import kb_schedule

MODES = {"index": "本地全文，Agent 按正文找依据。首次建索引，以后按需增量刷新",
         "wiki": "仅查标题和说明，无索引。仍可回读选中笔记和项目记忆"}
ENTRY = {"none": "按需手动调用", "instructions": "项目 AGENTS.md（适合 Codex）",
         "codebuddy": "CodeBuddy SessionStart", "both": "两种入口都用"}
ENGINES = {"none": "不安排后台执行", "codex": "Codex 客户端任务", "windows": "Windows 计划任务"}
KEEP = "保留现状"


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}


def data(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def invoke(*cmd, structured=False):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
    env.pop("KB_CONFIG", None)
    p = subprocess.run([sys.executable, "-B", "-X", "utf8", *map(str, cmd)], env=env,
                       encoding="utf-8", errors="replace", capture_output=True)
    if p.returncode:
        raise ValueError((p.stderr or p.stdout or "命令未完成")[-1600:].strip())
    return json.loads(p.stdout) if structured else p.stdout.strip()


def pick(title, options, default):
    keys = list(options)
    print("\n" + title)
    for i, key in enumerate(keys, 1):
        print(f"  {i}. {options[key]}" + (" （建议）" if key == default else ""))
    while True:
        raw = input("输入序号，回车采用建议 > ").strip()
        if not raw:
            return default
        if raw in keys:
            return raw
        if raw.isdigit() and 1 <= int(raw) <= len(keys):
            return keys[int(raw)-1]


def ask(a, cfg, root):
    if not cfg and not a.project:
        a.project = input(f"项目名，回车使用 {root.name} > ").strip() or root.name
    if not cfg and not a.vault:
        value = input("已有笔记库请填其目录，回车在项目内新建独立库 > ").strip().strip('"')
        if value:
            a.vault, a.existing = Path(value).expanduser().resolve(), True
    if not a.client:
        a.client = pick("平时用哪个 Agent？", {"codex":"Codex", "codebuddy":"CodeBuddy", "other":"其他或混用"}, "other")
    if not a.budget:
        a.budget = pick("平时主要怎么用？", {"standard":"日常查资料，优先找准原文", "low":"低资源，只按目录和标题找资料"}, "standard")
    if not a.mode:
        suggested = (cfg.get("retrieval") or {}).get("mode") or ("wiki" if a.budget == "low" else "index")
        print("仅选择本地全文后建立索引，不要求后台常驻或开启定时任务。")
        a.mode = pick("主要怎么查找和保存笔记？", MODES, suggested)
    if not a.session:
        suggested = {"codex":"instructions", "codebuddy":"codebuddy"}.get(a.client, "none")
        a.session = pick("新会话如何接续项目？", ({"keep":KEEP} if cfg else {}) | ENTRY, "keep" if cfg else suggested)
        if a.session == "keep":
            a.session = None
    if not a.engine:
        options = dict(ENGINES)
        if os.name != "nt":
            options.pop("windows")
        a.engine = pick("是否定期维护？每次运行都可能消耗模型额度。", ({"keep":KEEP} if cfg else {}) | options,
                        "keep" if cfg else "none")
        if a.engine == "keep":
            a.engine = None
    if a.engine in ("windows", "codex"):
        if not a.tasks:
            print("可按需组合，时间按照执行端本地时区核对。")
            keys = list(kb_schedule.TASKS)
            for i, (label, hour, freq) in enumerate(kb_schedule.TASKS.values(), 1):
                print(f"  {i}. {label} {freq} {hour}")
            raw = input("输入序号，用逗号分开。回车选项目整理和候选审核 > ").strip() or "daily,audit"
            a.tasks = ",".join(keys[int(v)-1] if v.isdigit() and 1 <= int(v) <= len(keys) else v
                               for v in re.split(r"[,， ]+", raw))
            for key in a.tasks.split(","):
                if key not in kb_schedule.TASKS:
                    raise ValueError("请核对任务选择。")
                label, hour, _ = kb_schedule.TASKS[key]
                value = input(f"{label} 时间，回车使用 {hour} > ").strip()
                if value:
                    a.time.append(key + "=" + value)
        if not a.policy and set(a.tasks.split(",")) & {"audit","full"}:
            a.policy = pick("审核后如何处理？", {"review":"只给建议，等人确认", "verified":"允许自动新增已核实的文件事实，冲突和修订仍留给人确认"}, "review")
        if a.engine == "windows" and not a.runner:
            a.runner = pick("使用哪个已登录的命令行？", {"codex":"Codex CLI", "codebuddy":"CodeBuddy CLI"},
                            "codebuddy" if a.client == "codebuddy" else "codex")
        if not a.sources and "daily" in a.tasks.split(","):
            value = input("授权按日期在库外提取本项目聊天片段（codex、codebuddy、manual 等，逗号分隔，none 关闭），回车保留现状，新项目默认关闭 > ").strip()
            if value:
                a.sources = value.replace("，", ",")


def update_config(ws, cfg_path, marker, cfg, mode, sources, a, cli):
    old = cfg_path.read_bytes()
    if json.loads(old.decode("utf-8-sig")) != cfg:
        raise ValueError("配置已变化，请重新预览。")
    target = copy.deepcopy(cfg)
    vault = Path(cfg["vault"]["path"]).resolve()
    changed = mode != cfg["retrieval"]["mode"]
    modifying = changed or sources is not None and (cfg["diary"].get("sources") != sources or cfg["diary"].get("scope") != "workspace" or bool(sources) != cfg["diary"].get("enabled") or bool(sources) != cfg["diary"].get("crossSession"))
    if not modifying:
        return
    if any(row.get("enabled") for row in cfg.get("automations", {}).get("tasks", [])):
        raise ValueError("已启用任务可能仍保存旧通道或会话权限，请先核对、停用并在变更后重新生成任务。")
    raw_marker = marker.read_bytes() if marker.is_file() else None
    if changed:
        idx = target["retrieval"].setdefault("index", {})
        idx.update(buildOnDemand=mode == "index")
        if mode == "index":
            from kb_search import probe_sqlite
            probe_sqlite()
            if not idx.get("db"):
                idx["db"] = str(unlinked_path(ws, "_automation/state/kb-index/index.db"))
        target["retrieval"]["mode"] = mode
    if sources is not None:
        target["diary"].update(enabled=bool(sources), crossSession=bool(sources), sources=sources, scope="workspace")
    errors, _ = validate(target)
    if errors:
        raise ValueError("；".join(errors))
    snapshot = unlinked_path(ws, "_automation/backups/guide-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f") + "/kb-config.json")
    atomic_write(snapshot, old, create_only=True)
    fresh = data(target)
    new_marker = None
    if raw_marker and changed:
        atomic_write(snapshot.with_name("toolkit.json"), raw_marker, create_only=True)
        new_marker = data(dict(json.loads(raw_marker.decode("utf-8-sig")), mode=mode))
    atomic_write(cfg_path, fresh, expected=old)
    wrote_marker = False
    try:
        if new_marker:
            atomic_write(marker, new_marker, expected=raw_marker)
            wrote_marker = True
        invoke(cli, "validate")
        invoke(cli, "reconcile", "--apply")
    except Exception:
        if wrote_marker:
            atomic_write(marker, raw_marker, expected=new_marker)
        atomic_write(cfg_path, old, expected=fresh)
        raise


def configure(a, package):
    home = workspace_root()
    root = (a.workspace or (home.parent if home.name == ".kb" else home)).expanduser().resolve()
    if not root.is_dir() or root == Path(root.anchor):
        raise ValueError("请选择已存在的项目目录。")
    portable = unlinked_path(root, ".kb")
    marker = unlinked_path(portable, "toolkit.json")
    full = unlinked_path(root, ".codebuddy/kb-config.json")
    sidecar = unlinked_path(root, ".codebuddy/hooks/kb-config-path.txt")
    if sidecar.is_file():
        bound = sidecar.read_text(encoding="utf-8-sig").strip()
        if bound and (not full.is_file() or Path(bound).expanduser().resolve() != full):
            raise ValueError("项目已有其他配置指向，请先核对 .codebuddy/hooks/kb-config-path.txt，避免新建第二套。")
    if full.exists() and marker.exists():
        raise ValueError("发现两套配置，请先核对项目绑定，勿重复安装。")
    ws = root if full.is_file() else portable
    if package is None and ws != home:
        raise ValueError("已安装的入口仅配置所属项目。")
    config = unlinked_path(ws, ".codebuddy/kb-config.json")
    raw = read(config)
    profile = read(marker)
    cfg = raw if raw.get("initialized") else {}
    cli = unlinked_path(ws, "_automation/tools/kb.py" if ws == root else "kb.py")
    if cfg and a.vault and a.vault.expanduser().resolve() != Path(cfg["vault"]["path"]).resolve():
        raise ValueError("已有项目不能直接更换知识库，先依照升级与兼容指南核对。")
    selected = cfg.get("vault", {}).get("path") or profile.get("vault") or a.vault
    vault = Path(selected).expanduser().resolve() if selected else None
    current = cfg.get("retrieval", {}).get("mode")
    info = dict(projectRoot=str(root), workspace=str(ws), configured=bool(cfg), version=raw.get("component", {}).get("version"),
                project=cfg.get("memory", {}).get("project"), vault=str(vault) if vault else None, mode=current,
                modes=MODES, engine=cfg.get("automations", {}).get("engine"),
                tasks=[{"id": r.get("id"), "enabled": r.get("enabled")} for r in cfg.get("automations", {}).get("tasks", [])],
                projectInstructions=(root / "AGENTS.md").is_file(), codebuddySettings=(root / ".codebuddy/settings.json").is_file(),
                platform=sys.platform, availableTasks=kb_schedule.TASKS,
                note="只检查配置和安装痕迹。用 session status、schedule status --live 和客户端实际记录核对运行状态。")
    if a.inspect:
        info["recommendation"] = {
            "mode": current or ("wiki" if a.budget == "low" else "index"),
            "session": "keep" if cfg else {"codex":"instructions", "codebuddy":"codebuddy"}.get(a.client, "none"),
            "engine": "keep" if cfg else "none",
            "why": ("优先保留原有检索和会话设置，按需要调整。" if cfg else
                    "低资源模式按标题定位。" if a.budget == "low" else "日常工作优先查正文，并回读证据。"),
            "budget": "尽量减少后台工作，保留手动回查。" if a.budget == "low" else "可按需选择日常整理和审核。"}
        info["sourceAccess"] = {"enabled": bool((cfg.get("diary") or {}).get("enabled")),
                                "sources": (cfg.get("diary") or {}).get("sources", [])}
        return info
    if ws == root and not cfg:
        raise ValueError("已有进阶配置草稿，请用原工作区 kb.py init 或 /kb-init 完成初始化。")
    if cfg and (info["version"] != TOOLKIT_VERSION or not (ws / "_automation/tools/kb_guide.py").is_file()):
        raise ValueError("已有旧版工作区，请先按 docs/升级与兼容.md 原地升级。")
    if a.ask:
        ask(a, cfg, root)
    name = segment(a.project or info["project"] or profile.get("project") or root.name, "项目名")
    check_secret(name)
    if info["project"] and name != info["project"]:
        raise ValueError("项目已绑定其他名称，请核对后重试。")
    if cfg and a.projects_dir and cfg["vault"]["dirs"]["projects"] != a.projects_dir:
        raise ValueError("项目一级目录已绑定，请先核对旧配置。")
    a.project = name
    mode = a.mode or current or profile.get("mode")
    if not mode:
        raise ValueError("请用 --ask 交互选择，或明确 --mode index 或 wiki。尚未建立全文索引。")
    if a.tasks or a.time or a.runner or a.policy:
        if a.engine not in ("codex", "windows"):
            raise ValueError("请先明确任务引擎。")
    if a.engine == "windows" and os.name != "nt":
        raise ValueError("Windows 计划任务仅支持 Windows，请在本机选择 Codex 或关闭。")
    sources = None if a.sources is None else ([] if a.sources == "none" else [s.strip() for s in a.sources.split(",")])
    if sources is not None and (set(sources) - set(ALLOWED_SOURCES) or len(set(sources)) != len(sources)):
        raise ValueError("请使用不重复的已授权来源 " + ",".join(ALLOWED_SOURCES))
    vault = Path(a.vault or vault or ws / "知识库").expanduser().resolve()
    launch = []
    if not cfg:
        if package is None:
            raise ValueError("请从解压包运行 guide.py。")
        launch = [package / "start.py", "--workspace", root, "--mode", mode, "--project", name]
        for flag, val in (("--vault", a.vault), ("--projects-dir", a.projects_dir)):
            if val:
                launch.extend([flag, val])
        if a.existing:
            launch.append("--existing")
        invoke(*launch, "--dry-run")
    elif mode == "index" and current != mode:
        from kb_search import probe_sqlite
        probe_sqlite()
    simulated = copy.deepcopy(cfg) if cfg else dict(memory=dict(portable=True, root=str(root)), vault=dict(path=str(vault)),
                                                    retrieval={}, diary={}, automations=dict(tasks=[]))
    simulated["retrieval"]["mode"] = mode
    if sources is not None:
        simulated["diary"].update(enabled=bool(sources), crossSession=bool(sources), sources=sources, scope="workspace")
    plan = kb_schedule.plan(ws, simulated, a) if a.engine else {}
    chosen = plan.get("selected", [])
    result = dict(result="preview", project=name, vault=str(vault), mode=mode, retrieval=MODES[mode],
                  session=ENTRY.get(a.session, KEEP if cfg else ENTRY["none"]),
                  sources=sources if sources is not None else KEEP if cfg else [],
                  schedule=ENGINES.get(a.engine, KEEP if cfg else ENGINES["none"]),
                  plannedRunsPerWeek=plan.get("plannedRunsPerWeek", KEEP if cfg else 0),
                  tasks=[{k: row.get(k) for k in ("id","label","time","frequency","runner","runnerReady","policy")} for row in chosen],
                  note="只保存已选配置。不会注册或停用后台任务。")
    if current and current != mode and not a.session:
        current_entry = invoke(cli, "session", "status", "--project", name, structured=True)
        managed = set(current_entry["managed"])
        if managed:
            a.session = "both" if len(managed) == 2 else managed.pop()
            result["session"] = "刷新已有受管入口的检索指引"
    if current and current != mode:
        result["switch"] = f"{current} → {mode}。不删除旧索引、不迁移旧草稿和历史。请核对旧任务的检索方式。"
    if a.ask:
        if chosen:
            print(f"选中 {len(chosen)} 项，每周预计触发 {plan['plannedRunsPerWeek']} 次，每次可能消耗模型额度。")
            if any(r.get("frequency") == "周一至周六" for r in chosen):
                print("周日全量检查包含候选审核，当天不重复执行单独审核。")
        print(data(result).decode())
        a.apply = input("按以上选择保存？输入 y 确认，其余只预览 > ").strip().lower() == "y"
    if not a.apply:
        return result
    if launch:
        invoke(*launch)
        cfg = read(config)
    if not cli.is_file():
        raise ValueError("未找到工作区工具，请按升级指南修复。")
    params = [cli, "session", "configure", "--mode", a.session, "--project", name] if a.session else []
    if params:
        invoke(*params, structured=True)
    update_config(ws, config, marker, cfg, mode, sources, a, cli)
    if params:
        result["entry"] = invoke(*params, "--apply", structured=True)
    if a.engine:
        flags = [cli, "schedule", "plan", "--engine", a.engine, "--project", name]
        if a.tasks:
            flags += ["--tasks", a.tasks]
        if a.policy:
            flags += ["--policy", a.policy]
        if a.runner:
            flags += ["--runner", a.runner]
        for pair in a.time:
            flags += ["--time", pair]
        saved = invoke(*flags, "--apply", structured=True)
        result["tasks"] = [{k:r.get(k) for k in ("id","name","schedule","enabled","status","policy")} for r in saved["selected"]]
    result.update(result="configured", cli=str(cli), next="运行 session status、schedule status 和 inventory，核对一条真实记忆并写后回查。")
    if chosen:
        result["activation"] = ("核对已有任务。使用 schedule show --task 任务名 获取完整提示，在 Codex 创建并回读，再 bind 真实 ID。"
                                if a.engine == "codex" else "先用 schedule status --live 排重，再逐项预览 register 并确认执行。")
    return result


def main(package=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    if package:
        parser.add_argument("--workspace", type=Path, required=True)
        parser.add_argument("--vault", type=Path)
        parser.add_argument("--projects-dir")
        parser.add_argument("--existing", action="store_true")
    else:
        parser.set_defaults(workspace=None, vault=None, projects_dir=None, existing=False)
    parser.add_argument("--project")
    parser.add_argument("--client", choices=["codex","codebuddy","other"])
    parser.add_argument("--budget", choices=["low","standard"])
    parser.add_argument("--mode", choices=MODES)
    parser.add_argument("--session", choices=ENTRY)
    parser.add_argument("--engine", choices=ENGINES)
    parser.add_argument("--tasks", help="逗号分隔的任务键 " + ",".join(kb_schedule.TASKS))
    parser.add_argument("--time", action="append", default=[])
    parser.add_argument("--policy", choices=["review","verified"], help="审核任务的入库权限")
    parser.add_argument("--runner", choices=["codex","codebuddy"])
    parser.add_argument("--sources", help="none 或授权的项目会话来源，逗号分隔 " + ",".join(ALLOWED_SOURCES))
    action = parser.add_mutually_exclusive_group()
    for k in ("inspect", "ask", "apply"):
        action.add_argument("--"+k, action="store_true")
    args = parser.parse_args()
    try:
        result = configure(args, package)
        print(data(result).decode(), end="")
        return 0
    except (ValueError, OSError, WriteError, KeyError, TypeError, EOFError, RuntimeError) as exc:
        print(json.dumps(dict(error=str(exc), next="先用 --inspect 核对已完成的步骤。保留已有配置，不自动切换通道或注册任务。"),
                         ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
