#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb_upgrade.py — 组件配置/状态升级器（版本迁移）

作用：`kb-config.json` 的 `component.version` 落后于当前组件版本时，按顺序执行迁移步骤，
      备份旧配置、写入迁移回执。重复执行幂等。

用法：
  python kb_upgrade.py [--config <path>] [--apply] [--json]

迁移步（新增版本时在 MIGRATIONS 追一条；每步必须是幂等的）：
  1.0.0 -> 1.1.0  确保 retrieval.index 字段结构完整；补 reconcile 基线（若已初始化且缺失）
  1.1.0 -> 1.2.0  确保 diary.extraRoots / diary.extraJsonlRoots 为数组（缺省不写）
  1.2.0 -> 1.3.0  确保 component.version 记录、补 write/backup 状态目录
  1.3.0 -> 1.4.0  保持原位置，项目记忆按需启用
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import shutil
import sys
from pathlib import Path

from kb_config import TOOLKIT_VERSION, config_path, load, load_reconcile_state, mark_reconciled, save, workspace_root


def _v_tuple(v: str):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except Exception:
        return (0,)


def m_110(cfg: dict) -> list[str]:
    notes = []
    r = cfg.setdefault("retrieval", {})
    idx = r.get("index")
    if not isinstance(idx, dict):
        r["index"] = {}
        notes.append("补充 retrieval.index 对象")
    elif "db" not in idx:
        notes.append("提示：retrieval.index.db 未设置（mode=index 时必需）")
    if cfg.get("initialized") is True and not load_reconcile_state():
        mark_reconciled(cfg, note="upgrade 1.0.0->1.1.0")
        notes.append("建立配置对账基线")
    return notes


def m_120(cfg: dict) -> list[str]:
    notes = []
    d = cfg.get("diary")
    if isinstance(d, dict):
        for k in ("extraRoots", "extraJsonlRoots"):
            if k in d and not isinstance(d.get(k), list):
                d[k] = []
                notes.append("diary.%s 规范为数组" % k)
    return notes


def m_130(cfg: dict) -> list[str]:
    notes = []
    ws = workspace_root()
    for sub in ("_automation/state/kb-write", "_automation/state/kb-trash", "_automation/backups"):
        p = ws / sub
        p.mkdir(parents=True, exist_ok=True)
    notes.append("确保写入/回收站/备份目录存在")
    return notes


def _m_160(cfg: dict) -> list[str]:
    notes = ["保留原任务和设置；v1.6 只维护本地检索（index / wiki），旧 Codex 任务记录另查原日志。"]
    retrieval = cfg.get("retrieval") or {}
    if retrieval.get("mode") == "mcp" or "mcp" in retrieval:
        notes.append("检测到旧 MCP 通道，请运行 migrate_local.py 预览并迁移到本地 index 或 wiki。")
    return notes


MIGRATIONS = [
    ("1.0.0", "1.1.0", m_110),
    ("1.1.0", "1.2.0", m_120),
    ("1.2.0", "1.3.0", m_130),
    ("1.3.0", "1.4.0", lambda cfg: ["保留原目录与通道。首次 index 查询重建派生索引，项目记忆按需启用。"]),
    ("1.4.0", "1.5.0", lambda cfg: ["保留原有通道、记忆、钩子与任务。可用 guide 检查并按需配置。"]),
    ("1.5.0", "1.6.0", _m_160),
]


def pending_steps(current: str):
    steps = []
    for frm, to, fn in MIGRATIONS:
        if _v_tuple(current) < _v_tuple(to):
            steps.append((frm, to, fn))
    return steps


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="组件配置升级器")
    ap.add_argument("--config", help="kb-config.json 路径")
    ap.add_argument("--apply", action="store_true", help="执行迁移（默认只检查）")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    path = Path(args.config).expanduser().resolve() if args.config else config_path()
    if not path.is_file():
        print("[ERR] 配置文件不存在：%s" % path, file=sys.stderr)
        return 2
    cfg = load(path)
    current = str(((cfg.get("component") or {}).get("version")) or "0.0.0")
    steps = pending_steps(current)
    result = {"config": str(path), "current": current, "target": TOOLKIT_VERSION,
              "pending": ["%s->%s" % (a, b) for a, b, _ in steps]}
    if not steps or _v_tuple(current) >= _v_tuple(TOOLKIT_VERSION):
        result["status"] = "up-to-date"
        print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else
              "[OK] 配置版本已是最新（%s）" % current)
        return 0
    if not args.apply:
        result["status"] = "pending"
        print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else
              "[PENDING] %s → %s；待执行迁移：%s（加 --apply 执行）" % (current, TOOLKIT_VERSION, "、".join(result["pending"])))
        return 1
    backup = path.with_suffix(path.suffix + ".bak-" + _dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    shutil.copy2(path, backup)
    notes = []
    for frm, to, fn in steps:
        emitted = fn(cfg) or []
        notes.extend("[%s->%s] %s" % (frm, to, n) for n in emitted)
    cfg.setdefault("component", {})["version"] = TOOLKIT_VERSION
    cfg["component"]["upgradedAt"] = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
    save(path, cfg)
    receipt = {"upgradedAt": cfg["component"]["upgradedAt"], "from": current, "to": TOOLKIT_VERSION,
               "steps": result["pending"], "backup": str(backup), "notes": notes}
    state = workspace_root() / "_automation" / "state" / "upgrade-receipt.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    result.update({"status": "upgraded", "backup": str(backup), "notes": notes})
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else
          "[OK] 已升级 %s → %s（备份 %s，迁移 %d 步）" % (current, TOOLKIT_VERSION, backup.name, len(steps)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
