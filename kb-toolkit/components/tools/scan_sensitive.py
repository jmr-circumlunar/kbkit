#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交付前检查工具包目录或 ZIP。包含扫描器本身、配置、脚本、文档和第三方文本。

    python components/tools/scan_sensitive.py .
    python components/tools/scan_sensitive.py package.zip --denylist ../private.txt --json

私有词表保留在包外，每行一个字面词，UTF-8，可用 --denylist - 从标准输入读。
匹配忽略英文字母大小写。报告仅包含相对路径、行号和类别，命中的文件名也会遮蔽。
返回 0 代表启用的规则均未命中，1 代表命中或有文件需人工复核，2 代表输入错误。
工具无法推断团队名称、人名或专有名词，重新分发前请提供自己的词表并人工复核。
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import stat
import sys
import zipfile


PATTERNS = [
    (re.compile(r"(?<![\w.%+-])[\w.%+-]{1,128}@[\w.-]{1,253}\.[a-zA-Z]{2,63}\b"), "邮箱地址", "高"),
    (re.compile(r"(?<![\d.Vv])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])"), "IP 地址", "高"),
    (re.compile(r"(?i)\bbearer\s+[\w.+/=-]{12,}"), "Bearer 令牌", "高"),
    (re.compile(r"(?i)(?<![a-f0-9])[a-f0-9]{40,}(?![a-f0-9])"), "长十六进制串", "中"),
    (re.compile(r"""(?i)(?<!\w)(?:password|passwd|pwd|口令|密码)["']?\s*[:=]\s*["']?"""
                r"""(?P<value>[^\s"',;}\])]{4,})"""), "明文口令", "高"),
    (re.compile(r"""(?i)(?<!\w)(?:api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|"""
                r"""secret[_-]?key|token|secret)["']?\s*[:=]\s*["']?(?P<value>[\w.+/=-]{8,})"""),
     "凭据赋值", "高"),
    (re.compile(r"(?i)\b(?:sk-[a-z0-9_-]{16,}|gh[pousr]_[a-z0-9]{20,}|github_pat_[a-z0-9_]{20,})\b"),
     "访问密钥", "高"),
    (re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----"), "私钥", "高"),
    (re.compile(r"""(?<![A-Za-z0-9])[A-Za-z]:[\\/]+[^\s\\/:*?"<>|{}\[\]]+"""), "本机绝对路径", "中"),
    (re.compile(r"""(?<![\w:])/(?:Users|home)/[^/\s$"'<>\\{}]+"""), "个人主目录", "中"),
    (re.compile(r"""(?i)\b(?:https?|ssh|ftp)://[^\s/:@]+:[^\s/@"']+@"""), "带凭据的地址", "高"),
]


def is_link(path: Path) -> bool:
    meta = path.lstat()
    return stat.S_ISLNK(meta.st_mode) or bool(getattr(meta, "st_file_attributes", 0) & 0x400)


def iter_files(root: Path):
    """目录模式只排除开发元数据 .git 和解释器缓存。ZIP 模式检查所有实际条目。"""
    def fail(exc):
        raise exc

    for parent, dirs, files in os.walk(root, topdown=True, onerror=fail, followlinks=False):
        base = Path(parent)
        folders = []
        for name in sorted(dirs):
            child = base / name
            if is_link(child):
                yield child.relative_to(root).as_posix(), None
            elif name not in (".git", "__pycache__"):
                folders.append(name)
        dirs[:] = folders
        for name in sorted(files):
            path = base / name
            raw = None if is_link(path) or not path.is_file() else path.read_bytes()
            yield path.relative_to(root).as_posix(), raw


def archive_files(path: Path):
    with zipfile.ZipFile(path) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            if stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG):
                yield info.filename, None
            else:
                yield info.filename, z.read(info)


def decode_text(raw: bytes) -> str | None:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings = ("utf-16",)
    else:
        encodings = ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            text = raw.decode(encoding)
            return None if "\x00" in text else text
        except UnicodeDecodeError:
            continue
    return None


def match_categories(line, words, python_source=False):
    if words:
        folded = line.casefold()
        if any(word in folded for word in words):
            yield "私有禁词", "高"
    for regex, label, level in PATTERNS:
        for match in regex.finditer(line):
            if label == "本机绝对路径" and re.match(
                    r"""(?i)c:""" r"""\\windows\\system32\\wscript\.exe(?=['"\s]|$)""", line[match.start():]):
                continue
            if label == "IP 地址":
                try:
                    addr = ipaddress.ip_address(match.group())
                except ValueError:
                    continue
                if addr.is_loopback or addr.is_unspecified:
                    continue
            if "value" in match.groupdict():
                value = match.group("value")
                if value.startswith(("$", "{{", "<REDACTED", "os.environ", "os.getenv")):
                    continue
                if value in {"None", "true", "false", "null", "True", "False"}:
                    continue
                # 代码中的函数调用与属性读取。引号内仍按字面值检查。
                if python_source and line[match.start("value") - 1] not in "'\"" and (
                        line[match.end():].startswith("(") or re.fullmatch(r"\w+(?:\.\w+)+", value)):
                    continue
            yield label, level
            break


def scan(root: Path, private_terms=()) -> list[dict]:
    words = tuple({word.strip().casefold() for word in private_terms if word.strip()})
    hits = []
    entries = iter_files(root) if root.is_dir() else archive_files(root)
    count = 0
    for count, (name, raw) in enumerate(entries, 1):
        def record(label, level="高", line=0):
            hits.append({"file": name, "line": line, "label": label, "level": level})

        original = name
        if any(match_categories(name, words)):
            name = "<已隐藏路径 #%d>" % count
            record("文件名或目录名含敏感信息")
        if raw is None:
            record("链接或特殊文件，需另检")
            continue
        text = decode_text(raw)
        if text is None:
            record("非文本或编码未知，需另检")
            continue
        python_source = original.lower().endswith(".py")
        for number, line in enumerate(text.splitlines(), 1):
            for label, level in match_categories(line, words, python_source):
                record(label, level, number)
    if not count:
        raise ValueError("没有可检查的文件")
    return hits


def load_terms(sources, root):
    words = set()
    for source in sources:
        if source == "-":
            raw = sys.stdin.buffer.read().decode("utf-8-sig") if hasattr(sys.stdin, "buffer") else sys.stdin.read()
        else:
            file = Path(source).expanduser().resolve()
            if file == root or (root.is_dir() and file.is_relative_to(root)):
                raise ValueError("私有禁词表应存放在交付目录之外")
            raw = file.read_text(encoding="utf-8-sig")
        terms = [line.strip() for line in raw.splitlines() if line.strip()]
        if not terms:
            raise ValueError("词表为空")
        words.update(terms)
    return words


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="检查知识库工具包目录或 ZIP 中的敏感残留")
    ap.add_argument("root", nargs="?", help="扫描目录或 ZIP，默认使用工具包根目录")
    ap.add_argument("--denylist", "--private-terms", action="append", default=[],
                    help="交付目录外的 UTF-8 私有词表，每行一个词，可重复指定；- 表示标准输入")
    ap.add_argument("--json", action="store_true", help="只输出 JSON 数组")
    ap.add_argument("--level", default="中", choices=["高", "中", "低"], help="最低报告级别")
    args = ap.parse_args()
    order = {"高": 0, "中": 1, "低": 2}
    try:
        root = Path(args.root).expanduser().resolve() if args.root else Path(__file__).resolve().parents[2]
        if not root.is_dir() and not (root.is_file() and zipfile.is_zipfile(root)):
            raise ValueError("需要目录或 ZIP 文件")
        words = load_terms(args.denylist, root)
        hits = [h for h in scan(root, words) if order[h["level"]] <= order[args.level]]
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile, EOFError) as exc:
        # 底层异常可能带出真实文件名、路径或词表片段。
        print("[ERR] 检查未完成。请核对目录或 ZIP、文件权限、包外 UTF-8 词表及其内容（%s）"
              % type(exc).__name__, file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(hits, ensure_ascii=False, indent=2))
    else:
        print("命中 %d 处，阈值为%s。%s" % (len(hits), args.level,
              "已启用私有词表。" if words else "未提供私有词表，请另查团队专有信息。"))
        for h in hits:
            print("  [%s] %s:%s  %s" % (h["level"], h["file"], h["line"], h["label"]))
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
