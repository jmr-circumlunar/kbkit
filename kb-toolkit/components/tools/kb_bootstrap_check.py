"""Validate a reviewed code-knowledge batch before recording it as generated."""

import ast
import json
import re
from collections import Counter
from pathlib import Path

from kb_pointer_check import INLINE_CODE, POINTER, check_symbol, iter_notes, repo_map
from kb_search import RE_HEADING, parse_frontmatter, wiki_description


WIKI_LINK = re.compile(r"(?<!!)\[\[([^\]\n]+)\]\]")
DOMAIN_SECTIONS = ("职责边界", "入口", "关键实现指针", "数据读写", "依赖", "待确认")
PLACEHOLDER = re.compile(r"(?:[-*]\s*)?(?:待补充|待填写|TODO|TBD|…|\.{3}|<[^>]+>)[。.]?", re.I)


def manifest_path(vault, projects, value):
    if not isinstance(value, str) or not value.strip() or "\\" in value:
        raise ValueError("计划里的笔记路径须为使用正斜杠的库内相对路径")
    rel = Path(value)
    path = (vault / rel).resolve()
    if rel.is_absolute() or ".." in rel.parts or path.suffix.lower() != ".md" or not path.is_relative_to(projects):
        raise ValueError(f"笔记须位于配置的项目目录下：{value}")
    return path


def split_sections(lines):
    sections = {}
    current = None
    for line in lines:
        heading = RE_HEADING.match(line)
        if heading and len(heading[1]) <= 2:
            current = re.sub(r"^[一二三四五六七八九十0-9]+[、.．]\s*", "", heading[2]).strip()
            sections.setdefault(current, [])
        elif current and not heading and line.strip():
            sections[current].append(line.strip())
    return sections


def pointer_resolves(path, symbol, cache):
    if path not in cache:
        text = path.read_text(encoding="utf-8-sig", errors="replace")
        if path.suffix.lower() == ".py":
            try:
                tree = ast.parse(text)
            except SyntaxError:
                return False
            definitions, pending = set(), [("", tree)]
            while pending:
                prefix, node = pending.pop()
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    qualified = f"{prefix}.{node.name}" if prefix else node.name
                    definitions.update((node.name, qualified))
                    prefix = qualified
                elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    definitions.add(node.id)
                pending.extend((prefix, child) for child in ast.iter_child_nodes(node))
            cache[path] = definitions
        else:
            cache[path] = text
    symbols = cache[path]
    if isinstance(symbols, set):
        return symbol in symbols
    return check_symbol(symbols, symbol)


def inspect_note(path, vault, domain, repos, cache, candidates, names):
    messages, linked = [], set()
    text = path.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    meta, start = parse_frontmatter(lines)
    if not isinstance(meta.get("title"), str) or not meta["title"].strip():
        messages.append("缺少标题元数据 title")
    if not wiki_description(meta, lines[1:start - 1]):
        messages.append("缺少供 Wiki 查询的 description 或 summary")
    if not any(RE_HEADING.match(line) for line in lines[start:]):
        messages.append("正文缺少 Markdown 标题")
    if domain:
        sections = split_sections(lines[start:])
        for section in DOMAIN_SECTIONS:
            if not any(not PLACEHOLDER.fullmatch(line) for line in sections.get(section, ())):
                messages.append(f"缺少有效章节：{section}")

    valid = 0
    for raw in INLINE_CODE.findall(text):
        pointer = POINTER.fullmatch(raw.strip())
        if not pointer:
            continue
        repo_id, relative, symbol = pointer.groups()
        # 普通的带冒号行内文字不参与校验；带文件和符号的代码指针必须可达。
        if not symbol and repo_id not in repos:
            continue
        root = repos.get(repo_id)
        target = (root / relative).resolve() if root else None
        if not target or not target.is_relative_to(root) or not target.is_file() or not symbol:
            messages.append(f"无效代码指针：{raw}")
            continue
        if not pointer_resolves(target, symbol, cache):
            messages.append(f"源码符号未找到：{raw}")
            continue
        valid += 1
    if domain and not valid:
        messages.append("功能域必须有可达的源码指针")

    for match in WIKI_LINK.findall(text):
        link = match.split("|", 1)[0].split("#", 1)[0].strip().replace("\\", "/")
        if not link:
            continue
        stem = link if link.lower().endswith(".md") else link + ".md"
        target = (vault / stem).resolve()
        if target not in candidates:
            target = (path.parent / stem).resolve()
        if target not in candidates and "/" not in stem and names[Path(stem).name] == 1:
            target = next(item for item in candidates if item.name == Path(stem).name)
        if target in candidates:
            linked.add(target)
        else:
            messages.append(f"Wiki 链接不存在或有歧义：{link}")
    return valid, linked, messages


def check_bootstrap(cfg, manifest):
    vault = Path(cfg["vault"]["path"]).expanduser().resolve()
    projects = (vault / cfg["vault"]["dirs"]["projects"]).resolve()
    if not projects.is_relative_to(vault):
        raise ValueError("项目目录不在知识库内")
    repos = {key: path.resolve() for key, path in repo_map(cfg).items()}
    if not cfg["codeSpaces"]["enabled"] or not repos:
        raise ValueError("代码知识验收需要已接入的代码空间")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("notes"), list):
        raise ValueError("验收清单需要 entry 和 notes")
    entry = manifest_path(vault, projects, manifest.get("entry"))
    listed = {}
    for note in manifest["notes"]:
        if not isinstance(note, dict):
            raise ValueError("notes 每项需要 path，可选 domain")
        path = manifest_path(vault, projects, note.get("path"))
        domain = note.get("domain", "")
        if not isinstance(domain, str) or path in listed:
            raise ValueError(f"笔记重复或功能域名称无效：{path.relative_to(vault)}")
        listed[path] = domain.strip()
    if entry not in listed or listed[entry]:
        raise ValueError("项目门面须列入验收清单，且无需标注 domain")
    domains = [domain for domain in listed.values() if domain]
    if not domains or len(set(domains)) != len(domains):
        raise ValueError("至少需要一个功能域，每个功能域对应唯一一篇笔记")

    candidates = {p.resolve() for p in iter_notes(vault) if p.is_file() and p.resolve().is_relative_to(vault)}
    names = Counter(p.name for p in candidates)
    cache, links = {}, {}
    total, errors = 0, []
    for path, domain in listed.items():
        relative = path.relative_to(vault).as_posix()
        if not path.is_file():
            errors.append(f"{relative}：计划中的笔记尚未生成")
            continue
        try:
            valid, links[path], messages = inspect_note(path, vault, domain, repos, cache, candidates, names)
            total += valid
            errors.extend(f"{relative}：{message}" for message in messages)
        except (OSError, UnicodeError) as exc:
            errors.append(f"{relative}：{exc}")
    visited, pending = set(), [entry]
    while pending:
        note = pending.pop()
        if note not in visited:
            visited.add(note)
            pending.extend(links.get(note, set()) - visited)
    for path in sorted(listed.keys() - visited):
        errors.append(f"{path.relative_to(vault).as_posix()}：无法从项目门面导航到此笔记")
    return {"notes": len(listed), "domains": domains, "pointers": total, "errors": errors}


def check_manifest(cfg, path):
    return check_bootstrap(cfg, json.loads(path.read_text(encoding="utf-8-sig")))
