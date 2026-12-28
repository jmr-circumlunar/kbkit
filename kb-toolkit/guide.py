#!/usr/bin/env python3
"""知识库接入向导。默认只读，--ask 可逐步选择，--apply 保存已确认的配置。"""
from pathlib import Path
import sys
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "components/tools"))
from kb_guide import main
if __name__ == "__main__":
    raise SystemExit(main(ROOT))
