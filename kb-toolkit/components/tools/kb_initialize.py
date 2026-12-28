"""按已确认的目标准备骨架，验证后再提交工作区配置。"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
from pathlib import Path

from kb_config import ALLOWED_RETRIEVAL, REQUIRED_DIR_KEYS, ROUTE_FILE, TOOLKIT_VERSION, load, mark_reconciled, save
from kb_config import config_path, summary_line, validate, workspace_root
from kb_search import SQLiteError, build_index, find_wiki, parse_frontmatter, probe_sqlite, tokenize, verify_index


DEFAULT_DIRS = {
    "index": "00-索引",
    "workbench": "01-工作台",
    "domain": "09-业务知识",
    "projects": "10-项目",
    "experience": "20-经验",
    "sandbox": "90-独立项目",
    "assets": "99-资产",
}


def check_environment(mode, workspace, vault=None):
    if sys.version_info < (3, 9):
        raise ValueError("需要 Python 3.9+。请更新 Python，并用新解释器运行安装器和初始化")
    templates = workspace / "_automation/kb-templates"
    if not (templates / DEFAULT_DIRS["index"] / ROUTE_FILE).is_file():
        raise ValueError("当前工作区缺少骨架模板。请重装或更新知识库工具包")
    if mode == "wiki":
        return "Markdown 可用。无需数据库或桌面应用", None
    if mode == "index":
        return f"SQLite {probe_sqlite()} 已通过 FTS5 检测", None
    raise ValueError("请选择本地全文或 Wiki。")


def doctor(args):
    checks = {}
    for mode in (args.mode,) if args.mode else ALLOWED_RETRIEVAL:
        try:
            vault = None
            detail, _ = check_environment(mode, workspace_root(), vault)
            checks[mode] = {"ok": True, "detail": detail}
        except (ValueError, TypeError, KeyError, OSError) as exc:
            checks[mode] = {"ok": False, "detail": str(exc)}
    report = {
        "toolkit": TOOLKIT_VERSION, "python": sys.version.split()[0],
        "pythonExecutable": sys.executable, "checks": checks,
    }
    try:
        state = workspace_root() / "_automation" / "state" / "capabilities.json"
        state.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "checkedAt": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
            "toolkit": TOOLKIT_VERSION,
            "python": sys.version.split()[0],
            "pythonExecutable": sys.executable,
            "checks": checks,
        }
        state.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"知识库工具包 {report['toolkit']} · Python {report['python']}")
        print(f"当前解释器 · {report['pythonExecutable']}")
        for mode, check in checks.items():
            status = "可用" if check["ok"] else "需要处理"
            print(f"[{status}] {mode} · {check['detail']}")
    return 0 if any(check["ok"] for check in checks.values()) else 2


def configure(cfg, args):
    vault = cfg["vault"]
    if args.vault:
        vault["path"] = str(Path(args.vault).expanduser().resolve())
        vault["name"] = Path(vault["path"]).name
    if args.name:
        vault["name"] = args.name
    if args.layout:
        vault["layout"] = args.layout
    if args.dirs_file:
        if vault["layout"] != "custom":
            raise ValueError("--dirs-file 适用于 custom 布局")
        dirs = json.loads(args.dirs_file.read_text(encoding="utf-8-sig"))
        if not isinstance(dirs, dict) or any(key not in DEFAULT_DIRS or not isinstance(value, str)
                                             for key, value in dirs.items()):
            raise ValueError("目录映射应使用 index、projects、experience、assets 等目录键及字符串名称")
        vault["dirs"] = dirs
    elif vault["layout"] != "custom":
        vault["dirs"] = {key: value for key, value in DEFAULT_DIRS.items()
                         if vault["layout"] == "default-7" or key in REQUIRED_DIR_KEYS}
    if args.mode:
        cfg["retrieval"]["mode"] = args.mode


def seed_vault(templates, vault, cfg):
    dirs = cfg["vault"]["dirs"]
    remap = {default: dirs.get(key) for key, default in DEFAULT_DIRS.items()}
    directory_pattern = re.compile("|".join(map(re.escape, remap)))
    for directory in dirs.values():
        if directory:
            target = vault / directory
            if not target.resolve().is_relative_to(vault):
                raise ValueError(f"目录映射指向库外：{directory}")
            target.mkdir(exist_ok=True)
    for template in sorted(templates.rglob("*.md")):
        rel = template.relative_to(templates)
        top = rel.parts[0]
        if top in remap:
            if not remap[top]:
                continue
            rel = Path(remap[top], *rel.parts[1:])
        target = vault / rel
        if not target.resolve().is_relative_to(vault):
            raise ValueError(f"模板目标指向库外：{rel}")
        if target.is_file():
            continue
        if target.exists() or target.is_symlink():
            raise ValueError(f"模板目标不是可新建的笔记路径：{rel}")
        text = template.read_text(encoding="utf-8-sig").replace("{{" + "VAULT_NAME}}", cfg["vault"]["name"])
        if template.name == ROUTE_FILE and cfg["vault"]["layout"] != "default-7":
            text = text.replace("7 个一级目录", f"{sum(bool(value) for value in dirs.values())} 个一级目录")
            text = "\n".join(line for line in text.split("\n") if not (
                line.startswith(("├── ", "└── ")) and any(
                    line[4:].startswith(default + "/") for default, name in remap.items() if not name
                )
            ))
            # 非默认布局下排除区/业务域的固定目录名可能不存在：换成不绑定具体目录的表述
            text = re.sub(
                r"(?m)^2\. \*\*⛔ 默认不检索区\*\*：[^\n]*$",
                "2. **⛔ 默认不检索区**：运行时产物、日记、审核报告、任务日志与独立/实验项目等目录（以本库实际目录为准）—— 默认不读、不检索、不引用，用户点名才读；**活跃入口指向它们的链接仍须有效**。",
                text,
            )
            if not dirs.get("domain"):
                text = text.replace(
                    "**做业务前先读 [[业务知识总述]]** —— 口径以 `09-业务知识` 为准；项目引用该域，不复制。",
                    "**业务口径**：若本库有业务知识域，以其总述页为准；项目引用该域，不复制。",
                )
        text = directory_pattern.sub(lambda match: remap[match[0]] or match[0], text)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with target.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(text)
        except FileExistsError:
            if not target.is_file():
                raise


def initialize(args, path: Path) -> int:
    try:
        cfg = load(path)
        previous_vault = cfg["vault"].get("path")
        previous_projects = cfg["vault"].get("dirs", {}).get("projects")
        configure(cfg, args)
        workspace = workspace_root()
        mode = cfg["retrieval"]["mode"]
        if mode is None:
            raise ValueError("请先选择 --mode index 或 wiki。")
        cfg["retrieval"].setdefault("index", {})["buildOnDemand"] = mode == "index"
        bound = cfg["vault"].get("path")
        detail, _ = check_environment(mode, workspace)
        print(f"[OK] 环境筛查 · {detail}")
        errors, _ = validate(cfg, draft=True)
        if errors:
            raise ValueError("\n".join(errors))
        templates = workspace / "_automation/kb-templates"
        vault = Path(cfg["vault"]["path"]).expanduser().resolve()
        cfg["vault"]["path"] = str(vault)
        if ((previous_vault and Path(previous_vault).expanduser().resolve() != vault)
                or previous_projects != cfg["vault"]["dirs"].get("projects")):
            cfg["bootstrap"].update(done=False, generatedAt=None, domains=[])
        if args.existing:
            if not vault.is_dir():
                raise ValueError("目标库目录不存在。")
        else:
            vault.mkdir(parents=True, exist_ok=True)
        seed_vault(templates, vault, cfg)
        route = Path(cfg["vault"]["dirs"]["index"]) / ROUTE_FILE
        route_text = (vault / route).read_text(encoding="utf-8-sig")
        _, start = parse_frontmatter(route_text.splitlines())
        terms = tokenize("\n".join(route_text.splitlines()[start:]))
        if not re.search(r"^#{1,6}\s+\S", route_text, re.MULTILINE):
            raise ValueError("路由页没有可检索的 Markdown 标题")
        if mode == "index":
            if not terms:
                raise ValueError("路由页没有可供 SQLite 检索的关键词")
            index = Path(cfg["retrieval"]["index"]["db"]).expanduser().resolve()
            cfg["retrieval"]["index"]["db"] = str(index)
            build_index(vault, index, dirs=cfg["vault"]["dirs"], settings=cfg.get("retrieval", {}).get("index") or {})
            if not verify_index(index, route.as_posix(), terms[0]):
                raise ValueError("本地索引未检索到目标库的路由页")
        elif not any(row["path"] == route.as_posix() for row in find_wiki(
            vault, route.stem, route.as_posix(), False, cfg["vault"]["dirs"]
        )):
            raise ValueError("Wiki 标题查询未检索到目标库的路由页")
        cfg["component"]["version"] = TOOLKIT_VERSION
        cfg["initialized"] = True
        cfg["initializedAt"] = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        errors, _ = validate(cfg)
        if errors:
            raise ValueError("\n".join(errors))
        # 旧自动化兼容入口。启动钩子、检索、校验均以正式配置为准。
        (workspace / ".codebuddy/kb-path.txt").write_text(str(vault) + "\n", encoding="utf-8")
        save(path, cfg)
        mark_reconciled(cfg, note="initialize")
        print(f"[OK] 已验证 {mode} 并启用知识库｜{summary_line(cfg)}")
        if cfg["codeSpaces"]["enabled"] and not cfg["bootstrap"]["done"]:
            print("[下一步] 已接入代码空间，请在 /kb-init 中进入 /kb-bootstrap 的 Plan 模式。")
        return 0
    except (OSError, ValueError, TypeError, KeyError, IndexError, SQLiteError) as exc:
        print(f"[ERR] 初始化未生效：{exc}", file=sys.stderr)
        return 2
