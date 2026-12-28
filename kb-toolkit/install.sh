#!/usr/bin/env bash
# install.sh — macOS / Linux 安装入口（薄封装，逻辑在 install.py）
#
#   bash install.sh --workspace ~/work/ws --vault ~/work/ws/知识库 --vault-name 我的知识库
#
# 为什么用 Python 而不是纯 shell：
#   模板里有大量中文占位符与 JSON，sed/awk 在不同 BSD/GNU 版本行为不一致；
#   Python 同时能把 JSON 转义、BOM、递归复制一次做对。

set -euo pipefail

DIR="$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"

if command -v python3 >/dev/null 2>&1; then
  PY=python3
else
  echo "需要 Python 3.9+：未找到 python3" >&2
  echo "macOS 可用：brew install python3（或从 python.org 安装）" >&2
  exit 1
fi

exec "$PY" -X utf8 "$DIR/install.py" "$@"
