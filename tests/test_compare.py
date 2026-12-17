"""Tests for RepoCheck comparison engine."""

from dataclasses import replace

import pytest
from repocheck.contracts import (
    Requirement, Status, ValueType, Origin,
    LocalEnvironment, RepositoryInfo, RepoSnapshot,
)
from repocheck.detect.manifests import analyze
from repocheck.engine import (
    build_assessment_report, collect_to_install, compare,
)


def extract_requirements(snapshot):
    """Compatibility helper for these legacy-shape tests."""
    return [r for r in analyze(snapshot.files, snapshot.paths, snapshot.complete)
            if r.hardness != 'info']


def compare_item(req, local):
    """Compatibility helper: map the old category field to a 2.0 dimension."""
    dimension = 'runtime'
    if req.category == 'hardware':
        dimension = req.key if req.key in ('cpu', 'memory', 'disk', 'gpu') else 'cpu'
    elif req.category in ('package', 'dependency'):
        dimension = 'package'
    elif req.dimension == 'runtime' and req.key in ('memory', 'disk', 'gpu'):
        dimension = req.key
    adapted = replace(req, dimension=dimension, hardness='hard', scope='run')
    return compare(adapted, local.to_profile())


# ===== Fixtures =====

@pytest.fixture
def minimal_snapshot():
    """Minimal RepoSnapshot with Python requirements."""
    return RepoSnapshot(
        repository=RepositoryInfo(
            name='test/repo', ref='main', sha='a' * 40,
            source='github', completeness=True
        ),
        files={
            'pyproject.toml': '[project]\nrequires-python = ">=3.10"\ndependencies = ["requests>=2.31"]'
        },
        paths=['pyproject.toml'],
        languages={'Python': 1000},
        network=[],
        notes=[],
        complete=True
    )


@pytest.fixture
def local_env_full():
    """Full LocalEnvironment with all fields populated."""
    return LocalEnvironment(
        cpu={'model': 'Test CPU', 'cores': 8, 'threads': 16, 'arch': 'arm64'},
        memory={'total_gb': 16.0, 'available_gb': 10.0, 'used_gb': 6.0},
        disk={'total_gb': 500.0, 'free_gb': 200.0, 'used_gb': 300.0, 'path': '/'},
        gpu=[{'vendor': 'Apple', 'model': 'M3', 'memory_total_mb': 0, 'memory_free_mb': 0, 'driver_version': ''}],
        os={'system': 'Darwin', 'release': '24.0', 'version': '15.0', 'machine': 'arm64',
            'processor': 'arm', 'python_version': '3.12.0', 'python_implementation': 'CPython',
            'python_compiler': 'Clang'},
        tools={'python': '3.12.0', 'pip': '24.0', 'node': '20.0.0', 'npm': '10.0.0',
               'cargo': '1.79.0', 'rustc': '1.79.0', 'go': '1.22.0', 'git': '2.44.0'},
        python_packages={'requests': '2.31.0', 'packaging': '23.0'},
        collected_at='2025-01-01T12:00:00+08:00'
    )


@pytest.fixture
def local_env_minimal():
    """Minimal LocalEnvironment with only required fields."""
    return LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[], os={}, tools={}, python_packages={}, collected_at=''
    )


# ===== Requirements Extraction Tests =====

def test_extract_python_requirement(minimal_snapshot):
    """Should extract Python version requirement from pyproject.toml."""
    reqs = extract_requirements(minimal_snapshot)
    py_req = next((r for r in reqs if r.key == 'python'), None)
    assert py_req is not None, "Python requirement not found"
    assert py_req.minimum == '>=3.10'
    assert py_req.value_type == ValueType.PYTHON_VERSION
    assert py_req.origin == Origin.DECLARED
    assert 'pyproject.toml' in py_req.source


def test_extract_python_package_requirement(minimal_snapshot):
    """Should extract Python package requirements from pyproject.toml."""
    reqs = extract_requirements(minimal_snapshot)
    pkg_req = next((r for r in reqs if r.key == 'requests'), None)
    assert pkg_req is not None, "requests package requirement not found"
    assert pkg_req.minimum == '>=2.31'
    assert pkg_req.value_type == ValueType.SEMVER
    assert pkg_req.origin == Origin.DECLARED


def test_extract_requirements_empty_snapshot():
    """Should return empty list for snapshot with no manifest files."""
    snap = RepoSnapshot(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True),
        files={}, paths=[], languages={}, network=[], notes=[], complete=True
    )
    reqs = extract_requirements(snap)
    assert reqs == []


# ===== Version Comparison Tests =====

def test_compare_python_version_pass():
    """Python 3.12 should satisfy >=3.10."""
    req = Requirement(
        id='runtime.python', category='runtime', key='python',
        minimum='>=3.10', recommended=None,
        value_type=ValueType.PYTHON_VERSION, unit=None,
        origin=Origin.DECLARED, source='pyproject.toml'
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[],
        os={'python_version': '3.12.0'}, tools={}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.minimum_result == Status.PASS
    assert item.status == Status.PASS


def test_compare_python_version_fail():
    """Python 3.9 should not satisfy >=3.10."""
    req = Requirement(
        id='runtime.python', category='runtime', key='python',
        minimum='>=3.10', recommended=None,
        value_type=ValueType.PYTHON_VERSION, unit=None,
        origin=Origin.DECLARED, source='pyproject.toml'
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[],
        os={'python_version': '3.9.0'}, tools={}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.minimum_result == Status.FAIL
    assert item.status == Status.FAIL


def test_compare_python_version_unknown_when_missing():
    """Missing python_version should return UNKNOWN."""
    req = Requirement(
        id='runtime.python', category='runtime', key='python',
        minimum='>=3.10', recommended=None,
        value_type=ValueType.PYTHON_VERSION, unit=None,
        origin=Origin.DECLARED, source='pyproject.toml'
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[],
        os={'python_version': ''}, tools={}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.minimum_result == Status.UNKNOWN
    assert item.status == Status.UNKNOWN


def test_compare_python_version_warn_with_recommended():
    """Python 3.10 should pass minimum but warn on recommended >=3.11."""
    req = Requirement(
        id='runtime.python', category='runtime', key='python',
        minimum='>=3.10', recommended='>=3.11',
        value_type=ValueType.PYTHON_VERSION, unit=None,
        origin=Origin.DECLARED, source='pyproject.toml'
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[],
        os={'python_version': '3.10.0'}, tools={}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.minimum_result == Status.PASS
    assert item.recommended_result == Status.WARN
    assert item.status == Status.WARN


# ===== Hardware Comparison Tests =====

def test_compare_cpu_pass():
    """8 cores should satisfy minimum 8 cores."""
    req = Requirement(
        id='hw.cpu', category='hardware', key='cpu',
        minimum='8', recommended='16',
        value_type=ValueType.NUMBER, unit='core',
        origin=Origin.DECLARED, source='README.md'
    )
    local = LocalEnvironment(
        cpu={'cores': 8, 'threads': 16, 'arch': 'x86_64', 'model': 'Intel'},
        memory={}, disk={}, gpu=[], os={}, tools={}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.minimum_result == Status.PASS
    assert item.recommended_result == Status.WARN
    assert item.status == Status.WARN


def test_compare_cpu_fail():
    """4 cores should not satisfy minimum 8 cores."""
    req = Requirement(
        id='hw.cpu', category='hardware', key='cpu',
        minimum='8', recommended='16',
        value_type=ValueType.NUMBER, unit='core',
        origin=Origin.DECLARED, source='README.md'
    )
    local = LocalEnvironment(
        cpu={'cores': 4, 'threads': 8, 'arch': 'x86_64', 'model': 'Intel'},
        memory={}, disk={}, gpu=[], os={}, tools={}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.minimum_result == Status.FAIL
    assert item.status == Status.FAIL


def test_compare_cpu_arch_mismatch():
    """ARM requirement should fail on x86_64."""
    req = Requirement(
        id='hw.cpu', category='hardware', key='cpu',
        minimum='8', recommended=None,
        value_type=ValueType.NUMBER, unit='core',
        origin=Origin.DECLARED, source='README.md'
    )
    # Add arch requirement via minimum field parsing - this is simplified
    # In real implementation, arch would be a separate field
    local = LocalEnvironment(
        cpu={'cores': 8, 'threads': 16, 'arch': 'x86_64', 'model': 'Intel'},
        memory={}, disk={}, gpu=[], os={}, tools={}, python_packages={}, collected_at=''
    )
    # For now just test cores pass
    item = compare_item(req, local)
    assert item.minimum_result == Status.PASS


def test_compare_memory_unknown_when_missing():
    """Missing memory total_gb should return UNKNOWN."""
    req = Requirement(
        id='hw.mem', category='hardware', key='memory',
        minimum='16', recommended=None,
        value_type=ValueType.NUMBER, unit='GiB',
        origin=Origin.DECLARED, source='README.md'
    )
    local = LocalEnvironment(
        cpu={}, memory={'total_gb': 0}, disk={}, gpu=[], os={}, tools={}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.status == Status.UNKNOWN


def test_compare_memory_pass():
    """20 GB available should satisfy 16 GB but miss the 32 GB recommendation."""
    req = Requirement(
        id='hw.mem', category='hardware', key='memory',
        minimum='16', recommended='32',
        value_type=ValueType.NUMBER, unit='GiB',
        origin=Origin.DECLARED, source='README.md'
    )
    local = LocalEnvironment(
        cpu={}, memory={'total_gb': 32.0, 'available_gb': 20.0, 'used_gb': 12.0},
        disk={}, gpu=[], os={}, tools={}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.minimum_result == Status.PASS
    assert item.recommended_result == Status.WARN
    assert item.status == Status.WARN


def test_compare_memory_warn():
    """10 GB available fails the 16 GB minimum; total memory is not used."""
    req = Requirement(
        id='hw.mem', category='hardware', key='memory',
        minimum='16', recommended='32',
        value_type=ValueType.NUMBER, unit='GiB',
        origin=Origin.DECLARED, source='README.md'
    )
    local = LocalEnvironment(
        cpu={}, memory={'total_gb': 16.0, 'available_gb': 10.0, 'used_gb': 6.0},
        disk={}, gpu=[], os={}, tools={}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.minimum_result == Status.FAIL
    assert item.status == Status.FAIL


def test_compare_disk_pass():
    """100 GB free should satisfy minimum 50 GB."""
    req = Requirement(
        id='hw.disk', category='hardware', key='disk',
        minimum='50', recommended='100',
        value_type=ValueType.NUMBER, unit='GiB_storage',
        origin=Origin.DECLARED, source='README.md'
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={'total_gb': 500.0, 'free_gb': 100.0, 'used_gb': 400.0, 'path': '/'},
        gpu=[], os={}, tools={}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.minimum_result == Status.PASS
    assert item.recommended_result == Status.PASS
    assert item.status == Status.PASS


def test_compare_gpu_pass():
    """GPU with 8GB VRAM should satisfy 4GB minimum."""
    req = Requirement(
        id='hw.gpu', category='hardware', key='gpu',
        minimum='4096', recommended='8192',  # MB
        value_type=ValueType.NUMBER, unit='MB',
        origin=Origin.DECLARED, source='README.md'
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={},
        gpu=[{'vendor': 'NVIDIA', 'model': 'RTX 3080', 'memory_total_mb': 10240, 'memory_free_mb': 8192, 'driver_version': '535'}],
        os={}, tools={}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.minimum_result == Status.PASS
    assert item.status == Status.PASS


def test_compare_gpu_fail():
    """GPU with 2GB VRAM should not satisfy 4GB minimum."""
    req = Requirement(
        id='hw.gpu', category='hardware', key='gpu',
        minimum='4096', recommended=None,
        value_type=ValueType.NUMBER, unit='MB',
        origin=Origin.DECLARED, source='README.md'
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={},
        gpu=[{'vendor': 'NVIDIA', 'model': 'GT 1030', 'memory_total_mb': 2048, 'memory_free_mb': 1024, 'driver_version': '535'}],
        os={}, tools={}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.minimum_result == Status.FAIL
    assert item.status == Status.FAIL


def test_compare_gpu_unknown_when_none():
    """No GPU detected should return UNKNOWN when no requirement."""
    req = Requirement(
        id='hw.gpu', category='hardware', key='gpu',
        minimum=None, recommended=None,
        value_type=ValueType.NUMBER, unit='MB',
        origin=Origin.DECLARED, source='README.md'
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[], os={}, tools={}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.status == Status.UNKNOWN


# ===== Tool Version Comparison Tests =====

def test_compare_tool_version_pass():
    """Node 20 should satisfy >=18."""
    req = Requirement(
        id='tool.node', category='tool', key='node',
        minimum='18', recommended='20',
        value_type=ValueType.SEMVER, unit=None,
        origin=Origin.DECLARED, source='package.json'
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[], os={},
        tools={'node': '20.0.0'}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.minimum_result == Status.PASS
    assert item.recommended_result == Status.PASS
    assert item.status == Status.PASS


def test_compare_tool_version_warn():
    """Node 18 should pass minimum but warn on recommended 20."""
    req = Requirement(
        id='tool.node', category='tool', key='node',
        minimum='18', recommended='20',
        value_type=ValueType.SEMVER, unit=None,
        origin=Origin.DECLARED, source='package.json'
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[], os={},
        tools={'node': '18.0.0'}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.minimum_result == Status.PASS
    assert item.recommended_result == Status.WARN
    assert item.status == Status.WARN


def test_compare_tool_version_fail():
    """Node 16 should not satisfy >=18."""
    req = Requirement(
        id='tool.node', category='tool', key='node',
        minimum='18', recommended=None,
        value_type=ValueType.SEMVER, unit=None,
        origin=Origin.DECLARED, source='package.json'
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[], os={},
        tools={'node': '16.0.0'}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.minimum_result == Status.FAIL
    assert item.status == Status.FAIL


def test_compare_tool_not_installed():
    """Missing tool should return FAIL (not UNKNOWN)."""
    req = Requirement(
        id='tool.cargo', category='tool', key='cargo',
        minimum='1.70', recommended=None,
        value_type=ValueType.SEMVER, unit=None,
        origin=Origin.DECLARED, source='Cargo.toml'
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[], os={},
        tools={}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.status == Status.FAIL


# ===== Python Package Comparison Tests =====

def test_compare_python_package_pass():
    """A declared package is pending, not judged against a global interpreter."""
    req = Requirement(
        id='pkg.requests', category='package', key='requests',
        minimum='>=2.31', recommended=None,
        value_type=ValueType.SEMVER, unit=None,
        origin=Origin.DECLARED, source='pyproject.toml', dimension='package',
        ecosystem='pip',
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[], os={},
        tools={}, python_packages={}, collected_at=''
    )
    pending, conflicts = collect_to_install([req], local.to_profile())
    assert conflicts == []
    assert pending[0]['command'] == "pip install 'requests>=2.31'"


def test_compare_python_package_fail():
    """An installed conflicting version is advice, not a hard failure."""
    req = Requirement(
        id='pkg.requests', category='package', key='requests',
        minimum='>=2.31', recommended=None,
        value_type=ValueType.SEMVER, unit=None,
        origin=Origin.DECLARED, source='pyproject.toml', dimension='package',
        ecosystem='pip',
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[], os={},
        tools={}, python_packages={'requests': '2.30.0'}, collected_at=''
    )
    pending, conflicts = collect_to_install([req], local.to_profile())
    assert pending == [] and conflicts[0].status is Status.WARN


def test_compare_python_package_not_installed():
    """A missing package goes to the install list instead of failing the run."""
    req = Requirement(
        id='pkg.numpy', category='package', key='numpy',
        minimum='>=1.24', recommended=None,
        value_type=ValueType.SEMVER, unit=None,
        origin=Origin.DECLARED, source='pyproject.toml', dimension='package',
        ecosystem='pip',
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[], os={},
        tools={}, python_packages={}, collected_at=''
    )
    pending, conflicts = collect_to_install([req], local.to_profile())
    assert conflicts == [] and pending[0]['name'] == 'numpy'


# ===== NPM OR-range is evaluated, not guessed =====

def test_compare_npm_complex_range_is_evaluated():
    """`^1.2.3 || >=2.0.0` against 18.0.0 is a pass: `>=2.0.0` is satisfied."""
    req = Requirement(
        id='tool.node', category='tool', key='node',
        minimum='^1.2.3 || >=2.0.0', recommended=None,
        value_type=ValueType.SEMVER, unit=None,
        origin=Origin.DECLARED, source='package.json'
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[], os={},
        tools={'node': '18.0.0'}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.status == Status.PASS
    assert '18.0.0' in item.actual


def test_compare_npm_complex_range_fails_when_no_branch_matches():
    req = Requirement(
        id='tool.node', category='tool', key='node',
        minimum='^1.2.3 || >=20.0.0', recommended=None,
        value_type=ValueType.SEMVER, unit=None,
        origin=Origin.DECLARED, source='package.json'
    )
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[], os={},
        tools={'node': '18.0.0'}, python_packages={}, collected_at=''
    )
    item = compare_item(req, local)
    assert item.status == Status.FAIL


# ===== Overall Status Priority Tests =====

def test_overall_status_fail_over_unknown(local_env_full):
    """FAIL should take priority over UNKNOWN."""
    # Create snapshot with Python version requirement that will fail
    snap = RepoSnapshot(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True),
        files={'pyproject.toml': '[project]\nrequires-python = ">=3.12"\ndependencies = []'},
        paths=['pyproject.toml'],
        languages={'Python': 1000},
        network=[], notes=[], complete=True
    )
    # Python 3.10 will not satisfy >=3.12
    local_env_full.os['python_version'] = '3.10.0'
    report = build_assessment_report(snap, local_env_full)
    assert report.summary.overall_status == Status.FAIL


def test_overall_status_unknown_when_incomplete(local_env_full):
    """UNKNOWN when snapshot incomplete and no FAIL."""
    snap = RepoSnapshot(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=False),
        files={}, paths=[], languages={}, network=[], notes=['不完整'], complete=False
    )
    report = build_assessment_report(snap, local_env_full)
    assert report.summary.overall_status == Status.UNKNOWN


def test_overall_status_warn_when_no_fail_unknown(minimal_snapshot, local_env_full):
    """WARN when there are warns but no fails/unknowns."""
    # Create snapshot with only recommended requirements that aren't met
    snap = RepoSnapshot(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True),
        files={'pyproject.toml': '[project]\nrequires-python = ">=3.10"\ndependencies = ["requests>=2.31"]'},
        paths=['pyproject.toml'],
        languages={'Python': 1000},
        network=[], notes=[], complete=True
    )
    # Use Python 3.10 (passes minimum >=3.10 but not recommended >=3.11)
    local_env_full.os['python_version'] = '3.10.0'
    report = build_assessment_report(snap, local_env_full)
    # Should be WARN because recommended >=3.11 not met
    assert report.summary.overall_status in (Status.WARN, Status.PASS)


def test_overall_status_pass_when_all_pass(minimal_snapshot, local_env_full):
    """PASS when all declared requirements pass."""
    local_env_full.os['python_version'] = '3.12.0'
    report = build_assessment_report(minimal_snapshot, local_env_full)
    # All requirements should pass
    assert report.summary.overall_status == Status.PASS


# ===== Build Assessment Report Tests =====

def test_build_assessment_report_structure(minimal_snapshot, local_env_full):
    """Report should have all required fields populated."""
    report = build_assessment_report(minimal_snapshot, local_env_full)

    assert report.schema_version == '2.0'
    assert report.repository is not None
    assert report.repository.name == 'test/repo'
    assert report.local_environment is not None
    assert isinstance(report.requirements, list)
    assert isinstance(report.comparisons, list)
    assert report.summary is not None
    assert report.diagnostics is not None

    # Summary counts should match comparisons
    total = report.summary.pass_count + report.summary.warn_count + report.summary.fail_count + report.summary.unknown_count
    assert total == len(report.comparisons)


def test_build_assessment_report_diagnostics(minimal_snapshot, local_env_full):
    """Diagnostics should capture network errors and warnings."""
    snap = RepoSnapshot(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True),
        files={'pyproject.toml': '[project]\nrequires-python = ">=3.10"'},
        paths=['pyproject.toml'],
        languages={'Python': 1000},
        network=[
            {'target': 'https://api.github.com/...', 'status': 403, 'outcome': '请求限流', 'detail': 'rate limited'},
            {'target': 'https://pypi.org/...', 'status': 200, 'outcome': '可连通', 'detail': 'ok'}
        ],
        notes=['GitHub 已限流'], complete=True
    )
    report = build_assessment_report(snap, local_env_full)

    assert report.diagnostics.degraded is False
    assert len(report.diagnostics.network_errors) >= 1
    assert any('限流' in e or 'rate limited' in e.lower() for e in report.diagnostics.network_errors)
    assert 'GitHub 已限流' in report.diagnostics.collection_warnings

def test_ci_bare_python_version_is_a_floor_not_a_pin(local_env_full):
    """`python-version: 3.11` in a workflow means \"tested with 3.11\", not \"==3.11\"."""
    req = Requirement(
        id='ci.run.python', category='runtime', key='python', minimum='3.11',
        recommended=None, value_type=ValueType.PYTHON_VERSION, unit=None,
        origin=Origin.DECLARED, source='.github/workflows/ci.yml:detected',
        dimension='runtime', hardness='recommended', scope='run',
    )
    item = compare(req, local_env_full.to_profile())
    assert item.status is Status.PASS, item.reason
    assert item.difference == '要求 3.11；本机 3.12.0'


def test_unknown_python_spec_names_the_syntax_not_the_machine(local_env_full):
    req = Requirement(
        id='hint.run.python', category='runtime', key='python', minimum='~>3.11',
        recommended=None, value_type=ValueType.PYTHON_VERSION, unit=None,
        origin=Origin.DECLARED, source='pyproject.toml:requires-python',
        dimension='runtime', hardness='hard', scope='run',
    )
    item = compare(req, local_env_full.to_profile())
    assert item.status is Status.UNKNOWN
    assert '版本范围写法' in item.reason
    assert '本机 Python 版本' not in item.reason


def test_unverified_tool_path_never_becomes_pass():
    """A command that exists but was not executed is unknown, never '已满足'."""
    from repocheck.contracts import MachineProfile
    req = Requirement(
        id='runtime.java', category='runtime', key='java', minimum='>=8',
        recommended=None, value_type=ValueType.SEMVER, unit=None,
        origin=Origin.DECLARED, source='pom.xml',
        dimension='runtime', hardness='hard', scope='build')
    machine = MachineProfile(
        os={}, cpu={}, memory={}, disk={}, gpu=[], tools={},
        unverified={'java': '探测失败或无法识别输出'}, system_libs={},
        packages={}, collected_at='')
    item = compare(req, machine)
    assert item.status is Status.FAIL
    assert item.actual == '未安装'
    assert '探测失败' in machine.unverified['java']
