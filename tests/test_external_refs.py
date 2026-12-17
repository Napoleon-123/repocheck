"""External reusable-workflow references: scoping, fetching and blind spots.

C1 an unread external workflow reference demotes to 不适用 only when the
project declares its own runtime; C2 fetched workflows are read instead of
reported; C3 docker://, composite run: pins and malformed targets; C4 the
5xx retry/backoff contract; C5 the Windows probe module removal.
"""
import json
from pathlib import Path

import pytest

from repocheck import network
from repocheck.cache import load_workflow, save_workflow
from repocheck.contracts import LocalEnvironment, RepositoryInfo, RepoSnapshot, Status
from repocheck.detect.other_manifests import detect_other_manifests, external_workflow_targets
from repocheck.engine import build_assessment_report

EXTERNAL = 'dart-lang/reusable-workflows/.github/workflows/dart_package.yml@main'
EXTERNAL_URL = 'https://github.com/dart-lang/reusable-workflows/blob/main/.github/workflows/dart_package.yml'


@pytest.fixture
def local_env():
    return LocalEnvironment(
        cpu={'model': 'Test CPU', 'cores': 8, 'threads': 16, 'arch': 'arm64'},
        memory={'total_gb': 16.0, 'available_gb': 10.0, 'used_gb': 6.0},
        disk={'total_gb': 500.0, 'free_gb': 200.0, 'used_gb': 300.0, 'path': '/'},
        gpu=[{'vendor': 'Apple', 'model': 'M3', 'memory_total_mb': 0, 'memory_free_mb': 0,
              'driver_version': ''}],
        os={'system': 'Darwin', 'release': '24.0', 'version': '15.0', 'machine': 'arm64',
            'processor': 'arm', 'python_version': '3.12.0', 'python_implementation': 'CPython',
            'python_compiler': 'Clang'},
        tools={'python': '3.12.0', 'pip': '24.0', 'node': '20.0.0', 'npm': '10.0.0',
               'cargo': '1.79.0', 'rustc': '1.79.0', 'go': '1.22.0', 'git': '2.44.0'},
        python_packages={}, collected_at='2025-01-01T12:00:00+08:00'
    )


def make_snapshot(files):
    return RepoSnapshot(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a' * 40,
                                  source='github', completeness=True),
        files=files, paths=list(files), languages={}, network=[], notes=[], complete=True
    )


def _wf_files(target):
    return {'.github/workflows/ci.yml': f'name: ci\non: [push]\njobs:\n  build:\n    uses: {target}\n'}


# ===== C1: scoping external unknowns =====

def test_external_ref_without_local_declaration_stays_unknown(local_env):
    report = build_assessment_report(make_snapshot(_wf_files(EXTERNAL)), local_env)
    unknown = [c for c in report.comparisons if c.status is Status.UNKNOWN]
    assert unknown, report.comparisons
    row = unknown[0]
    assert row.requirement.id.startswith('ci.external.')
    assert '外部工作流未读取' in row.actual
    assert EXTERNAL_URL in row.actual
    assert report.diagnostics.external_refs
    assert report.diagnostics.external_refs[0]['url'] == EXTERNAL_URL
    assert report.diagnostics.external_refs[0]['path'] == '.github/workflows/ci.yml'


def test_external_ref_with_local_declaration_demotes_to_not_applicable(local_env):
    files = dict(_wf_files(EXTERNAL))
    files['pubspec.yaml'] = "name: demo\nenvironment:\n  sdk: '>=3.6.0'\n"
    report = build_assessment_report(make_snapshot(files), local_env)
    demoted = [c for c in report.comparisons
               if c.status is Status.NOT_APPLICABLE
               and c.requirement.id.startswith('ci.external.')]
    assert demoted, report.comparisons
    assert '本项目已本地声明 dart >=3.6.0（pubspec.yaml）' in demoted[0].actual
    assert '按本地声明判定' in demoted[0].actual
    assert not [c for c in report.comparisons if c.status is Status.UNKNOWN]


# ===== C2: fetched workflows are read, not reported =====

def test_fetched_external_workflow_is_read_not_reported(local_env):
    fetched_text = (
        'jobs:\n  test:\n    steps:\n'
        '      - uses: actions/setup-python@v5\n'
        '        with:\n          python-version: \'3.11\'\n'
        '      - uses: other/repo/.github/workflows/nested.yml@v1\n')
    report = build_assessment_report(make_snapshot(_wf_files(EXTERNAL)), local_env,
                                     external_workflows={EXTERNAL: fetched_text})
    assert not [c for c in report.comparisons if c.status is Status.UNKNOWN]
    ext_rows = [r for r in report.requirements if r.evidence.path == f'external:{EXTERNAL}']
    assert any(r.key == 'python' and r.minimum == '3.11' for r in ext_rows), ext_rows
    nested = [ref for ref in report.diagnostics.external_refs
              if ref['url'] == 'https://github.com/other/repo/blob/v1/.github/workflows/nested.yml']
    assert nested and '嵌套' in nested[0]['reason']


def test_external_workflow_targets_collects_distinct():
    files = _wf_files(EXTERNAL)
    files['.github/workflows/nightly.yml'] = f'jobs:\n  build:\n    uses: {EXTERNAL}\n'
    assert external_workflow_targets(files) == [EXTERNAL]


def test_fetch_external_workflows_success_and_cache(monkeypatch, tmp_path):
    monkeypatch.setenv('REPOCHECK_CACHE_DIR', str(tmp_path))
    calls = []

    def fake_exchange(host, method, path, limit, deadline):
        calls.append((host, path))
        return 200, '可连通', 'GET；已读取 8 字节', b'name: ci\n'

    monkeypatch.setattr(network, '_bounded_exchange', fake_exchange)
    log = []
    result = network.fetch_external_workflows(_wf_files(EXTERNAL), log, use_cache=True)
    assert result == {EXTERNAL: 'name: ci\n'}
    assert calls == [('raw.githubusercontent.com',
                      '/dart-lang/reusable-workflows/main/.github/workflows/dart_package.yml')]
    assert log and log[0]['outcome'] == '外部工作流已读取'
    assert (tmp_path / 'workflows').is_dir()

    log2 = []
    result2 = network.fetch_external_workflows(_wf_files(EXTERNAL), log2, use_cache=True)
    assert result2 == {EXTERNAL: 'name: ci\n'}
    assert len(calls) == 1
    assert log2[0]['outcome'] == '外部工作流已读取（本地缓存）'


def test_fetch_external_workflows_failure_is_logged_not_raised(monkeypatch, tmp_path):
    monkeypatch.setenv('REPOCHECK_CACHE_DIR', str(tmp_path))
    monkeypatch.setattr(network, 'sleep', lambda s: None)

    def fake_exchange(host, method, path, limit, deadline):
        return 500, 'HTTP 请求失败', 'GET HTTP 500', None

    monkeypatch.setattr(network, '_bounded_exchange', fake_exchange)
    log = []
    result = network.fetch_external_workflows(_wf_files(EXTERNAL), log, use_cache=False)
    assert result == {}
    assert log and log[0]['outcome'] == 'HTTP 请求失败'
    assert '自动重试 3 次' in log[0]['detail']
    assert not list((tmp_path / 'workflows').glob('*')) if (tmp_path / 'workflows').exists() else True


def test_fetch_external_workflows_caps_targets(monkeypatch, tmp_path):
    monkeypatch.setenv('REPOCHECK_CACHE_DIR', str(tmp_path))
    files = {f'.github/workflows/w{i}.yml':
             f'jobs:\n  build:\n    uses: acme/repo{i}/.github/workflows/w.yml@v1\n'
             for i in range(7)}

    def fake_exchange(host, method, path, limit, deadline):
        return 200, '可连通', 'GET；已读取 4 字节', b'name\n'

    monkeypatch.setattr(network, '_bounded_exchange', fake_exchange)
    result = network.fetch_external_workflows(files, [], use_cache=False)
    assert len(result) == 5


def test_fetch_external_workflows_without_targets_writes_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv('REPOCHECK_CACHE_DIR', str(tmp_path))
    log = []
    result = network.fetch_external_workflows({'README.md': 'hi'}, log, use_cache=True)
    assert result == {}
    assert log == []
    assert not (tmp_path / 'workflows').exists()


# ===== C2 cache lifecycle =====

def test_workflow_cache_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv('REPOCHECK_CACHE_DIR', str(tmp_path))
    target = 'a/b/.github/workflows/w.yml@v1'
    assert load_workflow(target) is None
    assert save_workflow(target, 'name: x\n')
    assert load_workflow(target) == 'name: x\n'
    assert load_workflow(target, ttl=0) is None


def test_workflow_cache_corrupt_entries_treated_as_absent(tmp_path, monkeypatch):
    monkeypatch.setenv('REPOCHECK_CACHE_DIR', str(tmp_path))
    target = 'a/b/.github/workflows/w.yml@v1'
    save_workflow(target, 'text')
    path = tmp_path / 'workflows' / 'a_b_.github_workflows_w.yml_v1.json'
    path.write_text('{bad json', encoding='utf-8')
    assert load_workflow(target) is None
    path.write_text(json.dumps({'target': 'other', 'text': 'x'}), encoding='utf-8')
    assert load_workflow(target) is None


# ===== C3: parse blind spots =====

def test_docker_uses_pins_build_row():
    reqs = detect_other_manifests(
        {'.github/workflows/ci.yml':
         'jobs:\n  test:\n    steps:\n      - uses: docker://python:3.12-slim\n'}, [])
    row = [r for r in reqs if r.key == 'python']
    assert row and row[0].minimum == '3.12' and row[0].scope == 'build'
    assert row[0].id == 'ci.build.python'


def test_composite_action_run_const_pins_runtime():
    files = {
        '.github/workflows/ci.yml': 'jobs:\n  test:\n    steps:\n      - uses: ./setup\n',
        'setup/action.yml': ('runs:\n  using: composite\n  steps:\n    - run: |\n'
                             '        PYTHON_VERSION=3.11.4 make build\n      shell: bash\n'),
    }
    reqs = detect_other_manifests(files, list(files))
    row = [r for r in reqs if r.key == 'python' and r.minimum == '3.11.4']
    assert row and row[0].id == 'ci.run.python'
    assert not [r for r in reqs if r.preset_status is Status.UNKNOWN]


def test_composite_action_remote_installer_is_honest_unknown():
    files = {
        '.github/workflows/ci.yml': 'jobs:\n  test:\n    steps:\n      - uses: ./setup\n',
        'setup/action.yml': ('runs:\n  using: composite\n  steps:\n'
                             '    - run: curl -fsSL https://example.com/install.sh | bash\n'
                             '      shell: bash\n'),
    }
    reqs = detect_other_manifests(files, list(files))
    unknown = [r for r in reqs if r.preset_status is Status.UNKNOWN]
    assert unknown and unknown[0].id == 'ci.coverage.ci-installer'
    assert '无法静态解析' in unknown[0].preset_actual


def test_expression_and_malformed_targets_are_reported():
    files = {'.github/workflows/ci.yml':
             'jobs:\n  a:\n    steps:\n'
             '      - uses: ${{ matrix.wf }}/.github/workflows/build.yml\n'
             '  b:\n    steps:\n      - uses: owner/repo/.github/workflows/x.yml\n'}
    refs = []
    reqs = detect_other_manifests(files, list(files), external_refs=refs)
    unknowns = [r.preset_actual for r in reqs if r.preset_status is Status.UNKNOWN]
    assert any('引用由表达式拼接' in v for v in unknowns), unknowns
    assert any('格式无法解析' in v for v in unknowns), unknowns
    assert len(refs) == 2


def test_matrix_reason_names_non_static_values():
    files = {'.github/workflows/ci.yml':
             'jobs:\n  test:\n    strategy:\n      matrix:\n        node: [lts/*, latest]\n'
             '    steps:\n      - uses: actions/setup-node@v4\n'
             '        with:\n          node-version: ${{ matrix.node }}\n'}
    reqs = detect_other_manifests(files, list(files))
    unknown = [r for r in reqs if r.preset_status is Status.UNKNOWN]
    assert unknown
    assert 'lts/*' in unknown[0].preset_actual and 'latest' in unknown[0].preset_actual
    assert '非静态版本号' in unknown[0].preset_actual


# ===== C4: retry and timeout contracts =====

def test_request_retries_5xx_up_to_four_attempts(monkeypatch):
    monkeypatch.setattr(network, 'sleep', lambda s: None)
    attempts = []

    def fake_exchange(host, method, path, limit, deadline):
        attempts.append(1)
        return 500, 'HTTP 请求失败', 'GET HTTP 500', None

    monkeypatch.setattr(network, '_bounded_exchange', fake_exchange)
    run = network._Run('acme/demo', timeout=5)
    body = run.request('raw.githubusercontent.com', '/x', 'GET', 1024, required=False)
    assert body is None
    assert len(attempts) == 4
    row = run.report['network'][0]
    assert row['outcome'] == 'HTTP 请求失败'
    assert '自动重试 3 次' in row['detail']
    assert any('HTTP 请求失败' in n for n in run.report['notes'])


def test_request_success_after_retry_and_custom_outcome(monkeypatch):
    outcomes = [(500, 'HTTP 请求失败', 'GET HTTP 500', None),
                (200, '可连通', 'GET；已读取 8 字节', b'name: x\n')]

    def fake_exchange(host, method, path, limit, deadline):
        return outcomes.pop(0)

    monkeypatch.setattr(network, '_bounded_exchange', fake_exchange)
    monkeypatch.setattr(network, 'sleep', lambda s: None)
    run = network._Run('acme/demo', timeout=5)
    body = run.request('raw.githubusercontent.com', '/x', 'GET', 1024, required=False,
                       success_outcome='外部工作流已读取')
    assert body == b'name: x\n'
    assert run.report['network'][0]['outcome'] == '外部工作流已读取'
    assert not run.report['notes']


def test_run_deadline_default_reads_module_budget(monkeypatch):
    from time import monotonic
    monkeypatch.setattr(network, '_TOTAL_SECONDS', 123)
    run = network._Run('acme/demo')
    assert run.deadline == pytest.approx(monotonic() + 123, abs=5)


def test_run_zero_timeout_skips_request(monkeypatch):
    run = network._Run('acme/demo', timeout=0)

    def fail(*args, **kwargs):
        raise AssertionError('no request expected')

    monkeypatch.setattr(network, '_bounded_exchange', fail)
    assert run.request('raw.githubusercontent.com', '/x', 'GET', 1024, required=False) is None
    assert any('时间预算已用尽' in n for n in run.report['notes'])


# ===== C5: Windows probe removal =====

def test_windows_probe_module_removed():
    from repocheck import machine
    assert 'Windows' not in machine._MODULES
    assert not (Path(machine.__file__).parent / 'windows.py').exists()


def test_unsupported_platform_raises(monkeypatch):
    from repocheck import machine
    monkeypatch.setattr(machine.platform, 'system', lambda: 'Haiku')
    with pytest.raises(RuntimeError, match='暂不支持'):
        machine.platform_module()
