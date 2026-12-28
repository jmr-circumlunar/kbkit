"""只在临时目录验证检索，无需真实库或第三方包。"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch
from unicodedata import normalize

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "components" / "tools"))
import kb_search as kb


class SearchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="kb-search-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vault = self.root / "知识库 有空格"
        self.vault.mkdir()
        self.index = self.root / "state" / "index.db"
        self.cfg = self.root / "config.json"
        self.config()

    def config(self, mode="index", **settings):
        cfg = {"vault": {"path": str(self.vault)},
               "retrieval": {"mode": mode, "index": {"db": str(self.index), **settings}}}
        self.cfg.write_text(json.dumps(cfg), encoding="utf-8")

    def note(self, rel, text):
        p = self.vault / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def cli(self, *args, expected=0):
        out, err = io.StringIO(), io.StringIO()
        argv = ["kb_search.py", "--config", str(self.cfg), *args]
        with patch.object(sys, "argv", argv), redirect_stdout(out), redirect_stderr(err):
            code = kb.main()
        self.assertEqual(code, expected, msg=err.getvalue())
        return out.getvalue()

    def search(self, *args):
        return json.loads(self.cli("search", *args, "--json"))

    def test_no_implicit_index_for_unbound_vault_or_invalid_config(self):
        self.note("交接.md", "# 交接材料\n明天见。")
        with patch.object(kb, "config_path", return_value=self.root / "missing"), patch.dict(os.environ, KB_CONFIG=""), \
             patch.object(kb, "DEFAULT_INDEX", self.index), redirect_stdout(io.StringIO()):
            with patch.object(sys, "argv", ["kb_search.py", "--vault", str(self.vault), "list"]):
                self.assertEqual(kb.main(),0)
            self.assertFalse(self.index.exists())
            with patch.object(sys, "argv", ["kb_search.py", "--vault", str(self.vault), "--index", str(self.index), "list"]):
                self.assertEqual(kb.main(),0)
            self.assertTrue(self.index.is_file())
        before = self.index.read_bytes()
        self.config("unknown")
        self.cli("build", expected=2)
        self.assertEqual(self.index.read_bytes(),before)

    def test_overview_and_navigation_keep_paging_stable(self):
        self.note("物流/配送时效-概览.md", "# 配送时效\n承诺次日到达。")
        self.note("物流/00-配送时效-索引.md", "# 配送时效\n## 服务范围\n见各网点")
        self.note("物流/旧/配送时效-总览.md", "---\nstate: 已被取代\n---\n# 配送时效\n旧版")
        for n in range(9):
            self.note(f"物流/网点{n}.md", "# 配送时效\n配送时效" * 4)
        result = self.search("配送时效", "-k", "6")
        self.assertEqual([r["path"] for r in result[:2]], ["物流/配送时效-概览.md", "物流/00-配送时效-索引.md"])
        self.assertEqual(result[2:4], self.search("配送时效", "--offset", "2", "-k", "2"))
        self.assertEqual(self.search("配送时效", "--rank", "bm25", "-k", "3"),
                         self.search("配送时效", "--rank", "bm25", "-k", "6")[:3])

    def test_json_budget_is_serialized_utf8_for_both_modes(self):
        for name in ("东区", "北区", "南区"):
            self.note(name + ".md", "# 物流看板\n配送时效")
        for mode in ("index", "wiki"):
            self.config(mode)
            one = self.cli("search", "物流看板", "--json", "-k", "1")
            size = len(one.encode("utf-8"))
            result = self.cli("search", "物流看板", "--json", "--max-bytes", str(size))
            self.assertEqual(len(json.loads(result)), 1)
            self.assertLessEqual(len(result.encode("utf-8")), size)
            self.cli("search", "物流看板", "--json", "--max-bytes", "2", expected=2)

    def test_scope_and_wiki_boundary(self):
        for project in ("北区", "北区二"):
            self.note(f"10-项目/{project}/项目记忆/交接.md",
                      f"---\nproject: {project}\nkind: 现状\n---\n# 发货方案\n快递改为空运")
        for mode in ("index", "wiki"):
            with self.subTest(mode=mode):
                self.config(mode)
                scoped = self.search("发货方案", "--project", "北区", "--path", "10-项目/北区/")
                self.assertEqual([r["path"] for r in scoped], ["10-项目/北区/项目记忆/交接.md"])
                self.assertEqual(self.search("发货方案", "--project", "北区二", "--path", "10-项目/北区/"), [])
                self.assertNotIn("北区二", self.cli("list", "--project", "北区"))
                self.assertEqual(len(self.search("空运", "--project", "北区")), int(mode == "index"))
                if mode == "index":
                    data = json.loads(self.cli("facets", "--project", "北区二", "--json"))
                    self.assertEqual(data["kind"], {"现状": 1})

    def test_hidden_files_and_directories_are_not_search_candidates(self):
        for prefix in (".kb", ".trash", "项目/.history", "项目/.drafts", "项目/子目录/.obsidian"):
            self.note(prefix + "/旧.md", "# 红色撤销单")
        self.note("项目/.隐藏.md", "# 红色撤销单")
        for mode in ("index", "wiki"):
            self.config(mode)
            self.assertEqual(self.search("红色撤销单"), [])
            self.assertEqual(self.search("红色撤销单", "--include-excluded"), [])
            self.assertIn("共 0 篇", self.cli("list"))

    def test_exclusions_and_narrow_allowlist(self):
        for name in ("90-独立项目/甲", "90-独立项目/甲乙", "01-工作台/日记", "普通"):
            self.note(name + "/样本.md", "# 蓝色出入证")
        for mode in ("index", "wiki"):
            self.config(mode, allow=["90-独立项目/甲"], excludeFiles=["普通/样本.md"])
            self.assertEqual(len(self.search("蓝色出入证", "--include-excluded")), 4)
            if mode == "index":
                # 全量索引已含排除区，查询阶段仍须执行权限范围过滤。
                self.config(mode, buildOnDemand=False, allow=["90-独立项目/甲"], excludeFiles=["普通/样本.md"])
            rows = self.search("蓝色出入证")
            self.assertEqual([x["path"] for x in rows], ["90-独立项目/甲/样本.md"])

    def test_atomic_replace_even_when_timestamp_and_length_match_then_delete(self):
        p = self.note("记忆.md", "# 运输\n旧版汽运")
        self.assertEqual(len(self.search("汽运")), 1)
        st = p.stat()
        q = self.note("待写入.tmp", "# 运输\n新版铁路")
        os.utime(q, ns=(st.st_atime_ns, st.st_mtime_ns))
        q.replace(p)
        self.assertEqual(len(self.search("铁路")), 1)
        self.assertEqual(self.search("汽运"), [])
        p.unlink()
        self.assertEqual(self.search("铁路"), [])
        self.assertIn("共 0 篇", self.cli("list"))

    def test_nfd_disk_name_and_nfc_filters(self):
        folder = normalize("NFD", "Café")
        self.note(f"项目/{folder}/交接.md", f"---\nproject: {folder}\n---\n# 试运行\n准许交付")
        for mode in ("index", "wiki"):
            self.config(mode)
            rows = self.search("试运行", "--path", "项目\\Café\\", "--project", "Café")
            self.assertEqual(len(rows), 1)
            self.assertIn("准许交付", self.cli("show", rows[0]["path"]))
            if mode == "index":
                self.assertTrue(kb.verify_index(self.index, "项目/Café/交接.md", "准许交付"))
            self.config(mode, exclude=["项目/Café/"])
            self.assertEqual(self.search("试运行"), [])

    def test_phrase_repetition_mixed_order_and_single_character(self):
        self.note("甲.md", "# 约束\n接口 SKU_ID 追加 777 条\n人人人")
        self.note("乙.md", "# 约束\n追加 SKU_ID 接口 777 条\n人人")
        self.assertEqual([x["path"] for x in self.search("人人人", "--phrase")], ["甲.md"])
        self.assertEqual([x["path"] for x in self.search("接口 SKU_ID 追加 777 条", "--phrase")], ["甲.md"])
        self.assertEqual(len(self.search("接")), 2)
        self.assertEqual(self.search("--symbols", "sku_id"), [])
        self.assertEqual(len(self.search("--symbols", "SKU_ID")), 2)

    def test_exact_tags_without_optional_yaml(self):
        self.note("甲.md", "---\ntags: [协作, 'KB_A']\n---\n# 交接")
        self.note("乙.md", "---\ntags:\n  - 协作\n  - KBXA\n---\n# 交接")
        with patch.dict(sys.modules, {"yaml": None}):
            for mode in ("index", "wiki"):
                self.config(mode)
                self.assertEqual(len(self.search("交接", "--tag", "协作")), 2)
                self.assertEqual([x["path"] for x in self.search("交接", "--tag", "KB_A")], ["甲.md"])
                self.assertEqual(self.search("交接", "--tag", "%"), [])

    def test_line_and_snippet_follow_real_body_match(self):
        self.note("深处.md", "# 标题\n" + "说明\n" * 10 + "前" * 500 + "批准回滚 Mixed_Code")
        for q in ("回滚机制", "mixed_code"):
            row = self.search(q, "--max-chars", "60")[0]
            self.assertEqual(row["hit_line"], 12)
            self.assertIn("回滚 Mixed_Code", row["text"])
            self.assertIn("Mixed_Code", self.cli("show", row["path"], "--start", "12", "--end", "12"))

    def test_show_and_outline_confined_to_vault(self):
        outside = self.root / "外部.md"
        outside.write_text("# 外部标记", encoding="utf-8")
        for cmd in ("show", "outline"):
            for name in ("../外部.md", str(outside)):
                self.assertEqual(self.cli(cmd, name, expected=2), "")

    def test_bom_dates_and_heading(self):
        self.note("入口.md", "\ufeff---\nupdated: 2026-12-01\n---\n# 入口\n## 交付\n操作指引")
        self.assertEqual(json.loads(self.cli("outline", "入口.md", "--frontmatter"))["updated"], "2026-12-01")
        self.assertIn("操作指引", self.cli("show", "入口.md", "--heading", "入口 > 交付"))


if __name__ == "__main__":
    unittest.main()
