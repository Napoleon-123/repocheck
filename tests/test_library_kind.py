"""A library is consumed, not run: a missing runtime is a warning, with a reason."""
from repocheck.contracts import (
    RepoSnapshot, RepositoryInfo, Status, make_machine,
)
from repocheck.engine import build_assessment_report


def machine(tools=None):
    return make_machine(
        cpu={}, memory={}, disk={}, gpu=[],
        os={'system': 'Darwin', 'python_version': '3.12.0'},
        tools=tools or {}, python_packages={}, collected_at='')


def snapshot(files):
    return RepoSnapshot(
        repository=RepositoryInfo('test/repo', 'main', 'a' * 40, 'github', True),
        files=files, paths=list(files), languages={}, network=[], notes=[], complete=True)


def test_library_missing_runtime_is_fail():
    """Owner rule: any declared toolchain that is absent is a hard gap, library or not."""
    report = build_assessment_report(
        snapshot({'deno.json': '{}', 'lib/mod.ts': 'export const x = 1;\n'}),
        machine({'python': '3.12.0'}))
    assert report.project_kind == 'library'
    deno = [c for c in report.comparisons if c.requirement.key == 'deno']
    assert deno and deno[0].status is Status.FAIL
    assert '缺少工具链 deno' in deno[0].reason
    assert report.summary.overall_status is Status.FAIL
    assert report.summary.fail_count == 1


def test_cli_missing_runtime_stays_fail():
    """The same missing runtime is still a hard gap when the project is an app."""
    report = build_assessment_report(
        snapshot({'deno.json': '{}', 'src/bin/main.ts': 'console.log(1);\n'}),
        machine({'python': '3.12.0'}))
    assert report.project_kind == 'cli'
    deno = [c for c in report.comparisons if c.requirement.key == 'deno']
    assert deno and deno[0].status is Status.FAIL
    assert report.summary.overall_status is Status.FAIL


def test_nested_node_engines_in_a_cpp_project_are_still_a_hard_gap():
    """A missing Node is a missing toolchain, wherever the pin was declared."""
    report = build_assessment_report(
        snapshot({'llama.cpp': 'int main() {}\n',
                  'ui/lib/demo/package.json': '{"engines": {"node": ">=99"}}'}),
        machine({'python': '3.12.0'}))
    assert report.project_kind == 'llm_inference'
    node = [c for c in report.comparisons if c.requirement.key == 'node'][0]
    assert node.requirement.hardness == 'recommended'
    assert node.status is Status.FAIL
    assert '非 Node 主项目' in node.requirement.evidence.quote


def test_root_node_engines_in_a_node_cli_stays_hard():
    report = build_assessment_report(
        snapshot({'package.json': '{"engines": {"node": ">=99"}}',
                  'src/bin/main.ts': 'console.log(1);\n'}),
        machine({'python': '3.12.0'}))
    assert report.project_kind == 'cli'
    node = [c for c in report.comparisons if c.requirement.key == 'node'][0]
    assert node.status is Status.FAIL
    assert report.summary.overall_status is Status.FAIL
