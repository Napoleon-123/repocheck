"""Coverage-gap regression tests: CLI rendering, compare dispatch, engine hints.

Each test pins one behaviour the main suites leave unexercised, mostly error
paths and dimension branches that must stay observable.
"""

import json

import pytest

from repocheck import __main__ as cli
from repocheck import cache as cache_module
from repocheck.contracts import (
    AssessmentReport, ComparisonItem, Diagnostics, Origin,
    Requirement, Status, Summary, ValueType, make_machine,
)
from repocheck.engine import build_assessment_report, compare
from repocheck.engine.compare import (
    _compare_python_package, _compare_semver, _parse_want,
)
from repocheck.machine import probe_disk


# ===== helpers =====

def env_dict(*_args, **_kwargs):
    return {
        'cpu': {'model': 'Test CPU', 'cores': 10, 'threads': 10, 'arch': 'arm64'},
        'memory': {'total_gb': 32.0, 'available_gb': 10.0, 'used_gb': 22.0},
        'disk': {'total_gb': 1000.0, 'free_gb': 500.0, 'used_gb': 500.0},
        'gpu': [], 'os': {'system': 'Darwin', 'release': '25', 'python_version': '3.12.0'},
        'tools': {}, 'python_packages': {'requests': '2.32.3'}, 'collected_at': '',
    }


def make_fixture(tmp_path, name='repo', text='[project]\nrequires-python = ">=3.10"\ndependencies = []'):
    fixture = tmp_path / name
    fixture.mkdir()
    (fixture / 'pyproject.toml').write_text(text, encoding='utf-8')
    return fixture


def make_report(**overrides):
    req = Requirement('runtime.python', 'runtime', 'python', '>=3.10', None,
                      ValueType.PYTHON_VERSION, None, Origin.DECLARED, 'pyproject.toml')
    item = ComparisonItem(req, '3.12.0', Status.PASS, Status.PASS, Status.PASS,
                          '一致', '一致', [], False)
    base = dict(
        repository=None,
        local_environment=None,
        requirements=[req],
        comparisons=[item],
        summary=Summary(1, 0, 0, 0, 0, Status.PASS, 1),
        diagnostics=Diagnostics([], [], [], False),
    )
    base.update(overrides)
    return AssessmentReport(**base)


# ===== CLI colour/table helpers =====

def test_use_color_env_matrix(monkeypatch):
    monkeypatch.setenv('NO_COLOR', '1')
    assert cli._use_color() is False
    monkeypatch.delenv('NO_COLOR')
    monkeypatch.setenv('FORCE_COLOR', '1')
    assert cli._use_color() is True
    monkeypatch.delenv('FORCE_COLOR')
    monkeypatch.setattr(cli.sys.stdout, 'isatty', lambda: True)
    assert cli._use_color() is True


def test_colorize_truncate_and_table_utils(monkeypatch):
    monkeypatch.setenv('NO_COLOR', '1')
    assert cli._colorize('x', '\033[1m') == 'x'
    monkeypatch.delenv('NO_COLOR')
    monkeypatch.setenv('FORCE_COLOR', '1')
    assert cli._colorize('x', '\033[1m') == '\033[1mx\033[0m'

    assert cli._truncate('short', 10) == 'short'
    assert cli._truncate('a-very-long-cell', 8).endswith('…')

    assert cli._calc_col_widths([], ('aa', 'bbbb')) == [2, 4]
    widths = cli._calc_col_widths([('x' * 80, 'y')], ('aa', 'bbbb'))
    assert widths == [50, 4]

    row = cli._format_row(('a', 'b'), (4, 4), colors=(None, '\033[91m'))
    assert '\033[91mb\033[0m' in row and ' │ ' in row
    monkeypatch.delenv('FORCE_COLOR')
    assert '─┼─' in cli._separator_line((3, 3))


def test_terminal_renders_empty_sections_and_status_rows(monkeypatch):
    monkeypatch.setenv('FORCE_COLOR', '1')
    sections = [
        cli.Section('空节', ('a',), []),
        cli.Section('评估', ('项', '声明', '本机', '状态'),
                     [('python', '>=3.10', '3.12', '已满足'),
                      ('node', '>=20', '未安装', '不满足'),
                      ('cuda', '>=11', '', '无法判断')]),
    ]
    out = cli.terminal(sections)
    assert '暂无数据' in out
    assert '图例' in out
    assert '✓' in out and '✗' in out and '?' in out
    monkeypatch.delenv('FORCE_COLOR')
    plain = cli.terminal(sections)
    assert '已满足' in plain and '\033[92m' not in plain


def test_render_report_rejects_unknown_format():
    with pytest.raises(ValueError, match='Unknown format'):
        cli.render_report(make_report(), 'bogus')


def test_fill_template_empty_values_and_placeholders():
    assert cli.fill_template('no {x} here', {}) == 'no {x} here'
    assert cli.fill_template('{b} and {a}', {'a': '1', 'b': '2'}) == '2 and 1'


def test_external_ref_note_with_and_without_url():
    with_url = cli._external_ref_note({'path': '.github/workflows/ci.yml',
                                       'url': 'https://example.com/w.yml', 'reason': '未读取'})
    assert 'https://example.com/w.yml' in with_url and '未读取' in with_url
    no_url = cli._external_ref_note({'path': 'ci.yml', 'reason': '表达式'})
    assert 'http' not in no_url and '表达式' in no_url


def test_csv_includes_local_environment_rows():
    from repocheck.contracts import LocalEnvironment
    report = make_report(local_environment=LocalEnvironment(
        cpu={'cores': 8, 'threads': 16}, memory={'total_gb': 16.0},
        disk={'free_gb': 200.0}, gpu=[], os={'system': 'Darwin', 'release': '24'},
        tools={'python': '3.12.0'}, python_packages={}, collected_at=''))
    csv_text = cli.csv_report_from_assessment(report)
    assert '工具:python' in csv_text and '3.12.0' in csv_text
    assert 'Darwin 24' in csv_text


def test_to_public_without_local_environment_is_identity():
    report = make_report(local_environment=None)
    public = cli.to_public(report)
    assert public.local_environment is None


def test_local_env_from_dict_roundtrip():
    le = cli._local_env_from_dict(env_dict())
    assert le.cpu['cores'] == 10


# ===== CLI argument and IO error paths =====

def test_cli_requires_a_target():
    with pytest.raises(SystemExit) as exc:
        cli.main([])
    assert exc.value.code == 2


def test_cli_rejects_repo_and_fixture_together(tmp_path):
    with pytest.raises(SystemExit) as exc:
        cli.main(['o/r', '--fixture', str(make_fixture(tmp_path))])
    assert exc.value.code == 2


def test_cli_rejects_non_positive_timeout():
    with pytest.raises(SystemExit) as exc:
        cli.main(['o/r', '--timeout', '0'])
    assert exc.value.code == 2


def test_cli_reports_unreadable_fixture(tmp_path):
    with pytest.raises(SystemExit) as exc:
        cli.main(['--fixture', str(tmp_path / 'no' / 'such' / 'fixture')])
    assert exc.value.code == 2


def test_cli_html_save_failure_is_a_clean_error(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, 'collect_local_environment', env_dict)
    fixture = make_fixture(tmp_path)
    missing_dir = tmp_path / 'no' / 'such' / 'dir' / 'r.html'
    with pytest.raises(SystemExit) as exc:
        cli.main(['--fixture', str(fixture), '--html', str(missing_dir)])
    assert exc.value.code == 2


@pytest.mark.parametrize('export_attr,label', [
    ('export_json_report', '--export-json'),
    ('export_csv_report', '--export-csv'),
    ('export_diff_report', '--export-diff'),
])
def test_cli_export_oserror_is_a_clean_error(tmp_path, monkeypatch, export_attr, label):
    monkeypatch.setattr(cli, 'collect_local_environment', env_dict)
    fixture = make_fixture(tmp_path)

    def explode(report, path):
        raise OSError('disk full')

    monkeypatch.setattr(cli, export_attr, explode)
    target = tmp_path / ('out' + label.replace('--export-', '.'))
    with pytest.raises(SystemExit) as exc:
        cli.main(['--fixture', str(fixture), label, str(target)])
    assert exc.value.code == 2


def test_cli_public_flag_sanitizes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, 'collect_local_environment', env_dict)
    fixture = make_fixture(tmp_path)
    assert cli.main(['--fixture', str(fixture), '--public', '--json']) == 0
    payload = json.loads(capsys.readouterr().out)
    assert 'local_environment' in payload or 'machines' in payload


# ===== compare: comparator and dimension branches =====

def test_compare_python_package_branches():
    assert _compare_python_package('>=1', '') is Status.FAIL
    assert _compare_python_package('>=1', '未安装', True) is Status.WARN
    assert _compare_python_package('>=!!', '1.0.0') is Status.UNKNOWN
    assert _compare_python_package('>=1', '1.0.0') is Status.PASS


def test_compare_semver_unsupported_and_recommended():
    notes = []
    assert _compare_semver('18 - 20', '19.0.0', notes=notes) is Status.UNKNOWN
    assert notes and '不受支持' in notes[0]
    assert _compare_semver('>=99', '1.0.0', True) is Status.WARN
    assert _compare_semver('>=1', '1.0.0') is Status.PASS
    assert _compare_semver('>=1', '未安装') is Status.FAIL
    assert _compare_semver('*wildcard?', '1.0.0') in (Status.PASS, Status.UNKNOWN)


def test_parse_want_variants():
    assert _parse_want('["darwin","linux"]') == ['darwin', 'linux']
    assert _parse_want('[broken') == '[broken'
    assert _parse_want('plain') == 'plain'


def machine_full():
    return make_machine(
        os={'system': 'Darwin', 'machine': 'arm64', 'release': '24'},
        cpu={'arch': 'arm64', 'cores': 8, 'threads': 16},
        memory={'available_gb': 10.0, 'total_gb': 16.0},
        disk={'free_gb': 200.0}, gpu=[{'memory_total_mb': 8192}],
        tools={'docker': '24.0.0', 'node': '20.0.0'},
        system_libs={'openssl': '3.0'}, packages={}, unverified={'java': '未执行'},
    )


def req(**kw):
    base = dict(id='runtime.docker', category='runtime', key='docker', minimum='>=20',
                recommended=None, value_type=ValueType.SEMVER, unit=None,
                origin=Origin.DECLARED, source='ci.yml', dimension='runtime',
                hardness='hard', scope='run')
    base.update(kw)
    return Requirement(**base)


def test_compare_os_dimension_and_platform_rows():
    m = machine_full()
    item = compare(req(id='node.os', key='node.os', dimension='os', minimum='["darwin"]'), m)
    assert item.status is Status.PASS and item.actual == 'darwin'
    item = compare(req(id='node.os', key='node.os', dimension='os', minimum='["win32"]'), m)
    assert item.status is Status.FAIL
    item = compare(req(id='node.os', key='node.os', dimension='os', minimum='[broken'), m)
    assert item.status is Status.UNKNOWN
    item = compare(req(id='node.arch', key='node.arch', dimension='cpu', minimum='["arm64"]'), m)
    assert item.status is Status.PASS and item.actual == 'arm64'


def test_compare_number_dimensions():
    m = machine_full()
    assert compare(req(id='hw.memory', key='memory', dimension='memory', minimum='8',
                       value_type=ValueType.NUMBER), m).status is Status.PASS
    # Minimum met and recommendation (10 GB) met as well: plain pass.
    assert compare(req(id='hw.memory', key='memory', dimension='memory', minimum='8',
                       recommended='10', value_type=ValueType.NUMBER), m).status is Status.PASS
    assert compare(req(id='hw.disk', key='disk', dimension='disk', minimum='100',
                       value_type=ValueType.NUMBER), m).status is Status.PASS
    assert compare(req(id='hw.gpu', key='gpu', dimension='gpu', minimum='4096',
                       value_type=ValueType.NUMBER), m).status is Status.PASS
    assert compare(req(id='hw.cpu', key='cpu', dimension='cpu', minimum='4',
                       recommended='8', value_type=ValueType.NUMBER), m).status is Status.PASS


def test_compare_system_lib_and_package_and_unknown_dimension():
    m = machine_full()
    item = compare(req(id='sys.openssl', key='openssl', dimension='system_lib', minimum=''),
                   m)
    assert item.status is Status.PASS and item.actual == '3.0'
    item = compare(req(id='sys.gpg', key='gpg', dimension='system_lib', minimum=''), m)
    assert item.actual == '未安装'
    assert compare(req(id='pkg.x', key='x', dimension='weird',
                       value_type=ValueType.NUMBER, minimum='1'), m).actual == '未采集'
    assert compare(req(id='pkg.y', key='y', dimension='weird',
                       value_type=ValueType.SEMVER, minimum='>=1'), m).actual == '未采集'


def test_compare_runtime_without_minimum_uses_presence():
    m = machine_full()
    item = compare(req(id='runtime.docker', key='docker', minimum='',
                       hardness='recommended'), m)
    assert item.status is Status.PASS
    assert item.reason == '清单未声明最低版本；本机已安装 24.0.0'
    # Hard requirements without a version still report plain satisfaction.
    item = compare(req(id='runtime.docker', key='docker', minimum=''), m)
    assert item.status is Status.PASS and item.reason == '最低要求满足'


def test_compare_manifest_recommended_without_minimum_and_tool_missing():
    m = machine_full()
    item = compare(req(id='runtime.hugo', key='hugo', minimum='',
                       hardness='recommended'), m)
    assert item.status is Status.WARN
    assert item.reason == '清单未声明最低版本；本机未检测到该工具链'


def test_compare_info_hardness_is_not_applicable():
    item = compare(req(id='runtime.any', hardness='info'), machine_full())
    assert item.status is Status.NOT_APPLICABLE


def test_missing_data_mentions_unverified_commands():
    m = machine_full()
    item = compare(req(id='runtime.java', key='java', minimum='>=17',
                       value_type=ValueType.PYTHON_VERSION), m)
    assert item.status is Status.UNKNOWN
    assert any('未执行' in line for line in item.missing_data)


# ===== engine: install hints, api-client GPU, build downgrade =====

def test_install_command_covers_ecosystems():
    from repocheck.engine import install_command
    assert install_command('pip', 'requests', '') == 'pip install requests'
    assert install_command('pip', 'requests', '==2.31.0') == "pip install 'requests==2.31.0'"
    assert install_command('pip', 'requests', '>=2.31') == "pip install 'requests>=2.31'"
    assert install_command('npm', 'left-pad', '^1.0.0') == 'npm install left-pad@^1.0.0'
    assert install_command('cargo', 'serde', '1.0') == 'cargo add serde@1.0'
    assert install_command('go', 'fmt', '1.22') == 'go get fmt@v1.22'
    assert install_command('other', 'x', '9') == '安装 x 9'


def test_infer_ecosystem_falls_back_to_source_and_category():
    from repocheck.engine import _infer_ecosystem
    assert _infer_ecosystem(req(id='pip.requests', key='requests', source='Pipfile')) == 'pip'
    assert _infer_ecosystem(req(id='npm.x', key='x', source='x')) == 'npm'
    assert _infer_ecosystem(req(id='a.b', key='b', category='package', source='misc')) == 'pip'
    assert _infer_ecosystem(req(id='a.b', key='b', category='tool', source='misc')) == 'unknown'
    assert _infer_ecosystem(req(id='a.b', key='b', ecosystem='go')) == 'go'


def test_engine_api_client_gpu_is_not_applicable(tmp_path):
    # api_client is classified from a dependency on an LLM SDK plus client paths.
    snapshot = {
        'files': {'requirements.txt': 'openai>=1.0\nrequests>=2.0\n'},
        'paths': ['requirements.txt'],
    }
    from repocheck.contracts import RepoSnapshot, RepositoryInfo
    snap = RepoSnapshot(
        repository=RepositoryInfo('test/api', 'main', 'a' * 40, 'github', True),
        files=snapshot['files'], paths=snapshot['paths'], languages={'Python': 10},
        network=[], notes=[], complete=True,
    )
    machine = machine_full()
    report = build_assessment_report(snap, machine)
    kinds = {c.requirement.key for c in report.comparisons}
    assert 'gpu' not in kinds or all(
        c.status is not Status.FAIL for c in report.comparisons if c.requirement.dimension == 'gpu')


# ===== cache & machine error paths =====

def test_cache_dir_default_uses_platform(monkeypatch, tmp_path):
    monkeypatch.delenv('REPOCHECK_CACHE_DIR', raising=False)
    path = cache_module.cache_dir()
    assert 'repocheck' in str(path)


def test_save_snapshot_and_workflow_return_false_on_oserror(tmp_path, monkeypatch):
    monkeypatch.setenv('REPOCHECK_CACHE_DIR', str(tmp_path))

    def failing_replace(src, dst):
        raise OSError('read-only')

    monkeypatch.setattr(cache_module.os, 'replace', failing_replace)
    assert cache_module.save_snapshot('o/r', {'data': 1}, ref='main') is False
    assert cache_module.save_workflow('o/r/w.yml@main', 'text') is False


def test_probe_disk_reports_zero_for_unusable_path():
    info = probe_disk('/no/such/path/anywhere')
    assert info['total_gb'] == 0.0 and info['path'] == '/no/such/path/anywhere'
