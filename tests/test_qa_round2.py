"""Regression tests for the second QA round (P0/P1/P2 fixes).

Each test pins one behaviour that previously produced a wrong or misleading
verdict while the existing suite stayed green.
"""

import json

import pytest

from dataclasses import replace

from repocheck import __main__ as cli
from repocheck.detect.manifests import analyze
from repocheck.engine import (
    build_assessment_report, collect_to_install, compare,
)
from repocheck.contracts import (
    LocalEnvironment, Origin, RepoSnapshot, RepositoryInfo,
    Requirement, Status, ValueType, make_machine,
)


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


def env_dict(*args, **kwargs):
    return {
        'cpu': {'model': 'Test CPU', 'cores': 10, 'threads': 10, 'arch': 'arm64'},
        'memory': {'total_gb': 32.0, 'available_gb': 10.0, 'used_gb': 22.0},
        'disk': {'total_gb': 1000.0, 'free_gb': 500.0, 'used_gb': 500.0},
        'gpu': [], 'os': {'system': 'Darwin', 'release': '25', 'python_version': '3.12.0'},
        'tools': {}, 'python_packages': {'requests': '2.32.3'}, 'collected_at': '',
    }


# ===== P0: silence is not success =====

def test_no_requirements_is_unknown_not_pass():
    report = build_assessment_report(snapshot({}), local_env())
    assert report.summary.total_declared == 0
    assert report.summary.overall_status == Status.UNKNOWN


def test_unparsable_manifest_is_unknown_not_pass():
    report = build_assessment_report(
        snapshot({'pyproject.toml': '[project\nname = broken'}),
        local_env(os={'python_version': '3.12.0'}))
    assert report.summary.overall_status == Status.UNKNOWN


# ===== P0: third-party dependency declarations must not vanish =====

def test_npm_dependencies_are_listed_as_pending():
    files = {'package.json': json.dumps({
        'name': 'x', 'dependencies': {'react': '^18.2.0'},
        'devDependencies': {'jest': '^29.0.0'},
    })}
    reqs = extract_requirements(snapshot(files))
    npm = [r for r in reqs if r.dimension == 'package' and r.ecosystem == 'npm']
    assert {r.key for r in npm} == {'react', 'jest'}
    report = build_assessment_report(snapshot(files), local_env())
    assert {item['name'] for item in report.to_install} == {'react', 'jest'}
    assert not any(c.requirement.dimension == 'package' for c in report.comparisons)
    assert report.summary.to_install_count == 2


def test_cargo_and_go_dependencies_are_listed():
    files = {
        'Cargo.toml': '[package]\nname = "x"\n[dependencies]\nserde = "1"',
        'go.mod': 'module example.com/x\ngo 1.21\nrequire (\n  github.com/gin-gonic/gin v1.9.1\n)',
    }
    keys = {r.key for r in extract_requirements(snapshot(files))
            if r.dimension == 'package'}
    assert keys == {'serde', 'github.com/gin-gonic/gin'}


# ===== P1: PEP 440 specifiers =====

@pytest.mark.parametrize('spec,actual,expected', [
    ('==2.2.2', '2.2.2', Status.PASS),
    ('==2.2.0', '2.2.2', Status.FAIL),
    ('!=3.0.3', '3.0.3', Status.FAIL),
    ('~=8.0', '7.4.4', Status.FAIL),
    ('>=2.0,<3', '2.4.2', Status.PASS),
    ('>=2.0,<3', '3.0.0', Status.FAIL),
    ('', '2.32.3', Status.PASS),
    ('==1.0', '未安装', Status.FAIL),
])
def test_python_package_specifiers(spec, actual, expected):
    req = Requirement('pkg.x', 'package', 'x', spec, None,
                      ValueType.SEMVER, None, Origin.DECLARED, 'requirements.txt',
                      dimension='package', ecosystem='pip')
    packages = {} if actual == '未安装' else {'x': actual}
    machine = make_machine(packages={'pip': packages})
    pending, conflicts = collect_to_install([req], machine)
    if expected is Status.PASS:
        assert conflicts == [] and pending == []
    else:
        assert (len(conflicts) == 1 and conflicts[0].status is Status.WARN) or pending


def test_unknown_difference_does_not_claim_failure():
    req = Requirement('pkg.x', 'package', 'x', '>=1', None,
                      ValueType.SEMVER, None, Origin.DECLARED, 'requirements.txt',
                      dimension='package', ecosystem='pip')
    pending, conflicts = collect_to_install([req], make_machine(packages={'pip': {}}))
    assert pending and not conflicts
    tool = Requirement('tool.node', 'tool', 'node', '18 - 20', None,
                       ValueType.SEMVER, None, Origin.DECLARED, 'package.json')
    unknown = compare_item(tool, local_env(tools={'node': '25.0.0'}))
    assert unknown.status == Status.UNKNOWN
    assert '不满足' not in unknown.difference


# ===== P1: terminal must show why nothing was compared =====

def test_terminal_shows_collection_notes():
    snap = snapshot({'pyproject.toml': '[project]\nrequires-python = ">=3.10"\ndependencies = []'},
                    network=[{'target': 'https://api.github.com/x', 'status': 403,
                              'outcome': '请求限流', 'detail': 'GET HTTP 403'}])
    report = build_assessment_report(snap, local_env(os={'python_version': '3.12.0'}))
    titles = [s.title for s in cli.assessment_report_to_sections(report)]
    assert '采集说明' in titles


# ===== P1: --json must not swallow --html =====

def test_json_and_html_can_be_combined(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, 'fetch_repo', lambda repo: (_ for _ in ()).throw(
        AssertionError('fixture mode must not fetch')))
    monkeypatch.setattr(cli, 'collect_local_environment', env_dict)
    fixture = tmp_path / 'repo'
    fixture.mkdir()
    (fixture / 'pyproject.toml').write_text(
        '[project]\nrequires-python = ">=3.10"\ndependencies = []', encoding='utf-8')
    html = tmp_path / 'r.html'
    cli.main(['--fixture', str(fixture), '--json', '--html', str(html)])
    assert html.is_file() and html.stat().st_size > 0


# ===== P1: --strict exit codes =====

def test_strict_exit_codes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, 'collect_local_environment', env_dict)
    fixture = tmp_path / 'repo'
    fixture.mkdir()

    (fixture / 'pyproject.toml').write_text(
        '[project]\nrequires-python = ">=3.10"\ndependencies = []', encoding='utf-8')
    assert cli.main(['--fixture', str(fixture), '--strict']) == 0

    (fixture / 'pyproject.toml').write_text(
        '[project]\nrequires-python = ">=99"\ndependencies = []', encoding='utf-8')
    assert cli.main(['--fixture', str(fixture), '--strict']) == 1

    empty = tmp_path / 'empty'
    empty.mkdir()
    assert cli.main(['--fixture', str(empty), '--strict']) == 3
    capsys.readouterr()


def test_default_exit_code_stays_zero_for_desktop(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, 'collect_local_environment', env_dict)
    fixture = tmp_path / 'repo'
    fixture.mkdir()
    (fixture / 'pyproject.toml').write_text(
        '[project]\nrequires-python = ">=99"\ndependencies = []', encoding='utf-8')
    assert cli.main(['--fixture', str(fixture)]) == 0
    out = capsys.readouterr().out
    assert '运行要求评估 | 不满足' in out


# ===== P2: exports never overwrite, CSV stays inert =====

def test_exports_refuse_to_overwrite(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, 'collect_local_environment', env_dict)
    fixture = tmp_path / 'repo'
    fixture.mkdir()
    (fixture / 'pyproject.toml').write_text(
        '[project]\nrequires-python = ">=3.10"\ndependencies = []', encoding='utf-8')
    target = tmp_path / 'r.csv'
    target.write_text('OLD', encoding='utf-8')
    with pytest.raises(SystemExit) as exc:
        cli.main(['--fixture', str(fixture), '--export-csv', str(target)])
    assert exc.value.code == 2
    assert target.read_text(encoding='utf-8') == 'OLD'
    capsys.readouterr()


def test_csv_formula_injection_is_neutralised():
    from repocheck.contracts import AssessmentReport, Diagnostics, Summary
    req = Requirement('tool.cmd', 'tool', '=cmd|calc', '>=1', None,
                      ValueType.SEMVER, None, Origin.DECLARED, 'package.json')
    item = compare(req, local_env(tools={'=cmd|calc': '1.0'}).to_profile())
    report = AssessmentReport(
        repository=RepositoryInfo('test/repo', 'main', 'a' * 40, 'github', True),
        local_environment=local_env(), requirements=[req], comparisons=[item],
        summary=Summary(1, 0, 0, 0, 0, Status.PASS, 1),
        diagnostics=Diagnostics([], [], [], False),
    )
    csv_text = cli.csv_report_from_assessment(report)
    field = csv_text.splitlines()[1].split(',')[1]
    assert field == "'=cmd|calc"


# ===== P2: fixture ignores workspace temp dirs =====

def test_fixture_skips_dot_tmp(tmp_path):
    from repocheck.fixture import snapshot_from_fixture
    (tmp_path / '.tmp').mkdir()
    (tmp_path / '.tmp' / 'pyproject.toml').write_text(
        '[project]\ndependencies = ["noise>=1"]', encoding='utf-8')
    (tmp_path / 'pyproject.toml').write_text(
        '[project]\nrequires-python = ">=3.10"', encoding='utf-8')
    snap = snapshot_from_fixture(tmp_path)
    assert '.tmp/pyproject.toml' not in snap.files

# ===== P1: evidence sections survive the unified renderer =====

def test_network_languages_and_migration_are_rendered():
    snap = RepoSnapshot(
        repository=RepositoryInfo('test/repo', 'main', 'a' * 40, 'github', True),
        files={'app.py': 'print(1)'}, paths=['app.py', 'tests/test_app.py'],
        languages={'Python': 1000, 'Shell': 10},
        network=[{'target': 'https://api.github.com/test/repo', 'at': '2026-12-09T10:00:00+08:00',
                  'ms': 120, 'status': 200, 'outcome': '可连通', 'detail': 'GET HTTP 200'}],
        notes=[], complete=True,
    )
    report = build_assessment_report(snap, local_env(os={'python_version': '3.12.0'}))
    titles = [s.title for s in cli.assessment_report_to_sections(report)]
    assert '本次网络实测' in titles
    assert any(t.startswith('语言分布') for t in titles)
    assert any(t.startswith('迁移预评估') for t in titles)

    data = cli.report_to_dict(report)
    assert data['network'][0]['status'] == 200
    assert data['languages']['Python'] == 1000
    assert data['migration'] and '目标项目' in data['migration'][0]


def test_empty_reason_explains_manifest_without_requirements():
    snap = RepoSnapshot(
        repository=RepositoryInfo('test/repo', 'main', 'a' * 40, 'github', True),
        files={'package.json': '{}'},
        paths=['package.json'], languages={'JavaScript': 10}, network=[], notes=[], complete=True,
    )
    report = build_assessment_report(snap, local_env())
    assert report.summary.overall_status == Status.UNKNOWN
    assert 'package.json' in report.empty_reason
    assert '不代表项目有问题' in report.empty_reason
    assert cli.report_to_dict(report)['empty_reason'] == report.empty_reason


def test_empty_reason_mentions_missing_manifests():
    report = build_assessment_report(snapshot({'README.md': '# x'}), local_env())
    assert '未识别到受支持的清单' in report.empty_reason


# ===== Network resilience / actionable empty state =====

def test_transient_tls_failure_is_retried_once(monkeypatch):
    from repocheck import network
    calls = []

    def fake(host, method, path, limit, deadline):
        calls.append(host)
        if len(calls) == 1:
            return None, '安全连接失败', 'TLS: EOF occurred', None
        return 200, '可连通', 'GET；已读取 2 字节', b'{}'

    monkeypatch.setattr(network, '_bounded_exchange', fake)
    run = network._Run('a/b')
    body = run.request('api.github.com', '/repos/a/b', 'GET', 1024, required=True)
    assert body == b'{}'
    assert len(calls) == 2
    entry = run.report['network'][-1]
    assert entry['status'] == 200 and '自动重试' in entry['detail']


def test_rate_limit_gets_actionable_reason():
    snap = RepoSnapshot(
        repository=RepositoryInfo('a/b', 'main', None, 'github', False),
        files={}, paths=[], languages={},
        network=[{'target': 'https://api.github.com/repos/a/b', 'status': 403,
                  'outcome': '请求限流', 'detail': 'GET HTTP 403'}],
        notes=['https://api.github.com/repos/a/b：请求限流；GET HTTP 403'],
        complete=False,
    )
    report = build_assessment_report(snap, local_env())
    assert '限流' in report.empty_reason
    assert '60' in report.empty_reason


def test_tls_failure_reason_is_plain_language():
    snap = RepoSnapshot(
        repository=RepositoryInfo('a/b', 'main', None, 'github', False),
        files={}, paths=[], languages={},
        network=[{'target': 'https://api.github.com/repos/a/b', 'status': None,
                  'outcome': '安全连接失败', 'detail': 'TLS: EOF'}],
        notes=['https://api.github.com/repos/a/b：安全连接失败；TLS: EOF'],
        complete=False,
    )
    report = build_assessment_report(snap, local_env())
    assert 'TLS' in report.empty_reason
    assert '采集说明' in report.empty_reason


def test_fixture_ignores_example_and_test_manifests(tmp_path):
    from repocheck.fixture import snapshot_from_fixture
    (tmp_path / 'pyproject.toml').write_text(
        '[project]\nrequires-python = ">=3.10"', encoding='utf-8')
    for folder in ('examples/celery', 'tests/fixture', 'docs'):
        target = tmp_path / folder
        target.mkdir(parents=True)
        (target / 'requirements.txt').write_text('celery==5.1.1\n', encoding='utf-8')
    snap = snapshot_from_fixture(tmp_path)
    assert 'pyproject.toml' in snap.files
    assert not [p for p in snap.files if p.startswith(('examples/', 'tests/', 'docs/'))]
