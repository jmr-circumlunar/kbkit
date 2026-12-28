#!/usr/bin/env python3
# -*- coding: utf-8 -*-
r"""工作日判断（无外部依赖版）。

用途
----
夜间定时任务在**脚本层**先判断「今天是不是工作日」，非工作日直接跳过，
不消耗模型调用、不产出噪音日志。

数据源（按优先级）
------------------
1) 日历文件 ``_automation/calendar.json``（可选，团队自行维护）::

       {
         "2026-01-01": "off",
         "2026-01-02": "work",
         "2026-01-03": "work"
       }

   值可用 ``work`` / ``off``，也可用中文 ``是`` / ``否``（等价）。
   缺失的日期会回落到规则 2。

2) 兜底规则：周一~周五视为工作日，周六周日视为休息日
   （**宁可多跑一次**，也不要在工作日误跳过）。

3) 若存在 ``_automation/holidays.txt``（每行一个日期），其中日期一律视为休息日。

用法
----
    python check_workday.py                     # 判断今天
    python check_workday.py --date 2026-01-01   # 判断指定日期
    python check_workday.py --calendar <path>   # 指定日历文件

输出（刻意使用 ASCII，避免 Windows 控制台 GBK 乱码）::

    WORKDAY  <date> (<weekday>) source=calendar → 工作日，退出码 0
    OFFDAY   <date> (<weekday>) source=calendar → 休息日，退出码 1
    UNKNOWN  <date> (<weekday>) reason=...      → 无法确认，退出码 2
              附 fallback=WORKDAY/OFFDAY（按周一~周五猜测）

调用方约定：退出码 0/2 继续执行任务；退出码 1 直接跳过本次任务。

说明：原实现直连公司 HR 库读取法定节假日表，**含明文账号口令**，
脱敏打包时改为「本地日历文件 + 周末兜底」，不携带任何凭据。
如需接内部日历系统，在本文件中新增一个 ``from_xxx()`` 即可，接口不变。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CALENDAR = BASE_DIR / "calendar.json"
DEFAULT_HOLIDAYS = BASE_DIR / "holidays.txt"

TRUE_TOKENS = {"work", "是", "true", "1", "y", "yes"}
FALSE_TOKENS = {"off", "否", "false", "0", "n", "no"}


def _load_calendar(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _load_holidays(path: Path) -> set:
    if not path.exists():
        return set()
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except OSError:
        return set()
    return {line.strip() for line in raw.splitlines() if line.strip() and not line.startswith("#")}


def from_calendar(date_str: str, calendar: dict, holidays: set):
    """返回 (True/False/None, 失败原因, 来源标记)。"""
    if date_str in holidays:
        return False, "listed in holidays.txt", "holidays"
    raw = calendar.get(date_str)
    if raw is None:
        return None, "no record in calendar", "weekday-guess"
    token = str(raw).strip().lower()
    if token in TRUE_TOKENS:
        return True, "", "calendar"
    if token in FALSE_TOKENS:
        return False, "", "calendar"
    return None, f"unrecognized calendar value: {raw!r}", "weekday-guess"


def main() -> int:
    ap = argparse.ArgumentParser(description="判断指定日期是否为工作日")
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--calendar", default=str(DEFAULT_CALENDAR))
    ap.add_argument("--holidays", default=str(DEFAULT_HOLIDAYS))
    a = ap.parse_args()

    try:
        dt = datetime.strptime(a.date, "%Y-%m-%d")
    except ValueError:
        print(f"BAD_DATE {a.date}")
        return 2

    wd = dt.strftime("%a")
    calendar = _load_calendar(Path(a.calendar))
    holidays = _load_holidays(Path(a.holidays))

    res, err, source = from_calendar(a.date, calendar, holidays)

    if res is True:
        print(f"WORKDAY {a.date} ({wd}) source={source}")
        return 0
    if res is False:
        print(f"OFFDAY {a.date} ({wd}) source={source}")
        return 1

    # 兜底：按周一~周五猜测，宁可多跑一次
    fb = dt.weekday() < 5
    print(
        f"UNKNOWN {a.date} ({wd}) reason={err} "
        f"fallback={'WORKDAY' if fb else 'OFFDAY'} (weekday-only guess)"
    )
    return 2


if __name__ == "__main__":
    sys.exit(main())
