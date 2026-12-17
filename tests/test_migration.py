import unittest
from copy import deepcopy
from unittest.mock import patch

from repocheck.migration import assess


READY = "已声明要求满足，未实际启动"
TOOLS = {"fast-anything", "rust-anything", "cargo", "rustc"}
PATHS = ["src/parser.py", "tests/test_parser.py", "bench/parse.py"]


def requirement(name, state, required=True):
    return dict(group="app", name=name, want="3.12", actual="未知", state=state,
                evidence="pyproject.toml", required=required)


def report(paths=PATHS, rows=(), overall=READY, tools=TOOLS):
    with patch("shutil.which", side_effect=lambda name: f"/bin/{name}" if name in tools else None):
        return assess(paths, list(rows), overall)


class MigrationTests(unittest.TestCase):
    def test_project_gate_precedes_any_migration_decision(self):
        for overall, reason in [("未识别出可运行程序", "不适用"), ("当前环境不满足", "必需"),
                                ("无法确认", "补证")]:
            with self.subTest(overall=overall):
                lines = report(overall=overall)
                self.assertIn(overall, lines[0])
                self.assertIn(reason, lines[0])
                self.assertNotIn("可做一个可回退的模块试点", "\n".join(lines))

    def test_gate_names_required_evidence_not_optional_items(self):
        for overall, state in [("当前环境不满足", "不满足"), ("无法确认", "无法判断")]:
            with self.subTest(overall=overall):
                rows = [requirement("Python", state), requirement("演示插件", state, False)]
                text = "\n".join(report(rows=rows, overall=overall))
                self.assertIn("Python", text)
                self.assertIn("pyproject.toml", text)
                self.assertNotIn("演示插件", text)

    def test_tool_availability_is_dynamic_and_not_a_project_requirement(self):
        rows = [requirement("Python", "已满足")]
        original = deepcopy(rows)
        with patch("subprocess.Popen", side_effect=AssertionError("不应启动程序")):
            present = report(rows=rows)
            absent = report(rows=rows, tools=set())
        self.assertEqual(rows, original)
        self.assertIn(READY, absent[0])
        self.assertEqual(present[0], absent[0])
        for tool in TOOLS:
            self.assertIn(f"{tool}=已找到", "\n".join(present))
            self.assertIn(f"{tool}=未找到", "\n".join(absent))
        self.assertNotIn("可做一个可回退的模块试点", "\n".join(absent))

    def test_profile_and_compatibility_are_not_inferred_from_files(self):
        text = "\n".join(report(PATHS + ["profile.json"]))
        for clue in PATHS:
            self.assertIn(clue, text)
        for fact in ("EL4CTEO/fast-anything", "erkamyaman/rust-anything", "未取得真实 profile",
                     "代表性负载", "兼容性未知", "不建议整项重写"):
            self.assertIn(fact, text)

    def test_upstream_workflow_is_not_local_validation(self):
        for tools in (TOOLS, set()):
            with self.subTest(tools=tools):
                text = "\n".join(report(tools=tools))
                for clue in ("上游 README", "analyze/profile", "record", "gate", "go",
                             "front-door", "未在本机运行", "样本", "兼容性未知"):
                    self.assertIn(clue, text)

    def test_reversible_pilot_only_needs_its_own_tools(self):
        text = "\n".join(report(tools=TOOLS - {"fast-anything"}))
        for safeguard in ("可做一个可回退的模块试点", "基线", "快照", "行为回放", "单独测"):
            self.assertIn(safeguard, text)
        for tool in ("rust-anything", "cargo", "rustc"):
            with self.subTest(missing=tool):
                self.assertNotIn("可做一个可回退的模块试点", "\n".join(report(tools=TOOLS - {tool})))

    def test_path_clues_cannot_substitute_for_one_another(self):
        for paths in (["src/parser.py", "bench/parse.py"], ["tests/test_parser.py"],
                      ["tests/README.md", "src/parser.py"],
                      ["tests/test_parser.py", "bench/parse.py", "node_modules/parser/index.js"],
                      ["src/lib.rs", "tests/parse.rs"]):
            with self.subTest(paths=paths):
                self.assertNotIn("可做一个可回退的模块试点", "\n".join(report(paths)))
        for paths in (["lib/parse.ts", "lib/parse.spec.ts"], ["pkg/parse.go", "pkg/parse_test.go"],
                      ["index.js", "test.js", "benchmark.js"]):
            with self.subTest(paths=paths):
                self.assertIn("可做一个可回退的模块试点", "\n".join(report(paths)))
