"""按当前通道查找不同的笔记，再定向回读原文。不会换通道、下载模型或安装作业。"""
from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import io
import json
from pathlib import Path, PureWindowsPath
import re
import sys
from types import SimpleNamespace
from unicodedata import normalize

import kb_search as src
from kb_config import config_path, load

# 只去常见问句成分。不根据业务库猜同义词，特有名词由 Agent 用 --rewrite 指定。
FILLERS = re.compile(
    r"请问|麻烦|能否|是否|应该|怎样|如何|为什么|什么时候|哪一个|哪些|怎么|"
    r"什么|哪个|哪里|多少|能不能|有没有|怎么办|可以|需要|应该|我们|一个|问题|"
    r"[，。？！、：；（）“”‘’,.?!:;()\s]+|[的了吗呢啊和与把在要是被到里]"
)


def fold(s):
    return normalize("NFC", str(s)).casefold()


def clean_terms(q):
    words = [m[0] for part in FILLERS.split(q) for m in src.RE_TOKEN.finditer(part)
             if len(m[0]) >= 2]
    return list(dict.fromkeys(words))[:12]


def controls(args):
    query = args.query.strip()
    rewrite = (args.rewrite or "").strip()
    if not query or not src.tokenize(query) or len(query) > 512 or len(rewrite) > 256:
        raise ValueError("请提供简短的问题（最多 512 字）和可选检索词（最多 256 字）。")
    if args.rewrite is not None and not src.tokenize(rewrite):
        raise ValueError("请给出有效的 --rewrite 检索词。")
    if args.current:
        if args.state and args.state != "生效":
            raise ValueError("--current 与其他状态不能同时指定。")
        args.state = "生效"
    if not 1 <= args.k <= 20 or not 40 <= args.max_chars <= 5000 or args.max_bytes < 0:
        raise ValueError("k 请取 1 到 20，片段请取 40 到 5000 字，字节预算不能为负。")
    if args.path:
        prefix = args.path.replace("\\", "/")
        if PureWindowsPath(prefix).drive or not prefix.strip("/") or any(
                not x or x.startswith(".") for x in prefix.rstrip("/").split("/")):
            raise ValueError("范围请给出库内相对路径。")
        args.path = prefix
    if args.include_excluded and (not args.path or not (args.path.endswith("/") or args.path.lower().endswith(".md"))):
        raise ValueError("查排除区须同时明确 --path 目录（以 / 结尾）或具体 .md 笔记。")
    if len(args.must) > 5 or any(not s.strip() or len(s) > 128 or "\n" in s for s in args.must):
        raise ValueError("最多指定五个 --must，每个非空且不超过 128 字。")
    if args.heading and not any(x.strip() for x in args.heading.split(">")):
        raise ValueError("请给出标题。")
    return query, rewrite or query


def bind(args):
    cfgpath = config_path(getattr(args, "config", None))
    cfg = load(cfgpath)
    mode = cfg["retrieval"].get("mode")
    if cfg.get("initialized") is not True or mode not in ("index", "wiki"):
        raise ValueError("请先完成初始化并选择检索通道。")
    args.vault = Path(cfg["vault"]["path"]).expanduser().resolve()
    if not args.vault.is_dir():
        raise ValueError("目标知识库目录不存在。")
    args.mode, args.dirs = mode, cfg["vault"].get("dirs")
    args.settings = cfg["retrieval"].get("index") or {}
    args.index = None
    args.build_on_demand = mode == "index" and args.settings.get("buildOnDemand", True)
    if mode == "index":
        args.index = Path(args.settings.get("db") or src.DEFAULT_INDEX).expanduser().resolve()


def components(terms, query):
    # 优先保留完整检索词。中文双字用于找可能的标题，不能当作证据。
    return list(dict.fromkeys(terms + clean_terms(query) + src.tokenize(query)))[:24]


def name_score(path, title, terms, hints):
    name = re.sub(r"^\d+[. _-]+", "", fold(Path(path).stem))
    titles = [name, fold(title or "")]
    full = " ".join(terms)
    direct = 60 if full in titles else 0
    if re.fullmatch("[a-z0-9_]+", full) and any(src._has_symbol(n, full) for n in titles):
        direct += 17
    if len(terms) == 1:
        topic = re.sub(r"[ _-]*(?:总览|概览|索引|总述|概述|入口|导航|overview|index)$", "", name)
        if topic != name and topic.startswith(full):
            direct += max(0, 32 - 4 * (len(topic) - len(full)))
            if name.endswith(("总览", "概览", "总述", "概述", "overview")):
                direct += 7
    covered = sum(any(t in name_ for name_ in titles) for t in terms)
    matched = sum(any(t in name_ for name_ in titles) for t in hints)
    return direct + 37 * covered / len(terms) + min(14, matched * 3)


def index_candidates(args, prompt, flags):
    opts = dict(vars(args))
    opts.update(cmd="search", query=prompt, json=True, k=max(48, args.k * 5), max_bytes=0,
                max_chars=120, symbols=[], offset=0, rank="auto", phrase=False)
    out = io.StringIO()
    with redirect_stdout(out):
        if src.cmd_search(SimpleNamespace(**opts)) != 0:
            raise ValueError("全文查询失败，请检查关键词和索引。")
    rows = json.loads(out.getvalue())
    if len(rows) == opts["k"]:
        flags.add("candidate_limit")
    result = {}
    for pos, row in enumerate(rows):
        # 全文通道保留 BM25 和主题路由的首选结果，后续按笔记去重。
        result.setdefault(row["path"], 1000 - pos)
    return result


def wiki_candidates(args, terms, hints):
    result = {}
    for row in src.wiki_entries(args.vault, args.path or "", args.include_excluded, args.dirs, args.settings):
        if not src.wiki_filter(row, args):
            continue
        surface = fold("\n".join([row["filename"], row["title"], row["description"], *row["headings"]]))
        matched = sum(t in surface for t in terms)
        overlap = sum(t in surface for t in hints)
        if not matched and not overlap:
            continue
        result[row["path"]] = (name_score(row["path"], row["title"], terms, hints)
                                + 30 * matched / len(terms) + min(22, overlap * 3)
                                + 20 * any(fold(h) == " ".join(terms) for h in row["headings"]))
    return result


def must_match(text, token):
    if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", token):
        return src._has_symbol(text, token)
    return token in text


def clip(block, focus, limit, must, terms, source):
    lines = list(block["lines"])
    # 目录标题后可能立即接下一层小标题。允许展示子节，绝不越过同级标题。
    if len(block["text"]) < limit and src.RE_HEADING.match(lines[0][1]):
        level = len(src.RE_HEADING.match(lines[0][1])[1])
        remaining = limit - len(block["text"])
        for i in range(lines[-1][0], len(source)):
            match = src.RE_HEADING.match(source[i])
            if (match and len(match[1]) <= level) or len(source[i]) >= remaining:
                break
            lines.append((i + 1, source[i]))
            remaining -= len(source[i]) + 1
    begin = finish = focus
    text = lines[focus][1]
    if len(text) > limit:
        pivot = next((text.find(t) for t in must if t in text), None)
        if pivot is None:
            pivot = next((fold(text).find(t) for t in terms if t in fold(text)), 0)
        offset = max(0, min(len(text) - limit, pivot - limit // 4))
        text = text[offset:offset + limit]
    else:
        while True:
            if finish + 1 < len(lines) and len(text) + len(lines[finish + 1][1]) < limit:
                finish += 1
                text += "\n" + lines[finish][1]
            elif begin and len(text) + len(lines[begin - 1][1]) < limit:
                begin -= 1
                text = lines[begin][1] + "\n" + text
            else:
                break
    return [lines[begin][0], lines[finish][0]], text


def evidence(args, path, terms, hints, question):
    raw = src._note_file(args.vault, path).read_text(encoding="utf-8-sig")
    lines = raw.splitlines()
    fm, start = src.parse_frontmatter(lines)
    fields = {k: normalize("NFC", str(fm.get(k) or "")) for k in ("state", "project", "kind")}
    if not src.wiki_filter(dict(fields, tags=fm.get("tags")), args):
        return None
    if args.heading:
        bounds = src._heading_lines(lines, [h.strip() for h in args.heading.split(">") if h.strip()])
        if not bounds:
            return None
        start, end = bounds
        lines = lines[:end]
        start -= 1
    query_tokens = set(src.tokenize(question))
    reduced = set(hints) | query_tokens
    ranked = []
    blocks = src.split_blocks(lines, start)
    # 文件名和大标题通常重复主题。优先找子标题及正文中的动作、对象和限定条件。
    topic = fold(Path(path).stem + " " + str(fm.get("title", "")))
    for b in blocks:
        if not all(must_match(b["text"], t) for t in args.must):
            continue
        head = fold(b["heading"] or "")
        text = fold(b["text"])
        # 优先定位具体小节。文件名往往只代表主题，首段常常是目录。
        is_title = b["text"].startswith("# ") and len(blocks) > 1
        if is_title:
            head = ""
            text = text.partition("\n")[2]
        title_weight = sum((6 if len(t) > 2 else 3) for t in reduced if t in head)
        coverage = sum((1 if t in topic else 2) for t in reduced if t in text)
        exact = sum((3 if t in topic else 8) for t in terms if t in text)
        hit = (title_weight + coverage + exact + 12 * (" ".join(terms) in text)
               + 12 * any(t in head for t in terms) - 7 * is_title)
        ranked.append((hit, b))
    if not ranked:
        return None
    for score, b in sorted(ranked, key=lambda item: -item[0]):
        def line_value(i):
            s = fold(b["lines"][i][1])
            return (sum(t in s for t in reduced) + 4 * sum(t in s for t in terms)
                    + 100 * sum(must_match(b["lines"][i][1], t) for t in args.must))
        focus = max(range(len(b["lines"])), key=line_value)
        bounds, text = clip(b, focus, args.max_chars, args.must, terms, lines)
        if not all(must_match(text, t) for t in args.must):
            continue
        found = [t for t in terms if t in fold(text)]
        if not text.strip():
            continue
        strength = "exact" if len(found) == len(terms) else "partial" if found else "context"
        return dict(path=path, lines=bounds, hit_line=b["lines"][focus][0], match=strength,
                    breadcrumb=b["breadcrumb"], text=text, matched=found, **fields)
    return None


def find(args):
    question, prompt = controls(args)
    terms = list(dict.fromkeys(fold(prompt).split()))
    hints = list(dict.fromkeys(fold(x) for x in components(terms, prompt)))
    flags = set()
    if args.mode == "index":
        scores = index_candidates(args, prompt, flags)
    elif args.mode == "wiki":
        scores = wiki_candidates(args, terms, hints)
    else:
        raise ValueError("未选择检索方式。")
    if args.path and args.path.lower().endswith(".md"):
        scores = {p: s for p, s in scores.items() if src._path_key(p) == src._path_key(args.path)}
    pool = sorted(scores, key=lambda p: (-scores[p], p))
    read_limit = max(12, args.k * 2)
    hits = []
    reads = 0
    for path in pool[:read_limit]:
        reads += 1
        row = evidence(args, path, terms, hints, question)
        if row is None:
            continue
        hits.append(row)
        if len(hits) == args.k:
            break
    if reads < len(pool) and len(hits) < args.k:
        flags.add("read_limit")
    return dict(mode=args.mode, query=question, keywords=prompt, readNotes=reads,
                warnings=sorted(flags), hits=hits)


def render(data, args):
    def encode():
        return json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    if args.json:
        while args.max_bytes and len(encode().encode("utf-8")) > args.max_bytes:
            if len(data["hits"]) < 2:
                raise ValueError("首条结果或响应头超出字节预算，请调大 --max-bytes。")
            data["hits"].pop()
            if "output_limit" not in data["warnings"]:
                data["warnings"].append("output_limit")
        sys.stdout.write(encode())
        return 0
    used = 0
    for row in data["hits"]:
        label = {"exact": "含全部检索词", "partial": "含部分检索词", "context": "关联线索"}[row["match"]]
        part = (f"## {row['path']} · {label} · 第 {row['lines'][0]}–{row['lines'][1]} 行 · "
                f"{row['state'] or '状态未知'} · {row['breadcrumb']}\n{row['text']}\n")
        size = len(part.encode("utf-8"))
        if args.max_bytes and used + size > args.max_bytes:
            if not used:
                raise ValueError("首条结果超出字节预算，请调大 --max-bytes。")
            data["warnings"].append("output_limit")
            break
        print(part, end="")
        used += size
    if data["warnings"]:
        print("结果受候选、回读或输出预算限制。可缩小范围后再查。", file=sys.stderr)
    if not data["hits"]:
        print("本轮未找到可展示的片段。请核对范围、状态和检索词。", file=sys.stderr)
        return 1
    return 0


def options(p):
    p.add_argument("query", help="用户原问题或关键词")
    p.add_argument("--rewrite", help="Agent 从问题中提炼的检索词，用空格分隔")
    p.add_argument("--must", action="append", default=[], help="片段必须含有的原文或标识符，可重复")
    p.add_argument("--heading", help="仅在指定标题内取证，可用 > 指定层级")
    p.add_argument("--current", action="store_true", help="仅接受 state=生效，缺状态也不返回")
    for key in ("project", "kind", "state", "tag", "path"):
        p.add_argument("--" + key)
    p.add_argument("--include-excluded", action="store_true")
    p.add_argument("-k", type=int, default=5)
    p.add_argument("--max-chars", type=int, default=600)
    p.add_argument("--max-bytes", type=int, default=36000)
    p.add_argument("--json", action="store_true")


def main():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("--config")
    options(p)
    args = p.parse_args()
    try:
        controls(args)
        bind(args)
        return render(find(args), args)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, src.SQLiteError) as exc:
        print(f"[ERR] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
