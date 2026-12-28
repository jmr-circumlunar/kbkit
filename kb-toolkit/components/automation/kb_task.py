#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb_task.py — 夜间/定时任务的 CLI 无头执行器（跨平台 Python；nightly-common.ps1 的等价实现）

用法：
  python _automation/kb_task.py run --task kb-sync [--date YYYY-MM-DD] [--force]
        [--model <模型>] [--cli <CLI 路径>] [--prompt-file <md>] [--timeout 秒]
        [--git-commit] [--lock-timeout 秒] [--workspace <ws>] [--dry-run]
  python _automation/kb_task.py list

退出码契约（与旧 PS 执行器一致）：
  0 成功 / 正常跳过（OFFDAY / DUP-SKIP） · 2 环境缺失（无 CLI/无 prompt）· 3 等锁超时
  4 执行异常（CLI 非 0）· 5 模型/CLI 配置错 · 6 额度耗尽/限流 · 7 被强杀/超时/无输出
非零退出会写回执：_automation/state/last-run-status.json（+ last-run-<task>.json）与日志。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

TASKS = {
    "kb-sync": "prompt-kb-sync.md",
    "daily-diary": "prompt-daily.md",
    "daily": "prompt-daily.md",
    "kb-audit-iter": "prompt-kb-audit-iter.md",
    "kb-audit-full": "prompt-kb-audit-full.md",
    "workhour": "prompt-workhour.md",
}

CONFIG_ERR = re.compile(
    r"has no endpoint url configured|Missing API key|invalid api key|Unknown model|not logged in|is not configured",
    re.I)
QUOTA_STRICT = re.compile(
    r"(429\s*Too\s*Many\s*Requests|HTTP/\d(\.\d)?\s+429|status[\s_]*(code)?[\s:=]*429|error[\s_]*(code)?[\s:=]*429|"
    r"code[\s:=]*429|^\s*429\s*$|too\s+many\s+requests|quota exceeded|insufficient\s+\w*\s*balance|用量上限|"
    r"(Token\s*Plan.{0,40}(limit|quota|exhaust|exceed|额度|上限|超限))|"
    r"((limit|quota|exhaust|exceed|额度|上限|超限).{0,40}Token\s*Plan))", re.I | re.M)
QUOTA_ERR_LINE = re.compile(r"\b(error|fatal|failed|failure|exception|denied|refused|unauthorized)\b", re.I)
QUOTA_429 = re.compile(r"(?<![\d-])429(?![\d-])")


def is_quota_error(text: str) -> bool:
    if not text:
        return False
    for line in text.splitlines():
        if QUOTA_STRICT.search(line):
            return True
    for line in text.splitlines():
        if QUOTA_ERR_LINE.search(line) and QUOTA_429.search(line):
            return True
    return False


def pid_alive(pid: int) -> bool:
    try:
        if os.name == "nt":
            import ctypes
            h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if not h:
                return False
            ctypes.windll.kernel32.CloseHandle(h)
            return True
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def acquire_lock(lock: Path, timeout: int) -> bool:
    start = time.time()
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, json.dumps({"pid": os.getpid(), "at": time.time()}).encode("utf-8"))
            os.close(fd)
            return True
        except FileExistsError:
            # 陈旧锁清理：持有进程已死，或锁文件超过 6 小时
            try:
                data = json.loads(lock.read_text(encoding="utf-8"))
                pid = int(data.get("pid") or 0)
                if not pid or not pid_alive(pid):
                    lock.unlink(missing_ok=True)
                    continue
            except Exception:
                try:
                    if time.time() - lock.stat().st_mtime > 6 * 3600:
                        lock.unlink(missing_ok=True)
                        continue
                except OSError:
                    pass
            if timeout <= 0 or time.time() - start >= timeout:
                return False
            time.sleep(1)


def release_lock(lock: Path) -> None:
    try:
        lock.unlink(missing_ok=True)
    except OSError:
        pass


def log_line(log_path: Path, msg: str) -> None:
    line = "[%s] %s" % (_dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    with log_path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(line + "\n")
    print(line)


def render_prompt(text: str, ws: Path, vault: str, date: str) -> str:
    pairs = {"{{WORKSPACE}}": str(ws), "{{VAULT}}": vault or "", "{{VAULT_NAME}}": Path(vault).name if vault else "",
             "{DATE}": date}
    for k, v in pairs.items():
        text = text.replace(k, v)
    return text


def resolve_prompt(auto: Path, task: str, explicit: str | None) -> Path | None:
    if explicit:
        p = Path(explicit)
        return p if p.is_file() else None
    name = TASKS.get(task)
    if not name:
        return None
    for cand in (auto / "prompts" / name, auto / name):
        if cand.is_file():
            return cand
    return None


def resolve_cli(explicit: str | None) -> str | None:
    for cand in (explicit, os.environ.get("KB_CLI"), os.environ.get("CODEBUDDY_CLI")):
        if cand:
            if Path(cand).is_file():
                return str(Path(cand).resolve())
            w = shutil.which(cand)
            if w:
                return w
            return None
    for name in ("codebuddy.cmd", "codebuddy", "codebuddy.exe"):
        w = shutil.which(name)
        if w:
            return w
    return None


def model_precheck(model: str | None) -> tuple[bool, str]:
    if not model or not model.startswith("custom-local:"):
        return True, "非 custom-local 模型，跳过预检"
    models = Path.home() / ".codebuddy" / "models.json"
    if not models.is_file():
        return True, "未找到 models.json，跳过预检"
    try:
        text = models.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True, "models.json 不可读，跳过预检"
    if model in text:
        return True, "模型在 models.json 中"
    return False, "模型 %s 未在 %s 中配置" % (model, models)


def write_status(auto: Path, status: dict) -> None:
    d = auto / "state"
    d.mkdir(parents=True, exist_ok=True)
    for name in ("last-run-status.json", "last-run-%s.json" % status.get("task")):
        (d / name).write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def git_commit(vault: str, task: str, date: str, log_path: Path) -> None:
    if not vault or not (Path(vault) / ".git").exists():
        return
    try:
        subprocess.run(["git", "-C", vault, "add", "-A"], capture_output=True, timeout=120)
        r = subprocess.run(["git", "-C", vault, "commit", "-m", "auto(%s): %s 自动任务产出" % (task, date)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
        log_line(log_path, "git commit rc=%s %s" % (r.returncode, (r.stdout or r.stderr).strip()[:160]))
    except Exception as exc:  # noqa: BLE001
        log_line(log_path, "git commit 失败（忽略）：%s" % exc)


def cmd_list(auto: Path) -> int:
    for task, name in sorted(TASKS.items()):
        found = resolve_prompt(auto, task, None)
        print("%-14s prompt=%s  %s" % (task, name, ("OK: " + str(found)) if found else "缺失"))
    return 0


def cmd_run(args, ws: Path) -> int:
    auto = ws / "_automation"
    date = args.date or _dt.date.today().strftime("%Y-%m-%d")
    task = args.task
    log_path = auto / "logs" / ("%s-%s.log" % (task, date))
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_line(log_path, "===== START task=%s date=%s =====" % (task, date))

    # DUP-SKIP
    prev_file = auto / "state" / ("last-run-%s.json" % task)
    if prev_file.is_file() and not args.force:
        try:
            prev = json.loads(prev_file.read_text(encoding="utf-8"))
            if prev.get("date") == date and prev.get("exit") == 0 and prev.get("status") == "success":
                log_line(log_path, "DUP-SKIP %s %s 已成功（--force 可重跑）" % (task, date))
                log_line(log_path, "===== END exit=0 (dup-skip) =====")
                print("DUP-SKIP")
                return 0
        except Exception:
            pass

    # 工作日预判
    cw = auto / "check_workday.py"
    if cw.is_file() and task not in ("kb-audit-iter", "kb-audit-full"):
        try:
            r = subprocess.run([sys.executable, str(cw), "--date", date], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=30)
            out = (r.stdout or r.stderr).strip()
            log_line(log_path, "workday: rc=%s %s" % (r.returncode, out[:160]))
            if r.returncode == 1:
                log_line(log_path, "OFFDAY 非工作日跳过")
                log_line(log_path, "===== END exit=0 (offday-skip) =====")
                print("OFFDAY")
                return 0
        except Exception as exc:  # noqa: BLE001
            log_line(log_path, "workday check 失败（继续）：%s" % exc)

    prompt_path = resolve_prompt(auto, task, args.prompt_file)
    if not prompt_path:
        log_line(log_path, "FATAL 找不到 prompt（task=%s）" % task)
        log_line(log_path, "===== END exit=2 (no prompt) =====")
        return 2
    cli = resolve_cli(args.cli)
    if not cli:
        log_line(log_path, "FATAL 未找到 CLI（--cli / KB_CLI / PATH 的 codebuddy）")
        log_line(log_path, "===== END exit=2 (no cli) =====")
        return 2

    cfg = {}
    try:
        sys.path.insert(0, str(auto / "tools"))
        import kb_config  # type: ignore
        cfg = kb_config.load(kb_config.config_path())
    except Exception:
        pass
    vault = str((cfg.get("vault") or {}).get("path") or "")
    prompt_text = render_prompt(prompt_path.read_text(encoding="utf-8-sig"), ws, vault, date)

    if args.dry_run:
        print(json.dumps({"task": task, "date": date, "cli": cli, "prompt": str(prompt_path),
                          "promptChars": len(prompt_text), "model": args.model}, ensure_ascii=False, indent=2))
        return 0

    ok, msg = model_precheck(args.model)
    log_line(log_path, "model precheck: %s" % msg)
    if not ok:
        log_line(log_path, "===== END exit=5 (model-not-configured) =====")
        return 5

    lock = auto / "state" / "nightly.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    if not acquire_lock(lock, args.lock_timeout):
        log_line(log_path, "FATAL 等锁超时（%ss）" % args.lock_timeout)
        log_line(log_path, "===== END exit=3 (lock-timeout) =====")
        return 3

    started = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
    t0 = time.time()
    argv = [sys.executable, cli] if cli.lower().endswith(".py") else [cli]
    argv += ["-p"]
    if args.model:
        argv += ["--model", args.model]
    if os.environ.get("KB_LEGACY_UNATTENDED") == "1":
        argv += ["--permission-mode", "bypassPermissions", "-y"]
    argv += ["--output-format", "text"]
    log_line(log_path, "exec: %s (cwd=%s)" % (" ".join(argv), ws))

    exit_code = 0
    try:
        proc = subprocess.run(argv, input=prompt_text, cwd=str(ws), capture_output=True, timeout=args.timeout,
                              text=True, encoding="utf-8", errors="replace")
        tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        with log_path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(tail + "\n")
        if CONFIG_ERR.search(tail):
            exit_code = 5
            log_line(log_path, "输出含配置类错误，判失败 (exit=5)")
        elif is_quota_error(tail):
            exit_code = 6
            log_line(log_path, "输出含额度/限流错误，判失败 (exit=6)")
        elif proc.returncode != 0:
            exit_code = 4
            log_line(log_path, "CLI 非零退出 %s → exit=4" % proc.returncode)
        elif not tail:
            exit_code = 7
            log_line(log_path, "CLI 无输出 → exit=7")
    except subprocess.TimeoutExpired:
        exit_code = 7
        log_line(log_path, "CLI 超时（%ss）→ exit=7" % args.timeout)
    except FileNotFoundError:
        exit_code = 2
        log_line(log_path, "无法启动 CLI → exit=2")
    except Exception as exc:  # noqa: BLE001
        exit_code = 4
        log_line(log_path, "执行异常：%s" % exc)
    finally:
        release_lock(lock)

    status = "success" if exit_code == 0 else "fail"
    log_line(log_path, "===== END exit=%d (%s) =====" % (exit_code, status))
    if exit_code == 0 and args.git_commit:
        git_commit(vault, task, date, log_path)
    write_status(auto, {"task": task, "date": date, "status": status, "exit": exit_code,
                        "startedAt": started, "finishedAt": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                        "elapsedSec": round(time.time() - t0, 1), "log": str(log_path)})
    return exit_code


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="知识库 CLI 定时任务执行器（跨平台）")
    ap.add_argument("--workspace", help="工作区根目录（默认由脚本位置推断：_automation 的上一级）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="执行一个任务")
    r.add_argument("--task", required=True, choices=sorted(set(TASKS)))
    r.add_argument("--date")
    r.add_argument("--force", action="store_true")
    r.add_argument("--model")
    r.add_argument("--cli")
    r.add_argument("--prompt-file")
    r.add_argument("--timeout", type=int, default=1800)
    r.add_argument("--lock-timeout", type=int, default=600)
    r.add_argument("--git-commit", action="store_true")
    r.add_argument("--dry-run", action="store_true")
    sub.add_parser("list", help="列出任务与 prompt")
    args = ap.parse_args()
    ws = Path(args.workspace).expanduser().resolve() if args.workspace else Path(__file__).resolve().parents[1]
    if args.cmd == "list":
        return cmd_list(ws / "_automation")
    return cmd_run(args, ws)


if __name__ == "__main__":
    raise SystemExit(main())
