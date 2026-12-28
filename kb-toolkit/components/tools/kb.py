#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb.py — 知识库组件统一 CLI 入口（单命令分发到各工具）

用法：
  python _automation/tools/kb.py <命令> [参数...]

命令分组：
  初始化      guide、session、schedule、cycle
  候选处理    collect、capture、backlog、assign、decide
  项目记忆    inventory（盘点）、remember（预览/提交）、recall（召回）、review（查缺）、navigation（核对或修复目录页）、archives（切换前整理草稿与历史）
  配置/对账   config(set/show/validate/report)、doctor、init、reconcile、migrate
  检索/读取   find、evaluate、search、show、outline、list、facets、build、stats
  写入/事务   write (plan/apply/trash/receipts)
  备份/升级   backup (create/list/verify/restore)、upgrade
  治理/校验   gates、normalize、selftest
  定时任务    task (run/list)

示例：
  python _automation/tools/kb.py doctor --json
  python _automation/tools/kb.py search "本体查询" -k 3
  python _automation/tools/kb.py reconcile --apply
  python _automation/tools/kb.py selftest
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
AUTO = TOOLS.parent

USAGE = __doc__

# 顶层别名 → 目标脚本 + 固定子命令（None 表示把剩余参数原样交给目标脚本）
ALIASES = {
    "guide": ("kb_guide.py", None),
    "collect": ("kb_collect.py", None),
    "session": ("kb_session.py", None),
    "cycle": ("kb_cycle.py", None),
    "schedule": ("kb_schedule.py", None),
    **{name: ("kb_queue.py", name) for name in ("capture", "backlog", "assign", "decide")},
    **{name: ("kb_memory.py", name) for name in ("inventory", "remember", "recall", "review", "archives", "navigation")},
    "config": ("kb_config.py", None),
    "doctor": ("kb_config.py", "doctor"),
    "init": ("kb_config.py", "initialize"),
    "validate": ("kb_config.py", "validate"),
    "reconcile": ("kb_config.py", "reconcile"),
    "migrate": ("migrate_local.py", None),
    "report": ("kb_config.py", "report"),
    "build": ("kb_search.py", "build"),
    "evaluate": ("kb_eval.py", None),
    "find": ("kb_find.py", None),
    "search": ("kb_search.py", "search"),
    "show": ("kb_search.py", "show"),
    "outline": ("kb_search.py", "outline"),
    "list": ("kb_search.py", "list"),
    "facets": ("kb_search.py", "facets"),
    "stats": ("kb_search.py", "stats"),
    "write": ("kb_write.py", None),
    "backup": ("kb_backup.py", None),
    "upgrade": ("kb_upgrade.py", None),
    "gates": ("check_gates.py", None),
    "normalize": ("normalize_frontmatter.py", None),
    "selftest": ("kb_selftest.py", None),
    "task": (str(AUTO / "kb_task.py"), None),
}


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help", "help"):
        print(USAGE)
        return 0
    cmd, rest = args[0], args[1:]
    if cmd not in ALIASES:
        print("未知命令：%s\n" % cmd, file=sys.stderr)
        print(USAGE, file=sys.stderr)
        return 2
    script, fixed = ALIASES[cmd]
    target = Path(script)
    if not target.is_absolute():
        target = TOOLS / script
    if not target.is_file():
        print("[ERR] 工具缺失：%s" % target, file=sys.stderr)
        return 2
    argv = [sys.executable, "-X", "utf8", str(target)]
    if fixed:
        argv.append(fixed)
    argv += rest
    return subprocess.run(argv).returncode


if __name__ == "__main__":
    raise SystemExit(main())
