"""Tests for RepoCheck data contracts."""

from repocheck.contracts import (
    AssessmentReport, Requirement, ComparisonItem, Summary,
    Status, ValueType, Origin, LocalEnvironment, RepositoryInfo,
    RepoSnapshot, Diagnostics
)


def test_status_enum_values():
    """Status enum must contain exactly the five allowed values."""
    assert set(Status) == {'pass', 'warn', 'fail', 'unknown', 'not_applicable'}


def test_value_type_enum_values():
    """ValueType enum must contain expected values."""
    assert set(ValueType) == {'number', 'python_version', 'semver', 'enum', 'boolean'}


def test_origin_enum_values():
    """Origin enum must contain expected values."""
    assert set(Origin) == {'declared', 'inferred'}


def test_requirement_fields():
    """Requirement dataclass should accept all defined fields."""
    req = Requirement(
        id='runtime.python',
        category='runtime',
        key='python',
        minimum='>=3.10',
        recommended='>=3.11',
        value_type=ValueType.PYTHON_VERSION,
        unit=None,
        origin=Origin.DECLARED,
        source='pyproject.toml:project.requires-python'
    )
    assert req.id == 'runtime.python'
    assert req.category == 'runtime'
    assert req.key == 'python'
    assert req.minimum == '>=3.10'
    assert req.recommended == '>=3.11'
    assert req.value_type == ValueType.PYTHON_VERSION
    assert req.unit is None
    assert req.origin == Origin.DECLARED
    assert req.source == 'pyproject.toml:project.requires-python'


def test_requirement_optional_fields():
    """Requirement should allow None for optional fields."""
    req = Requirement(
        id='hw.cpu',
        category='hardware',
        key='cpu',
        minimum='8',
        recommended=None,
        value_type=ValueType.NUMBER,
        unit='core',
        origin=Origin.DECLARED,
        source='README.md'
    )
    assert req.recommended is None
    assert req.unit == 'core'


def test_comparison_item_aggregation():
    """ComparisonItem should aggregate minimum and recommended results into status."""
    req = Requirement(
        id='test', category='hw', key='cpu',
        minimum='8', recommended='16',
        value_type=ValueType.NUMBER, unit='core',
        origin=Origin.DECLARED, source=''
    )
    item = ComparisonItem(
        requirement=req,
        actual='8',
        minimum_result=Status.PASS,
        recommended_result=Status.WARN,
        status=Status.WARN,
        difference='推荐 16 核，实际 8 核',
        reason='最低满足，推荐未达'
    )
    assert item.status == Status.WARN
    assert item.minimum_result == Status.PASS
    assert item.recommended_result == Status.WARN


def test_comparison_item_fail_status():
    """ComparisonItem with FAIL minimum should have FAIL status."""
    req = Requirement(
        id='test', category='hw', key='cpu',
        minimum='8', recommended='16',
        value_type=ValueType.NUMBER, unit='core',
        origin=Origin.DECLARED, source=''
    )
    item = ComparisonItem(
        requirement=req,
        actual='4',
        minimum_result=Status.FAIL,
        recommended_result=Status.FAIL,
        status=Status.FAIL,
        difference='需要 8 核，实际 4 核',
        reason='最低要求不满足'
    )
    assert item.status == Status.FAIL
    assert item.minimum_result == Status.FAIL


def test_summary_overall_priority_fail():
    """Overall status FAIL should take priority over others."""
    s = Summary(
        pass_count=5, warn_count=2, fail_count=1, unknown_count=0,
        not_applicable_count=0, overall_status=Status.FAIL, total_declared=8
    )
    assert s.overall_status == Status.FAIL


def test_summary_overall_priority_unknown_when_incomplete():
    """Overall status UNKNOWN when there are unknowns and no fails."""
    s = Summary(
        pass_count=5, warn_count=0, fail_count=0, unknown_count=2,
        not_applicable_count=0, overall_status=Status.UNKNOWN, total_declared=5
    )
    assert s.overall_status == Status.UNKNOWN


def test_summary_overall_priority_warn():
    """Overall status WARN when there are warns but no fails/unknowns."""
    s = Summary(
        pass_count=5, warn_count=2, fail_count=0, unknown_count=0,
        not_applicable_count=0, overall_status=Status.WARN, total_declared=7
    )
    assert s.overall_status == Status.WARN


def test_summary_overall_priority_pass():
    """Overall status PASS when all declared requirements pass."""
    s = Summary(
        pass_count=5, warn_count=0, fail_count=0, unknown_count=0,
        not_applicable_count=0, overall_status=Status.PASS, total_declared=5
    )
    assert s.overall_status == Status.PASS


def test_local_environment_structure():
    """LocalEnvironment should accept all defined fields."""
    local = LocalEnvironment(
        cpu={'model': 'Test CPU', 'cores': 8, 'threads': 16, 'arch': 'arm64'},
        memory={'total_gb': 16.0, 'available_gb': 10.0, 'used_gb': 6.0},
        disk={'total_gb': 500.0, 'free_gb': 200.0, 'used_gb': 300.0, 'path': '/'},
        gpu=[{'vendor': 'Apple', 'model': 'M3', 'memory_total_mb': 0, 'memory_free_mb': 0, 'driver_version': ''}],
        os={'system': 'Darwin', 'release': '24.0', 'version': '15.0', 'machine': 'arm64',
            'processor': 'arm', 'python_version': '3.12.0', 'python_implementation': 'CPython',
            'python_compiler': 'Clang'},
        tools={'python': '3.12.0', 'pip': '24.0', 'node': '20.0.0'},
        python_packages={'requests': '2.31.0', 'packaging': '23.0'},
        collected_at='2025-01-01T12:00:00+08:00'
    )
    assert local.cpu['cores'] == 8
    assert local.memory['total_gb'] == 16.0
    assert len(local.gpu) == 1
    assert local.tools['python'] == '3.12.0'


def test_repository_info_structure():
    """RepositoryInfo should accept all defined fields."""
    repo = RepositoryInfo(
        name='owner/repo',
        ref='main',
        sha='a' * 40,
        source='github',
        completeness=True
    )
    assert repo.name == 'owner/repo'
    assert repo.sha == 'a' * 40
    assert repo.completeness is True


def test_repo_snapshot_structure():
    """RepoSnapshot should accept all defined fields."""
    repo = RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True)
    snap = RepoSnapshot(
        repository=repo,
        files={'pyproject.toml': '[project]\nrequires-python = ">=3.10"'},
        paths=['pyproject.toml'],
        languages={'Python': 1000},
        network=[],
        notes=[],
        complete=True
    )
    assert snap.repository.name == 'test/repo'
    assert 'pyproject.toml' in snap.files
    assert snap.complete is True


def test_assessment_report_structure():
    """AssessmentReport should accept all defined fields with defaults."""
    repo = RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True)
    local = LocalEnvironment(cpu={}, memory={}, disk={}, gpu=[], os={}, tools={}, python_packages={}, collected_at='')
    req = Requirement(id='test', category='hw', key='cpu', minimum='8', recommended=None,
                      value_type=ValueType.NUMBER, unit='core', origin=Origin.DECLARED, source='')
    item = ComparisonItem(requirement=req, actual='8', minimum_result=Status.PASS,
                          recommended_result=Status.PASS, status=Status.PASS, difference='', reason='')
    summary = Summary(pass_count=1, warn_count=0, fail_count=0, unknown_count=0,
                      not_applicable_count=0, overall_status=Status.PASS, total_declared=1)
    diagnostics = Diagnostics(network_errors=[], collection_warnings=[], parsing_errors=[], degraded=False)

    report = AssessmentReport(
        repository=repo,
        local_environment=local,
        requirements=[req],
        comparisons=[item],
        summary=summary,
        diagnostics=diagnostics
    )
    assert report.schema_version == '2.0'
    assert len(report.requirements) == 1
    assert len(report.comparisons) == 1
    assert report.summary.pass_count == 1
    assert report.diagnostics.degraded is False


def test_assessment_report_defaults():
    """AssessmentReport should have correct default values."""
    report = AssessmentReport()
    assert report.schema_version == '2.0'
    assert report.requirements == []
    assert report.comparisons == []
    assert report.repository is None
    assert report.local_environment is None
    assert report.summary is None
    assert report.diagnostics is None
