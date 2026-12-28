"""轻量工作区入口。将所有子命令固定到当前项目的配置。"""
from pathlib import Path
import os
import json
import runpy
import sys

ws = Path(__file__).resolve().parent
config = ws / ".codebuddy/kb-config.json"
tools = ws / "_automation/tools"
try:
    profile = json.loads((ws / "toolkit.json").read_text(encoding="utf-8"))
    cfg = json.loads(config.read_text(encoding="utf-8-sig"))
    if (ws.parent != Path(profile["root"]).resolve() or Path(cfg["vault"]["path"]).resolve() != Path(profile["vault"])
            or cfg["vault"]["dirs"]["projects"] != profile["projects"]
            or cfg["memory"]["project"] != profile["project"] or Path(cfg["memory"]["root"]).resolve() != ws.parent
            or cfg["retrieval"]["mode"] != profile["mode"] or cfg["initialized"] is not True
            or (profile["mode"] == "index" and Path(cfg["retrieval"]["index"]["db"]).resolve() != ws / "_automation/state/kb-index/index.db")):
        raise ValueError("绑定信息不一致，或项目已移动")
except (KeyError, ValueError, OSError, TypeError) as exc:
    sys.exit(f"知识库未就绪，请核对 .kb/toolkit.json 和项目位置。{exc}")
args = sys.argv[1:]
if args and (args[0] in {"init", "task", "upgrade"}
             or args[0] == "config" and args[1:2] not in (["path"], ["show"], ["summary"], ["validate"], ["report"], ["--help"])
             or any(a.split("=")[0] in {"--vault", "--workspace", "--config", "--index"} for a in args[1:])):
    sys.exit("轻量入口绑定当前知识库。变更绑定或安装进阶功能请按工具包 docs/升级与兼容.md 操作。")
os.environ["KB_CONFIG"] = str(config)
os.environ["PYTHONUTF8"] = "1"
sys.path.insert(0, str(tools))
runpy.run_path(str(tools / "kb.py"), run_name="__main__")
