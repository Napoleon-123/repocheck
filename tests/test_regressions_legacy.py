"""Regression tests for the P0 fixes found in the independent review.

Each test pins one behaviour that previously failed silently while the
existing suite stayed green.
"""

import json
import re

import pytest

from dataclasses import replace

from repocheck.detect.manifests import analyze
from repocheck.engine import (
    _compare_semver, build_assessment_report, compare,
)
from repocheck.contracts import (
    AssessmentReport, ComparisonItem, Diagnostics, LocalEnvironment, Origin,
    RepoSnapshot, RepositoryInfo, Requirement, Status, Summary, ValueType,
)
from repocheck import __main__ as cli


def extract_requirements(snapshot):
    return [r for r in analyze(snapshot.files, snapshot.paths, snapshot.complete)
            if r.hardness != 'info']


def compare_item(req, local):
    dimension = 'runtime'
    if req.category == 'hardware':
        dimension = req.key if req.key in ('cpu', 'memory', 'disk', 'gpu') else 'cpu'
    elif req.category in ('package', 'dependency'):
        dimension = 'package'
    return compare(replace(req, dimension=dimension, hardness='hard', scope='run'),
                   local.to_profile())


def local_env(**kw):
    base = dict(cpu={}, memory={}, disk={}, gpu=[], os={}, tools={},
                python_packages={}, collected_at='')
    base.update(kw)
    return LocalEnvironment(**base)


def snapshot(files, complete=True, network=None):
    return RepoSnapshot(
        repository=RepositoryInfo('test/repo', 'main', 'a' * 40, 'github', complete),
        files=files, paths=list(files), languages={},
        network=network or [], notes=[], complete=complete,
    )


def report_with(items):
    return AssessmentReport(
        repository=RepositoryInfo('test/repo', 'main', 'a' * 40, 'github', True),
        local_environment=local_env(),
        requirements=[i.requirement for i in items],
        comparisons=items,
        summary=Summary(
            pass_count=sum(1 for i in items if i.status == Status.PASS),
            warn_count=sum(1 for i in items if i.status == Status.WARN),
            fail_count=sum(1 for i in items if i.status == Status.FAIL),
            unknown_count=sum(1 for i in items if i.status == Status.UNKNOWN),
            not_applicable_count=0,
            overall_status=Status.WARN,
            total_declared=len(items),
        ),
        diagnostics=Diagnostics([], [], [], False),
    )


# ===== HTML embedding =====

def test_html_has_no_unreplaced_placeholders():
    """Every template placeholder must be substituted (DIFF_TEXT_JSON regression)."""
    item = compare_item(
        Requirement('runtime.python', 'runtime', 'python', '>=3.10', None,
                    ValueType.PYTHON_VERSION, None, Origin.DECLARED, 'pyproject.toml'),
        local_env(os={'python_version': '3.12.0'}),
    )
    html = cli.render_report(report_with([item]), 'html')
    for placeholder in ('{ASSESSMENT_JSON}', '{LOCAL_ENV_JSON}', '{DIFF_TEXT_JSON}',
                        '{SECTIONS_JSON}', '{VERSION}', '{BLOCKS}'):
        assert placeholder not in html


def test_html_diff_text_matches_text_export():
    """The diff modal content must equal the --export-diff text."""
    item = compare_item(
        Requirement('runtime.python', 'runtime', 'python', '>=3.10', None,
                    ValueType.PYTHON_VERSION, None, Origin.DECLARED, 'pyproject.toml'),
        local_env(os={'python_version': '3.12.0'}),
    )
    report = report_with([item])
    html = cli.render_report(report, 'html')
    embedded = re.search(r'window\.diffReportText = "(.*?)";\n', html, re.S)
    assert embedded
    decoded = json.loads('"' + embedded.group(1) + '"')
    assert decoded == cli.diff_report_from_assessment(report)


def test_html_script_injection_cannot_close_script_tag():
    """A hostile value must round-trip as data, never as markup."""
    payload = '</script><script>window.__XSS__=1</script>'
    req = Requirement('pkg.evil', 'package', 'evil', '>=1.0', None,
                      ValueType.SEMVER, None, Origin.DECLARED, payload)
    item = ComparisonItem(req, payload, Status.PASS, Status.PASS, Status.PASS, payload, payload)
    html = cli.render_report(report_with([item]), 'html')
    assert html.count('<script>') == 1
    assert html.count('</script>') == 1
    assert '</script><script>window.__XSS__=1' not in html


# ===== CLI diff path =====

def test_export_diff_uses_assessment_report(tmp_path, monkeypatch):
    """--export-diff must not crash and must agree with the JSON summary."""
    monkeypatch.setattr(cli, 'fetch_repo', lambda repo, **kwargs: {
        'repo': 'test/repo', 'sha': 'a' * 40, 'default_branch': 'main',
        'languages': {'Python': 1},
        'files': {'pyproject.toml': '[project]\nrequires-python = ">=3.10"\ndependencies = []'},
        'paths': ['pyproject.toml'], 'network': [], 'notes': [], 'complete': True,
    })
    monkeypatch.setattr(cli, 'collect_local_environment', lambda *args, **kwargs: {
        'cpu': {'model': 'Test CPU', 'cores': 10, 'threads': 10, 'arch': 'arm64'},
        'memory': {'total_gb': 32.0, 'available_gb': 10.0, 'used_gb': 22.0},
        'disk': {'total_gb': 1000.0, 'free_gb': 500.0, 'used_gb': 500.0},
        'gpu': [], 'os': {'system': 'Darwin', 'release': '25', 'python_version': '3.12.0'},
        'tools': {}, 'python_packages': {}, 'collected_at': '',
    })
    json_path = tmp_path / 'r.json'
    csv_path = tmp_path / 'r.csv'
    diff_path = tmp_path / 'r.txt'
    cli.main(['test/repo', '--export-json', str(json_path),
              '--export-csv', str(csv_path), '--export-diff', str(diff_path)])

    summary = json.loads(json_path.read_text(encoding='utf-8'))['summary']
    total = (summary['pass_count'] + summary['warn_count']
             + summary['fail_count'] + summary['unknown_count'])
    csv_rows = sum(1 for line in csv_path.read_text(encoding='utf-8').splitlines()
                   if line.startswith('逐项对照'))
    diff_total = int(re.search(r'总计检查项: (\d+)', diff_path.read_text(encoding='utf-8')).group(1))
    assert total == csv_rows == diff_total == summary['total_declared']


# ===== Semver ranges =====

@pytest.mark.parametrize('spec,actual,expected', [
    ('^18.0.0', '19.0.0', Status.FAIL),
    ('^18.0.0', '18.5.0', Status.PASS),
    ('>=18 <19', '25.0.0', Status.FAIL),
    ('18 - 20', '19.0.0', Status.UNKNOWN),
    ('18.x || >=20', '25.0.0', Status.PASS),
    ('18.x || >=20', '17.0.0', Status.FAIL),
    ('^20.19.0 || ^22.12.0 || >=23', '26.13.1', Status.PASS),
    ('^20.19.0 || ^22.12.0 || >=23', '22.12.5', Status.PASS),
    ('^20.19.0 || ^22.12.0 || >=23', '20.18.0', Status.FAIL),
    ('18', '20.0.0', Status.PASS),
    ('18', '16.0.0', Status.FAIL),
    ('1.70', '1.75.0', Status.PASS),
    ('1.70', '1.60.0', Status.FAIL),
])
def test_semver_ranges(spec, actual, expected):
    assert _compare_semver(spec, actual) == expected


def test_npm_complex_range_is_evaluated_not_guessed():
    """`||` has defined npm semantics: evaluate it, do not refuse it.

    This used to be reported as UNKNOWN, which hid a real pass behind a
    parser limitation (see chrome-devtools-mcp engines.node).
    """
    req = Requirement('tool.node', 'tool', 'node', '18.x || >=20', None,
                      ValueType.SEMVER, None, Origin.DECLARED, 'package.json')
    assert compare_item(req, local_env(tools={'node': '25.0.0'})).status == Status.PASS
    gap = compare_item(req, local_env(tools={'node': '17.0.0'}))
    assert gap.status == Status.FAIL and gap.hard_gap


def test_unsupported_range_names_the_syntax_not_missing_data():
    """An unevaluable range must say so; it must not blame absent machine data."""
    req = Requirement('tool.node', 'tool', 'node', '18 - 20', None,
                      ValueType.SEMVER, None, Origin.DECLARED, 'package.json')
    item = compare_item(req, local_env(tools={'node': '19.0.0'}))
    assert item.status == Status.UNKNOWN
    assert '写法不受支持' in item.reason
    assert '缺少' not in item.reason


# ===== Summary / denominator =====

def test_inferred_requirements_do_not_enter_pass_rate():
    snap = snapshot({'pyproject.toml': (
        '[project]\nrequires-python = ">=3.10"\n'
        'dependencies = ["requests>=2.31"]\n'
        '[project.optional-dependencies]\ndev = ["pytest>=7.0"]'
    )})
    report = build_assessment_report(
        snap, local_env(os={'python_version': '3.12.0'},
                        python_packages={'requests': '2.31.0', 'pytest': '8.0'}))
    counted = (report.summary.pass_count + report.summary.warn_count
               + report.summary.fail_count + report.summary.unknown_count)
    assert counted == report.summary.total_declared == len(report.comparisons)
    assert not any(c.requirement.origin == Origin.INFERRED for c in report.comparisons)


def test_missing_actual_is_unknown_not_pass():
    req = Requirement('hw.memory', 'hardware', 'memory', '16', None,
                      ValueType.NUMBER, 'gb', Origin.DECLARED, 'README')
    item = compare_item(req, local_env(memory={}))
    assert item.status == Status.UNKNOWN


def test_hardware_actual_is_readable():
    req = Requirement('hw.cpu', 'hardware', 'cpu', '8', None,
                      ValueType.NUMBER, 'core', Origin.DECLARED, 'README')
    item = compare_item(req, local_env(cpu={'model': 'Test', 'cores': 8, 'threads': 16}))
    assert "{" not in item.actual
    assert '8' in item.actual and '16' in item.actual


# ===== Partial API failure =====

def test_partial_network_failure_cannot_report_pass():
    snap = snapshot(
        {'pyproject.toml': '[project]\nrequires-python = ">=3.10"\ndependencies = []'},
        complete=True,
        network=[{'target': 'https://api.github.com/x', 'status': 403,
                  'outcome': 'denied', 'detail': 'HTTP 403'}],
    )
    report = build_assessment_report(snap, local_env(os={'python_version': '3.12.0'}))
    assert report.summary.overall_status != Status.PASS
    assert report.summary.overall_status == Status.UNKNOWN
    assert report.diagnostics.network_errors


# ===== Terminal / text output =====

def test_terminal_summary_counts_add_up_and_use_chinese_status():
    cpu = compare_item(
        Requirement('hw.cpu', 'hardware', 'cpu', '8', '16',
                    ValueType.NUMBER, 'core', Origin.DECLARED, 'README'),
        local_env(cpu={'cores': 8}),
    )
    py = compare_item(
        Requirement('runtime.python', 'runtime', 'python', '>=3.10', None,
                    ValueType.PYTHON_VERSION, None, Origin.DECLARED, 'pyproject.toml'),
        local_env(os={'python_version': '3.12.0'}),
    )
    report = report_with([cpu, py])
    sections = cli.assessment_report_to_sections(report)
    summary = dict(sections[0].rows)
    assert int(summary['总检查项']) == 2
    assert summary['已满足'] == '1' and summary['推荐未达'] == '1'
    assert '总体结论' in summary
    statuses = [row[3] for s in sections[1:] for row in s.rows]
    assert statuses == ['推荐未达', '已满足']
    assert all(s in ('已满足', '推荐未达', '不满足', '无法判断', '不适用') for s in statuses)


# ===== Offline fixture mode =====

def _fake_local_env(*args, **kwargs):
    return {
        'cpu': {'model': 'Test CPU', 'cores': 10, 'threads': 10, 'arch': 'arm64'},
        'memory': {'total_gb': 32.0, 'available_gb': 10.0, 'used_gb': 22.0},
        'disk': {'total_gb': 1000.0, 'free_gb': 500.0, 'used_gb': 500.0},
        'gpu': [], 'os': {'system': 'Darwin', 'release': '25', 'python_version': '3.12.0'},
        'tools': {}, 'python_packages': {}, 'collected_at': '',
    }


def test_fixture_snapshot_reads_manifests_and_skips_binaries(tmp_path):
    from repocheck.fixture import snapshot_from_fixture

    (tmp_path / 'pyproject.toml').write_text(
        '[project]\nrequires-python = ">=3.10"\ndependencies = []', encoding='utf-8')
    (tmp_path / '.git').mkdir()
    (tmp_path / 'node_modules').mkdir()
    (tmp_path / 'blob.bin').write_bytes(b'\x00\x01\x02')
    snap = snapshot_from_fixture(tmp_path)

    assert 'pyproject.toml' in snap.files
    assert snap.repository.source == 'fixture'
    assert snap.complete is True
    assert snap.network == []
    assert all(not p.startswith(('.git/', 'node_modules/')) for p in snap.paths)
    assert 'blob.bin' not in snap.files


def test_fixture_mode_never_calls_network(tmp_path, monkeypatch):
    """--fixture must work even if every network entry point raises."""
    fixture = tmp_path / 'repo'
    fixture.mkdir()
    (fixture / 'pyproject.toml').write_text(
        '[project]\nrequires-python = ">=3.10"\ndependencies = []', encoding='utf-8')

    def boom(*args, **kwargs):
        raise AssertionError('fixture mode must not call fetch_repo')

    monkeypatch.setattr(cli, 'fetch_repo', boom)
    monkeypatch.setattr(cli, 'collect_local_environment', _fake_local_env)

    json_path = tmp_path / 'r.json'
    csv_path = tmp_path / 'r.csv'
    diff_path = tmp_path / 'r.txt'
    html_path = tmp_path / 'r.html'
    cli.main(['--fixture', str(fixture),
              '--export-json', str(json_path), '--export-csv', str(csv_path),
              '--export-diff', str(diff_path), '--html', str(html_path)])

    data = json.loads(json_path.read_text(encoding='utf-8'))
    assert data['repository']['source'] == 'fixture'
    assert data['diagnostics']['network_errors'] == []
    assert data['summary']['total_declared'] >= 1
    assert html_path.exists() and '{ASSESSMENT_JSON}' not in html_path.read_text(encoding='utf-8')
    assert '总计检查项' in diff_path.read_text(encoding='utf-8')


def test_conditional_dependency_marker_is_skipped():
    """`; python_version<'3.11'` deps must not fail on newer interpreters."""
    snap = snapshot({'pyproject.toml': (
        '[project]\nrequires-python = ">=3.10"\n'
        'dependencies = ["packaging>=23.0", "tomllib>=1.0.0; python_version<\'3.11\'"]'
    )})
    report = build_assessment_report(
        snap, local_env(os={'python_version': '3.12.0'},
                        python_packages={'packaging': '24.1'}))
    keys = [c.requirement.key for c in report.comparisons]
    assert keys == ['python']
    assert not any(c.requirement.key == 'packaging' for c in report.comparisons)
    assert report.summary.fail_count == 0


def test_cargo_workspace_inheritance_does_not_crash_or_drop_requirement():
    """`rust-version.workspace = true` parses as a table; the workspace root supplies the value."""
    snap = snapshot({
        'Cargo.toml': '[workspace]\nmembers = ["crates/core"]\n[workspace.package]\nrust-version = "1.75"',
        'crates/core/Cargo.toml': '[package]\nname = "core"\nrust-version.workspace = true',
    })
    reqs = extract_requirements(snap)
    rustc = [r for r in reqs if r.key == 'rustc']
    assert len(rustc) == 1
    assert rustc[0].minimum == '1.75'
    report = build_assessment_report(snap, local_env(tools={'rustc': '1.80.0'}))
    rustc_items = [c for c in report.comparisons if c.requirement.key == 'rustc']
    assert rustc_items and rustc_items[0].status is Status.PASS
