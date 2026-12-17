"""Pure engine rules: no system commands, no network, no installed-tree assumptions."""
from repocheck.contracts import (
    Evidence, Origin, Requirement, Status, ValueType, make_machine, overall_label,
)
from repocheck.engine import (
    collect_to_install, compare, install_command, summarize,
)


def machine_with(**parts):
    base = dict(
        cpu={'cores': 8, 'arch': 'arm64'},
        memory={'total_gb': 24, 'available_gb': 12},
        disk={'free_gb': 100},
        gpu=[],
        os={'system': 'Darwin', 'python_version': '3.12.0'},
        tools={'python': '3.12.0', 'git': '2.49.0'},
        packages={'pip': {}, 'npm': {}, 'cargo': {}, 'go': {}},
        collected_at='2026-12-09T20:00:00+08:00',
    )
    base.update(parts)
    return make_machine(**base)


def make_req(**parts):
    defaults = dict(
        id='runtime.python', category='runtime', key='python', minimum='>=3.11',
        recommended=None, value_type=ValueType.PYTHON_VERSION, unit=None,
        origin=Origin.DECLARED,
        source='pyproject.toml:project.requires-python',
        dimension='runtime', hardness='hard', scope='run',
        evidence=Evidence(path='pyproject.toml', line=4, quote='requires-python=">=3.11"'),
    )
    defaults.update(parts)
    return Requirement(**defaults)


def item(req, machine=None, status=Status.UNKNOWN, **parts):
    from repocheck.contracts import ComparisonItem
    defaults = dict(requirement=req, actual='', minimum_result=status,
                    recommended_result=Status.PASS, status=status,
                    difference='', reason='')
    defaults.update(parts)
    return ComparisonItem(**defaults)


def test_fail_outranks_unknown():
    req = make_req()
    fail = item(req, status=Status.FAIL, hard_gap=True)
    unknown = item(make_req(id='extra'), status=Status.UNKNOWN)
    result = summarize([fail, unknown], complete=True, network_failed=False, include_build=True)
    assert result.overall_status is Status.FAIL
    assert result.hard_gaps == 1


def test_unknown_writes_missing_data():
    req = make_req(minimum='>=4.0')
    result = compare(req, machine_with(os={'system': 'Darwin'}, tools={}))
    assert result.status is Status.UNKNOWN
    assert any('Python' in text for text in result.missing_data)


def test_recommended_gap_is_advice():
    req = make_req(minimum='8', recommended='16', dimension='memory',
                   value_type=ValueType.NUMBER, category='hardware', key='memory')
    machine = machine_with(memory={'total_gb': 24, 'available_gb': 8})
    result = compare(req, machine)
    assert result.status is Status.WARN
    assert summarize([result], complete=True, network_failed=False,
                     include_build=True).overall_status is Status.WARN


def test_no_requirements_is_unknown():
    result = summarize([], complete=True, network_failed=False, include_build=True)
    assert result.overall_status is Status.UNKNOWN
    assert overall_label(result.overall_status) == '无法判断'


def test_d_grade_evidence_cannot_fail():
    req = make_req(evidence=Evidence(source='manifest', grade='D', path='README.md', line=12,
                                     quote='maybe Python 3.11'))
    result = compare(req, machine_with(os={'python_version': '3.9.0'}))
    assert result.status is Status.UNKNOWN
    assert result.hard_gap is False


def test_installed_conflict_is_advice():
    machine = machine_with(packages={'pip': {'foo': '1.0'}})
    req = make_req(id='pkg.foo', dimension='package', category='package', key='foo',
                   minimum='>=2.0', ecosystem='pip', value_type=ValueType.SEMVER)
    to_install, conflicts = collect_to_install([req], machine)
    assert to_install == []
    assert len(conflicts) == 1 and conflicts[0].status is Status.WARN
    assert '独立环境' in conflicts[0].reason


def test_packages_go_to_install_list_not_verdict():
    machine = machine_with()
    req = make_req(id='dep.npm.react', dimension='package', category='package',
                   key='react', minimum='^18.0.0', ecosystem='npm',
                   value_type=ValueType.SEMVER)
    to_install, conflicts = collect_to_install([req], machine)
    assert conflicts == []
    assert to_install[0]['name'] == 'react'
    assert to_install[0]['command'] == 'npm install react@^18.0.0'
    assert compare(req, machine).status is Status.NOT_APPLICABLE


def test_unverified_tool_is_treated_as_missing_not_as_a_pass():
    machine = machine_with(unverified={'node': 'PATH 首选命令不在可信目录，未执行'})
    req = make_req(id='tool.node', key='node', minimum='>=18', value_type=ValueType.SEMVER)
    item = compare(req, machine)
    assert item.status is Status.FAIL and item.actual == '未安装'
    assert '可信目录' in machine.unverified['node']
    assert compare(req, machine_with()).status is Status.FAIL
    assert compare(req, machine_with(tools={'python': '3.12.0', 'node': '20.0.0'})).status is Status.PASS


def test_network_failure_forces_unknown():
    req = make_req(minimum='>=3.0')
    passed = compare(req, machine_with())
    assert passed.status is Status.PASS
    result = summarize([passed], complete=True, network_failed=True, include_build=True)
    assert result.overall_status is Status.UNKNOWN


def test_build_scope_can_be_ignored():
    req = make_req(id='tool.rustc', key='rustc', minimum='>=99',
                   value_type=ValueType.SEMVER, scope='build')
    failed = compare(req, machine_with())
    assert failed.status is Status.FAIL
    run_pass = compare(make_req(minimum='>=3.0'), machine_with())
    result = summarize([failed, run_pass], complete=True, network_failed=False,
                       include_build=False)
    assert result.overall_status is Status.PASS
    assert result.fail_count == 0


def test_install_commands():
    assert install_command('pip', 'requests', '>=2.0') == "pip install 'requests>=2.0'"
    assert install_command('npm', 'express', '^4') == 'npm install express@^4'
    assert install_command('cargo', 'serde', '1.0') == 'cargo add serde@1.0'
    assert install_command('go', 'github.com/x/y', 'v1.0.0') == 'go get github.com/x/y@v1.0.0'


def test_unread_sources_block_a_pass_verdict():
    from repocheck.contracts import Status
    from repocheck.engine.summary import summarize
    from repocheck.contracts import (ComparisonItem, Evidence, Origin, Requirement,
                                     ValueType)

    req = Requirement(id='run.runtime.python', category='runtime', key='python',
                      minimum='>=3.10', recommended=None,
                      value_type=ValueType.PYTHON_VERSION, unit=None,
                      origin=Origin.DECLARED, source='pyproject.toml:detected',
                      dimension='runtime', hardness='hard', scope='run',
                      evidence=Evidence(source='manifest', grade='A',
                                        path='pyproject.toml', line=1, quote='x'))
    item = ComparisonItem(requirement=req, actual='3.12.2', minimum_result=Status.PASS,
                          recommended_result=Status.PASS, status=Status.PASS,
                          difference='ok', reason='ok', missing_data=[], hard_gap=False)
    full = summarize([item], complete=True, network_failed=False, include_build=True)
    assert full.overall_status is Status.PASS and full.confidence == 'full'
    partial = summarize([item], complete=True, network_failed=False, include_build=True,
                        unread=1)
    assert partial.overall_status is Status.WARN
    assert partial.confidence == 'partial'


def test_unread_external_workflow_turns_a_pass_into_a_partial_warn(tmp_path):
    """A satisfied manifest is not a complete answer while a CI ref stays unread."""
    from repocheck.engine import build_assessment_report
    from repocheck.fixture import snapshot_from_fixture

    (tmp_path / '.github' / 'workflows').mkdir(parents=True)
    (tmp_path / 'pyproject.toml').write_text(
        '[project]\nname="x"\nrequires-python=">=3.10"\n')
    (tmp_path / '.github' / 'workflows' / 'ci.yml').write_text(
        'jobs:\n  ci:\n    uses: acme/ci/.github/workflows/python.yml@v1\n')

    report = build_assessment_report(snapshot_from_fixture(tmp_path), machine_with())
    assert report.summary.overall_status is Status.WARN
    assert report.summary.confidence == 'partial'
    assert any(u['source'] == 'external_workflow' for u in report.diagnostics.unread)
