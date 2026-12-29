#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb_selftest.py — 组件安装自检（真实工作区 + 合成库冒烟，只读/临时目录写）

用法：
  python _automation/tools/kb_selftest.py [--workspace <ws>] [--json]

检查项：
  1. 核心工具可导入（kb_config / kb_search / kb_initialize / check_gates / normalize_frontmatter）
  2. 配置校验通过（kb_config.validate）
  3. 合成库冒烟：建临时 vault → 建索引 → 检索 / 过滤 / 符号 / 分面 → 清理
  4. 会话启动 hook 注入：输出合法 JSON 且注入非空、已初始化时不是 INIT-GATE
  5. 当前检索通道就绪：index 索引存在且可查询 / wiki 路由页可查
  6. 配置对账基线：无待对账（pending_summary 为 None）或有提示
  7. 门禁/巡检脚本可在当前库运行（不修改文件）
  8. 可选：工作区 _automation/gate-overrides.json 存在时校验其可被 check_gates 加载
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TOOLS = Path(__file__).resolve().parent


def _import_ok(name):
    try:
        __import__(name)
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def synthetic_smoke() -> tuple[bool, list[str]]:
    """在临时目录建一个 6 篇的合成库，验证建索引/检索/符号/标签/分面/门禁。"""
    notes = []
    tmp = Path(tempfile.mkdtemp(prefix="kb-selftest-"))
    try:
        vault = tmp / "vault"
        (vault / "00-索引").mkdir(parents=True)
        (vault / "10-项目" / "演示" / "主题").mkdir(parents=True)
        (vault / "00-索引" / "工作空间上下文.md").write_text(
            "---\ntype: index\ntitle: 路由层\nstate: 生效\ncreated: 2026-01-01\nupdated: 2026-01-01\n---\n\n"
            "# 路由层\n\n- 入口 [[10-项目/演示/主题/符号样本]]\n", encoding="utf-8")
        (vault / "10-项目" / "演示" / "00-演示-索引.md").write_text(
            "---\ntype: index\ntitle: 演示索引\nstate: 生效\ncreated: 2026-01-01\nupdated: 2026-01-01\n---\n\n"
            "# 演示索引\n\n- [[10-项目/演示/主题/符号样本]]\n", encoding="utf-8")
        (vault / "10-项目" / "演示" / "主题" / "符号样本.md").write_text(
            "---\ntype: note\ntitle: 符号样本\nkind: 现状\nstate: 生效\nproject: 演示\n"
            "tags: [演示标签, 架构]\ncreated: 2026-01-01\nupdated: 2026-01-01\nsource: selftest\n---\n\n"
            "# 符号样本\n\n## 一、标识符\n\n这里有一个标识符 KbSel_Probe_2026 用于精确符号检索。\n\n"
            "## 二、中文\n\n中文路由层检索也要能命中。\n", encoding="utf-8")
        (vault / "10-项目" / "演示" / "主题" / "普通笔记.md").write_text(
            "---\ntype: note\ntitle: 普通笔记\nkind: 设计\nstate: 生效\nprogress: 进行中\n实现对照: 尚未实现\n"
            "project: 演示\ncreated: 2026-01-01\nupdated: 2026-01-01\n---\n\n# 普通笔记\n\n正文内容。\n", encoding="utf-8")
        (vault / "20-经验").mkdir(parents=True)
        (vault / "20-经验" / "经验条目.md").write_text(
            "---\ntype: note\ntitle: 经验条目\nkind: 经验\nstate: 生效\ncreated: 2026-01-01\nupdated: 2026-01-01\n---\n\n"
            "# 经验条目\n\n一条经验。\n", encoding="utf-8")
        (vault / "99-资产").mkdir(parents=True)
        (vault / "99-资产" / "说明.md").write_text(
            "---\ntype: note\ntitle: 资产说明\nkind: 现状\nstate: 生效\ncreated: 2026-01-01\nupdated: 2026-01-01\n---\n\n"
            "# 资产说明\n\n说明。\n", encoding="utf-8")

        import kb_search
        idx = tmp / "index.db"
        kb_search.build_index(vault, idx, full=True, dirs={"workbench": "01-工作台", "sandbox": "90-独立项目"})
        code = _run_cli([sys.executable, str(TOOLS / "kb_search.py"), "--vault", str(vault), "--index", str(idx),
                         "search", "KbSel_Probe_2026", "-k", "3", "--json"])
        data = json.loads(code)
        ok_sym = isinstance(data, list) and any(x.get("path", "").endswith("符号样本.md") for x in data)
        sym = _run_cli([sys.executable, str(TOOLS / "kb_search.py"), "--vault", str(vault), "--index", str(idx),
                        "search", "--symbols", "KbSel_Probe_2026", "-k", "3", "--json"])
        ok_sym2 = isinstance(json.loads(sym), list) and len(json.loads(sym)) >= 1
        tg = _run_cli([sys.executable, str(TOOLS / "kb_search.py"), "--vault", str(vault), "--index", str(idx),
                       "search", "中文", "--tag", "演示标签", "-k", "3", "--json"])
        ok_tag = any(x.get("path", "").endswith("符号样本.md") for x in json.loads(tg))
        fa = _run_cli([sys.executable, str(TOOLS / "kb_search.py"), "--vault", str(vault), "--index", str(idx),
                       "facets", "--json"])
        ok_fa = "kind" in json.loads(fa)
        notes.append("synthetic: search=%s symbols=%s tag=%s facets=%s" % (ok_sym, ok_sym2, ok_tag, ok_fa))
        return (ok_sym and ok_sym2 and ok_tag and ok_fa), notes
    except Exception as exc:  # noqa: BLE001
        return False, ["synthetic smoke error: %s" % exc]
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _run_cli(cmd: list[str]) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    if p.returncode not in (0, 1):
        raise RuntimeError("cmd failed (%s): %s" % (p.returncode, (p.stderr or p.stdout)[:300]))
    return p.stdout


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="知识库组件自检")
    ap.add_argument("--workspace", help="工作区根目录（默认由工具位置推断）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    ws = Path(args.workspace).expanduser().resolve() if args.workspace else TOOLS.parents[1]
    results = []

    def add(name, ok, detail=""):
        results.append({"name": name, "ok": bool(ok), "detail": str(detail)[:400]})

    # 1. imports
    bad = []
    for mod in ("kb_config", "kb_search", "kb_initialize", "check_gates", "normalize_frontmatter",
                "kb_write", "kb_backup", "kb_upgrade", "kb_memory"):
        ok, err = _import_ok(mod)
        if not ok:
            bad.append("%s: %s" % (mod, err))
    add("核心工具可导入", not bad, "; ".join(bad))
    portable = (ws / "toolkit.json").is_file() and (ws / "kb.py").is_file()
    required = ("kb.py", "kb_memory.py") if portable else ("kb.py", "kb_task.py")
    missing_files = [name for name in required if not ((TOOLS / name).is_file() or (TOOLS.parent / name).is_file())]
    add("统一入口 / 记忆工具存在" if portable else "统一入口 / 任务执行器存在", not missing_files, "缺失: " + ", ".join(missing_files) if missing_files else "")

    # 2. config
    cfg = None
    cfg_path = ws / ".codebuddy" / "kb-config.json"
    try:
        import kb_config
        if cfg_path.is_file():
            cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            errors, warnings = kb_config.validate(cfg)
            add("配置校验", not errors, "; ".join(errors) if errors else ("warnings=%d" % len(warnings)))
        else:
            add("配置校验", False, "缺少 %s（需先 install + initialize）" % cfg_path)
    except Exception as exc:  # noqa: BLE001
        add("配置校验", False, str(exc))

    # 3. synthetic smoke
    if cfg and cfg.get("retrieval", {}).get("mode") == "wiki":
        import kb_search
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "交接样例.md"
            sample.write_text("# 交接样例\n", encoding="utf-8")
            add("Wiki 合成库", bool(list(kb_search.find_wiki(Path(tmp), "交接样例", "", False, {}))))
    elif cfg and cfg.get("retrieval", {}).get("mode") == "index":
        ok, detail = synthetic_smoke()
        add("合成库冒烟（建索引/检索/符号/标签/分面）", ok, " | ".join(detail))

    # 4. hook
    try:
        hook = ws / ".codebuddy" / "hooks" / "load-kb.py"
        if portable:
            add("项目接力说明", (ws / "接力.md").is_file(), "自动加载的实际状态见 session status")
        elif not hook.is_file():
            add("hook 注入", False, "缺少 %s" % hook)
        else:
            p = subprocess.run([sys.executable, str(hook)], input=json.dumps({"cwd": str(ws), "hook_event_name": "SessionStart"}),
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=40)
            txt = (p.stdout or "").strip()
            payload = json.loads(txt)
            ctx = ((payload.get("hookSpecificOutput") or {}).get("additionalContext") or "")
            ok = bool(ctx) and "[KB-INIT-GATE]" not in ctx and "[KB-CAPABILITY-WARN]" not in ctx
            add("hook 注入", ok, ("len=%d" % len(ctx)) if ok else txt[:200])
    except Exception as exc:  # noqa: BLE001
        add("hook 注入", False, str(exc))

    # 5. retrieval mode readiness
    try:
        if cfg:
            mode = (cfg.get("retrieval") or {}).get("mode")
            if mode == "index":
                db = Path(((cfg.get("retrieval") or {}).get("index") or {}).get("db") or "").expanduser()
                ok = db.is_file()
                if ok:
                    p = subprocess.run([sys.executable, str(TOOLS / "kb_search.py"), "--config", str(cfg_path),
                                        "stats"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
                    ok = p.returncode == 0
                    add("检索通道 index 就绪", ok, (p.stdout or p.stderr).strip().splitlines()[0] if (p.stdout or p.stderr).strip() else "")
                else:
                    add("检索通道 index 就绪", False, "索引不存在：%s（运行 kb_search.py build）" % db)
            elif mode == "wiki":
                add("检索通道 wiki 就绪", True, "无需索引")
            else:
                add("检索通道就绪", False, "retrieval.mode 未设置")
    except Exception as exc:  # noqa: BLE001
        add("检索通道就绪", False, str(exc))

    # 5b. optional workspace gate overrides
    try:
        gate_ov = TOOLS.parent / "gate-overrides.json"
        if gate_ov.is_file():
            import check_gates
            check_gates.apply_workspace_overrides()
            changed = (bool(check_gates.VOL_WHITELIST)
                       or check_gates.DIR_EXCLUDE != check_gates._DEFAULT_DIR_EXCLUDE
                       or check_gates.KIND_BY_DIR != check_gates._DEFAULT_KIND_BY_DIR)
            add("工作区门禁例外可加载", changed, "" if changed else "gate-overrides.json 未生效")
    except Exception as exc:  # noqa: BLE001
        add("工作区门禁例外可加载", False, str(exc))

    # 6. reconcile baseline
    try:
        import kb_config
        if cfg:
            pending = kb_config.pending_summary(cfg)
            add("配置对账基线", pending is None, "" if pending is None else json.dumps(pending, ensure_ascii=False))
    except Exception as exc:  # noqa: BLE001
        add("配置对账基线", False, str(exc))

    gate_count = None
    # 7. gates script runnable on current vault
    try:
        if cfg:
            vault = Path((cfg.get("vault") or {}).get("path") or "")
            p = subprocess.run([sys.executable, str(TOOLS / "check_gates.py"), "--vault", str(vault), "--json"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
            ok = p.returncode == 0
            detail = ""
            if ok:
                try:
                    gate_count = int(json.loads(p.stdout)["fail_total"])
                    detail = "fail_total=%s" % gate_count
                except (KeyError, ValueError, TypeError):
                    ok, detail = False, "无法解析门禁回执"
            add("门禁脚本可运行（只读）", ok, detail or (p.stderr or "")[:200])
    except Exception as exc:  # noqa: BLE001
        add("门禁脚本可运行（只读）", False, str(exc))

    failed = [r for r in results if not r["ok"]]
    if args.json:
        print(json.dumps({"workspace": str(ws), "ok": not failed, "gate_violations": gate_count, "results": results}, ensure_ascii=False, indent=2))
    else:
        print("知识库组件自检 · workspace=%s" % ws)
        for r in results:
            print("  [%s] %s%s" % ("PASS" if r["ok"] else "FAIL", r["name"], (" — " + r["detail"]) if r["detail"] else ""))
        print("工具自检：%d/%d 通过" % (len(results) - len(failed), len(results)))
        if gate_count:
            print("[注意] 知识库内容另有 %d 处门禁违规。请运行 kb.py gates --strict 查看。" % gate_count)
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
