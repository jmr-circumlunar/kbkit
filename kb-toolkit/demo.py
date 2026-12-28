#!/usr/bin/env python3
"""试用知识库，不需要选择工作区，不碰你的项目。"""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile

KIT = Path(__file__).resolve().parent


def demo():
    with tempfile.TemporaryDirectory(prefix="kb-demo-") as temp:
        project = Path(temp) / "春季展览 项目"
        project.mkdir()
        env = dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
        env.pop("KB_CONFIG", None)

        def run(script, *argv, data=None):
            r = subprocess.run([sys.executable, "-B", str(script), *argv], cwd=project, env=env,
                               encoding="utf-8", capture_output=True, timeout=120,
                               input=json.dumps(data, ensure_ascii=False) if data is not None else None)
            if r.returncode:
                raise ValueError(r.stderr or r.stdout)
            return r.stdout

        def kb(*argv, data=None):
            return json.loads(run(project / ".kb/kb.py", *argv, data=data))

        def commit(item, *extra):
            args = ["remember", "--file", "-", *extra]
            preview = kb(*args, data=item)
            result = kb(*args, "--apply", preview["planHash"], data=item)
            if result["result"] != "saved":
                raise ValueError("写后校验未完成")
            return result

        print("1/5  创建临时项目，使用虚构资料，关闭定时任务。", flush=True)
        (project / "场地确认.md").write_text("首选松林厅，距地铁近。\n改用晴川厅，松林厅临时检修。\n", encoding="utf-8")
        run(KIT / "guide.py", "--workspace", str(project), "--mode", "wiki", "--session", "instructions", "--apply")
        item = dict(type="决策", title="展览场地", summary="首选松林厅", source="file:场地确认.md#L1",
                    reason="距地铁近", next="核对合同", owner="会务组")
        candidate = kb("capture", "--type", "决策", "--summary", item["summary"],
                       "--source", item["source"], "--apply")
        queue = kb("backlog")
        if not queue["complete"] or queue["pending"][0]["id"] != candidate["id"] or kb("recall")["results"]:
            raise ValueError("未确认的线索不能混入生效记忆")
        print("2/5  候选已收集。核对原文前，查询正式记忆仍为空。", flush=True)
        if not (project / "场地确认.md").read_text(encoding="utf-8").startswith("首选松林厅，距地铁近。"):
            raise ValueError("待核对的材料已变化")
        commit(item)
        print("3/5  另起进程询问展览场地和选择理由。", flush=True)
        result = kb("recall", "展览场地")["results"][0]
        if result["summary"] != item["summary"] or result["reason"] != item["reason"]:
            raise ValueError("首次召回不一致")
        print("     %s，%s。依据 %s" % (result["summary"], result["reason"], result["source"]))
        kb("decide", "--id", candidate["id"], "--result", "adopted", "--note", result["path"],
           "--reason", "已对照场地确认材料和正式笔记", "--apply")
        if kb("backlog")["pending"]:
            raise ValueError("已确认的候选仍在待办中")
        latest = dict(item, summary="改用晴川厅", reason="原场地检修", next="会务组更新邀请函", source="file:场地确认.md#L2")
        commit(latest, "--revise")
        print("4/5  场地临时检修。修订同一条记忆，再检查现行决定。", flush=True)
        found = kb("recall", "展览场地")["results"]
        if len(found) != 1 or found[0]["summary"] != latest["summary"] or kb("search", "松林厅", "--json"):
            raise ValueError("新旧答案没有正确分离")
        if not kb("search", "晴川厅", "--json") or kb("recall", "--history")["results"][0]["summary"] != item["summary"]:
            raise ValueError("当前检索或历史查验失败")
        print("     %s，%s。下一步由%s。依据 %s" % (found[0]["summary"], found[0]["reason"],
                                                        found[0]["next"], found[0]["source"]))
        if kb("gates", "--json")["fail_total"] or kb("recall", "--project", "另一展览")["results"]:
            raise ValueError("项目隔离或目录验收失败")
        print("5/5  已核实候选处理完毕、历史可查、其他项目查不到本记录。")
    print("演示完成，临时项目已清理。实际接入时把《00-从这里开始》里的请求发给 Agent。")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        demo()
    except (OSError, ValueError, KeyError, IndexError, subprocess.TimeoutExpired) as exc:
        print(f"演示未通过：{exc}", file=sys.stderr)
        sys.exit(2)
