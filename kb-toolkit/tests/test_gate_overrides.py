"""工作区门禁例外：_automation/gate-overrides.json 的合并与缺省行为。"""
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
SOURCE = KIT / "components" / "tools" / "check_gates.py"


class GateOverridesTest(unittest.TestCase):
    def load(self, overrides=None):
        td = tempfile.TemporaryDirectory(prefix="kb-gate-ov-")
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        tools = root / "_automation" / "tools"
        tools.mkdir(parents=True)
        copy = tools / "check_gates.py"
        copy.write_bytes(SOURCE.read_bytes())
        (tools / "kb_config.py").write_bytes((SOURCE.parent / "kb_config.py").read_bytes())
        if overrides is not None:
            (root / "_automation" / "gate-overrides.json").write_text(
                json.dumps(overrides, ensure_ascii=False), encoding="utf-8")
        spec = importlib.util.spec_from_file_location("check_gates_under_test", copy)
        module = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(tools))
        try:
            spec.loader.exec_module(module)
        finally:
            sys.path.remove(str(tools))
        return module

    def test_defaults_without_overrides_file(self):
        mod = self.load()
        before = (mod.DIR_EXCLUDE, mod.VOL_WHITELIST, mod.KIND_BY_DIR)
        mod.apply_workspace_overrides()
        self.assertEqual(before, (mod.DIR_EXCLUDE, mod.VOL_WHITELIST, mod.KIND_BY_DIR))
        self.assertEqual((), mod.VOL_WHITELIST)

    def test_workspace_overrides_merge_and_reset(self):
        mod = self.load({
            "dirExclude": ["09-业务知识/03-数据模型/表/"],
            "volWhitelist": ["09-业务知识/01-业务功能域/01-基础信息管理.md"],
            "kindByDir": [{"pattern": "^10-项目/示例/验证过程/", "kinds": ["过程"]}],
        })
        mod.apply_workspace_overrides()
        self.assertIn("09-业务知识/03-数据模型/表/", mod.DIR_EXCLUDE)
        self.assertIn("01-工作台/日记/", mod.DIR_EXCLUDE)
        self.assertIn("09-业务知识/01-业务功能域/01-基础信息管理.md", mod.VOL_WHITELIST)
        self.assertEqual(mod.KIND_BY_DIR[0], ("^10-项目/示例/验证过程/", ("过程",)))
        # repeated calls are idempotent, not cumulative
        first = (mod.DIR_EXCLUDE, mod.VOL_WHITELIST, mod.KIND_BY_DIR)
        mod.apply_workspace_overrides()
        self.assertEqual(first, (mod.DIR_EXCLUDE, mod.VOL_WHITELIST, mod.KIND_BY_DIR))

    def test_malformed_overrides_fail_with_clear_error(self):
        mod = self.load({"kindByDir": "bad"})
        with self.assertRaises((TypeError, ValueError, KeyError)):
            mod.apply_workspace_overrides()


if __name__ == "__main__":
    unittest.main()
