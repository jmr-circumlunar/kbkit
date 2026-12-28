#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb_backup.py — 知识库快照备份 / 校验 / 恢复（不依赖外部工具）

命令：
  python kb_backup.py create [--note TEXT] [--out DIR]     # 生成 vault 快照 zip（含 manifest.sha256）
  python kb_backup.py list                                  # 列出备份
  python kb_backup.py verify <zip>                          # 校验 manifest 与逐文件 sha256
  python kb_backup.py restore <zip> --to <dir> [--force]    # 还原到新目录 / 空目录

约定：
  - 默认备份目录：<workspace>/_automation/backups/
  - 快照排除各级 .git / .obsidian。输出目录请放在库外，遇到链接或不可移植的路径则停止。
  - restore 先在临时目录校验完整快照，再还原。--force 仅覆盖同名文件，不删除其他笔记。
  - 校验能发现损坏，不能证明来源可信。请仅恢复自己保管的快照。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import sys
import tempfile
import unicodedata
import zipfile
from pathlib import Path

try:
    from kb_config import config_path, load, workspace_root
except Exception:  # pragma: no cover
    def workspace_root() -> Path:
        return Path(__file__).resolve().parents[2]

    def config_path() -> Path:
        return workspace_root() / ".codebuddy" / "kb-config.json"

    def load(path: Path) -> dict:
        return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else {}


def sha_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def resolve_vault(args) -> Path:
    if args.vault:
        return Path(args.vault).expanduser().resolve()
    cfg = load(Path(args.config).expanduser() if args.config else config_path())
    v = (cfg.get("vault") or {}).get("path") or ""
    if not isinstance(v, str) or not v.strip() or not Path(v).expanduser().is_absolute():
        raise ValueError("请通过 --vault 指定目录，或先配置 vault.path 绝对路径")
    return Path(v).expanduser().resolve()


MANIFEST = "_manifest.json"
EXCLUDED = {".git", ".obsidian", ".kb-write.lock"}


def check_name(rel: str, names: set) -> None:
    """拒绝有歧义的 ZIP 名称，避免在 Windows/macOS 上还原到同一路径。"""
    if not isinstance(rel, str) or not rel:
        raise ValueError("备份路径为空")
    key = unicodedata.normalize("NFC", rel).casefold()
    if key == MANIFEST or key in names:
        raise ValueError("文件名重复或与备份清单冲突：%s" % rel)
    for part in key.split("/"):
        if (not part or part.endswith((".", " ")) or part in EXCLUDED
                or re.search(r'[\\<>:"|?*\x00-\x1f]', part)
                or re.fullmatch(r"con|prn|aux|nul|com[1-9]|lpt[1-9]", part.split(".")[0])):
            raise ValueError("无法跨平台恢复此路径：%s" % rel)
    names.add(key)


def reject_link(path: Path) -> None:
    try:
        st = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("发现符号链接或联接点，请先核对：%s" % path)


def collect_files(vault: Path):
    def on_error(exc):
        raise exc

    names = set()
    for root, dirs, files in os.walk(vault, onerror=on_error, followlinks=False):
        parent = Path(root)
        dirs[:] = sorted(name for name in dirs if name.casefold() not in EXCLUDED)
        for name in dirs:
            reject_link(parent / name)
        for name in sorted(files):
            if name.casefold() in EXCLUDED:
                continue
            p = parent / name
            reject_link(p)
            if not p.is_file():
                raise ValueError("非普通文件：%s" % p)
            rel = p.relative_to(vault).as_posix()
            check_name(rel, names)
            yield rel, p


def stream_digest(src, dst=None):
    digest = hashlib.sha256()
    size = 0
    while True:
        block = src.read(1024 * 1024)
        if not block:
            break
        if dst is not None:
            dst.write(block)
        digest.update(block)
        size += len(block)
    return {"sha256": digest.hexdigest(), "size": size}


def cmd_create(args, vault: Path) -> int:
    vault = vault.resolve()
    if not vault.is_dir():
        raise ValueError("vault 不存在：%s" % vault)
    out_dir = (Path(args.out).expanduser() if args.out else workspace_root() / "_automation" / "backups").resolve()
    if out_dir.is_relative_to(vault):
        raise ValueError("请使用 --out 指定知识库之外的备份目录，避免快照包含自身")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    zip_path = out_dir / ("vault-%s-%s.zip" % (stamp, secrets.token_hex(3)))
    files = {}
    total = 0
    with tempfile.NamedTemporaryFile(prefix=".kb-backup-", dir=out_dir, delete=False) as temp:
        temp_path = Path(temp.name)
    try:
        with zipfile.ZipFile(temp_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for rel, p in collect_files(vault):
                with p.open("rb") as src, z.open(rel, "w", force_zip64=True) as dst:
                    files[rel] = stream_digest(src, dst)
                total += files[rel]["size"]
            manifest = {"format": "kb-backup-1", "createdAt": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                        "vault": str(vault), "note": args.note or "", "fileCount": len(files),
                        "totalBytes": total, "files": files}
            z.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        os.replace(temp_path, zip_path)
    finally:
        temp_path.unlink(missing_ok=True)
    if args.json:
        print(json.dumps({"zip": str(zip_path), "fileCount": len(files), "bytes": zip_path.stat().st_size},
                         ensure_ascii=False))
    else:
        print("已创建备份：%s（%d 个文件 / %.1f KB）" % (zip_path, len(files), zip_path.stat().st_size / 1024))
    return 0


def read_manifest(zf: zipfile.ZipFile):
    def unique_object(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise ValueError("清单中含重复键：%s" % k)
            result[k] = v
        return result

    try:
        raw = zf.read(MANIFEST)
        m = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    except Exception as exc:
        raise ValueError("缺少或无法解析 _manifest.json：%s" % exc) from exc
    if not isinstance(m, dict) or m.get("format") != "kb-backup-1" or not isinstance(m.get("files"), dict):
        raise ValueError("无法识别备份格式或文件清单")
    if m.get("fileCount") != len(m["files"]):
        raise ValueError("清单文件数不符")
    return m


def verify_archive(z: zipfile.ZipFile, stage: Path | None = None):
    """verify 和 restore 共用同一路径校验和内容校验，完整通过后才允许发布。"""
    m = read_manifest(z)
    files = m["files"]
    entries = z.infolist()
    if len(entries) != len(files) + 1 or set(z.namelist()) != set(files) | {MANIFEST}:
        raise ValueError("压缩包含缺失、重复或未登记条目")
    names = set()
    total = 0
    for rel, meta in files.items():
        check_name(rel, names)
        info = z.getinfo(rel)
        if info.is_dir() or stat.S_IFMT(info.external_attr >> 16) not in (0, stat.S_IFREG):
            raise ValueError("压缩包包含非普通文件：%s" % rel)
        if not isinstance(meta, dict) or meta.get("size") != info.file_size:
            raise ValueError("文件大小与清单不符：%s" % rel)
        total += info.file_size
    if total != m.get("totalBytes"):
        raise ValueError("总大小与清单不符")
    for rel, meta in files.items():
        with z.open(rel, "r") as src:
            if stage is None:
                actual = stream_digest(src)
            else:
                dest = stage / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("xb") as sink:
                    actual = stream_digest(src, sink)
        if any(actual[k] != meta.get(k) for k in actual):
            raise ValueError("文件校验失败：%s" % rel)
    return m


def cmd_verify(args) -> int:
    zp = Path(args.zip).expanduser().resolve()
    try:
        with zipfile.ZipFile(zp) as z:
            manifest = verify_archive(z)
    except Exception as exc:
        print("[ERR] 备份校验失败：%s" % exc, file=sys.stderr)
        return 1 if isinstance(exc, ValueError) else 2
    print("校验通过：%s（%d 个文件）" % (zp.name, len(manifest["files"])))
    return 0


def destination(target: Path, rel: str) -> Path:
    path = target
    for part in rel.split("/"):
        path = path / part
        reject_link(path)
    if not path.resolve().is_relative_to(target) or (path.exists() and not path.is_file()):
        raise ValueError("目标路径越界或与目录冲突：%s" % rel)
    return path


def merge_snapshot(stage: Path, target: Path, files: dict, force: bool) -> None:
    """合并到已有目录。保留未涉及的文件，失败时优先保全原件。"""
    for rel in files:
        path = destination(target, rel)
        if path.exists() and not force:
            raise ValueError("同名文件已存在：%s" % rel)
    saved = Path(tempfile.mkdtemp(prefix=".kb-originals-", dir=target.parent))
    touched = []
    keep_originals = False
    try:
        for rel in files:
            dst = destination(target, rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            old = saved / rel
            if dst.exists():
                if not force:
                    raise ValueError("目标已变化：%s" % rel)
                old.parent.mkdir(parents=True, exist_ok=True)
                os.replace(dst, old)
            touched.append(rel)
            if os.name == "nt":
                os.rename(stage / rel, dst)
            else:
                os.link(stage / rel, dst)
    except (Exception, KeyboardInterrupt) as exc:
        errors = []
        for rel in reversed(touched):
            try:
                dst = destination(target, rel)
                if dst.exists():
                    with dst.open("rb") as current:
                        if stream_digest(current)["sha256"] != files[rel]["sha256"]:
                            raise ValueError("保留外部修改：%s" % rel)
                    dst.unlink()
                if (saved / rel).is_file():
                    os.replace(saved / rel, dst)
            except Exception as err:
                errors.append(str(err))
        if errors:
            keep_originals = True
            raise ValueError("回滚需人工核对，原件位于 %s（%s）" % (saved, "；".join(errors))) from exc
        raise
    finally:
        if not keep_originals:
            shutil.rmtree(saved)


def cmd_restore(args) -> int:
    zp = Path(args.zip).expanduser().resolve()
    try:
        if not args.to.strip():
            raise ValueError("请指定恢复目录")
        raw_target = Path(args.to).expanduser()
        reject_link(raw_target)
        target = raw_target.resolve()
        if target.exists():
            if not target.is_dir():
                raise ValueError("目标不是目录：%s" % target)
            if any(target.iterdir()) and not args.force:
                raise ValueError("目标目录非空：%s（确认后加 --force）" % target)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".kb-restore-", dir=target.parent) as temp:
            stage = Path(temp) / "snapshot"
            stage.mkdir()
            with zipfile.ZipFile(zp) as z:
                m = verify_archive(z, stage)
            if not target.exists():
                stage.rename(target)
            else:
                merge_snapshot(stage, target, m["files"], args.force)
    except Exception as exc:
        print("[ERR] 恢复失败：%s" % exc, file=sys.stderr)
        return 2
    print("已恢复 %d 个文件 → %s（来源 %s，创建于 %s）" % (len(m["files"]), target, zp.name, m.get("createdAt")))
    return 0


def cmd_list(args) -> int:
    out_dir = Path(args.out).expanduser().resolve() if args.out else workspace_root() / "_automation" / "backups"
    if not out_dir.is_dir():
        print("暂无备份（目录不存在：%s）" % out_dir)
        return 0
    zips = sorted(out_dir.glob("vault-*.zip"), reverse=True)
    if not zips:
        print("暂无备份（%s）" % out_dir)
        return 0
    for z in zips:
        try:
            with zipfile.ZipFile(z) as zf:
                m = read_manifest(zf)
            print("%s  %d 文件  %.1f KB  note=%s" % (z.name, m.get("fileCount", 0), z.stat().st_size / 1024,
                                                     m.get("note") or "-"))
        except Exception as exc:  # noqa: BLE001
            print("%s  [损坏: %s]" % (z.name, exc))
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="知识库备份 / 校验 / 恢复")
    ap.add_argument("--vault", help="知识库目录（默认 kb-config 的 vault.path）")
    ap.add_argument("--config", help="kb-config.json 路径")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("--note", default="")
    c.add_argument("--out", help="备份输出目录（默认 _automation/backups）")
    c.add_argument("--json", action="store_true")
    sub.add_parser("list").add_argument("--out", help="备份目录")
    v = sub.add_parser("verify")
    v.add_argument("zip")
    r = sub.add_parser("restore")
    r.add_argument("zip")
    r.add_argument("--to", required=True)
    r.add_argument("--force", action="store_true")
    args = ap.parse_args()
    if args.cmd == "create":
        try:
            return cmd_create(args, resolve_vault(args))
        except (OSError, ValueError, RuntimeError) as exc:
            print("[ERR] 备份未创建：%s" % exc, file=sys.stderr)
            return 2
    if args.cmd == "list":
        return cmd_list(args)
    if args.cmd == "verify":
        return cmd_verify(args)
    if args.cmd == "restore":
        return cmd_restore(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
